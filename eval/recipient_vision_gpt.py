"""수신 칸: gpt-4.1-mini 텍스트만 vs 머리부 이미지 함께 — 합성 철로 (https://github.com/reddol18/docflow/issues/168 조건 2).

운영 경로에는 넣지 않는다. 메시지는 eval/recipient_vision.py(#1, 이 PC 로컬 비전)와 같다:
  text   운영 추출과 같은 메시지 (app/llm.extract_messages — 운영 칸 정의 gimhae.yaml)
  image  같은 메시지 + 지시문 끝 이미지 안내 한 단락 + 머리부 이미지 (recipient_vision.head_crop — 수신 줄 위 ~ 제목 줄 아래,
         쪽 너비 전체라 결재란도 보인다)
수신 값은 운영처럼 layout.fix_recipient를 거친 값(보정 후 — 운영 최종 값)과 거치기 전 값을 함께 센다 (scoring.ok_field).

합성만 보낸다 (2026-11-20 https://github.com/reddol18/docflow/issues/80 결정):
  --work·--bundles·--out에 실제 자료 경로(aihub_extracted, records_poc/work와 그 아래)를 주면 멈춘다 (compare_common.reject_real_data).
  철은 work의 synth_manifest.json에 있고 이름이 SYNTH로 시작하며, 철 폴더 meta.json이 synthetic=true여야 한다
  (compare_common.synthetic_vols). 쪽 이미지는 그 철 폴더에서만 읽는다.
비용: 부르기 전 상한 추정(입력 = 메시지 UTF-8 바이트 + 형식 토큰 [+ 이미지 app/llm.IMAGE_TOKENS], 출력 = EXTRACT_MAX_TOKENS)
  합계가 --max-usd를 넘으면 멈추고, 실행 중 실제 사용량 누적 + 다음 호출 상한이 넘어도 멈춘다
  (예외로 끝난 호출은 상한 × (재시도+1)로 센다 — eval/forms_vision.py와 같다).
키: OPENAI_API_KEY — 프로세스 환경 → Windows 사용자 환경변수 (forms_vision.openai_key). 값은 찍지 않는다.
클라이언트는 trust_env=False (프록시 환경 변수 무시, forms_vision.make_client).
출력: 화면 = 수·비용만, <out>/recipient_gpt_<label>.json = 문서별 값·판정 (합성 값만). 호출마다 다시 쓴다.

실행 (doc_platform 폴더):
  uv run --no-project --with-requirements requirements-test.txt python -I -X utf8 eval/recipient_vision_gpt.py `
      --work <합성 work> --bundles <bundle.py 출력 폴더> --out <저장소 밖> [--limit 1] [--max-usd 1.0] [--dry-run]
"""
import argparse
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP_ROOT = HERE.parent
for _p in (HERE, APP_ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import compare_common as cc  # noqa: E402
import forms_vision as fv  # noqa: E402
import recipient_vision as rv  # noqa: E402
from scoring import ok_field  # noqa: E402

from app import fields, layout, llm, ocr  # noqa: E402

VARIANTS = ("text", "image")
SCHEMA = rv.SCHEMA  # 운영 칸 정의 (gimhae.yaml)


def call_estimate(model, msgs, variant):
    """호출 하나의 비용 상한 — 운영 llm.extract와 같은 입력 상한(+ 이미지 상한)과 출력 상한"""
    texts = [m["content"] if isinstance(m["content"], str) else m["content"][0]["text"] for m in msgs]
    tin = llm.tokens_max(*texts, messages=len(msgs)) + (llm.IMAGE_TOKENS[model] if variant == "image" else 0)
    return llm.estimate_usd(model, tin, llm.EXTRACT_MAX_TOKENS)


def targets(work, bundles, vols):
    """[(vol, doc_id, 첫 쪽 OCR, 저장 문서, 쪽 이미지 경로, 정답 줄)] — 정답 시작 쪽이고 수신 정답이 있는 문서만"""
    gt = cc.load_gt(work)
    out = []
    for vol in vols:
        for doc in cc.stored_docs(work, vol):
            p = doc["doc_id"]
            if p not in gt or not gt[p]["recipient"].strip():
                continue
            img = Path(bundles) / vol / f"{p}.jpg"
            inside = img.resolve().is_relative_to((Path(bundles) / vol).resolve())  # doc_id가 철 폴더 밖을 가리키지 않게
            if not p.startswith(f"{vol}-") or not inside or not img.is_file():
                raise SystemExit(f"합성 철 폴더에 쪽 이미지가 없다: {img}")
            out.append((vol, p, cc.page_ocr(work, vol, p), doc, img, gt[p]))
    return out


def messages(variant, d, doc, img_path):
    if variant == "text":
        return rv.messages_of("text", d["lines"])
    img = ocr.read_image(img_path)
    return rv.messages_of("image", d["lines"], rv.png_b64(img, rv.head_crop(d, img, doc)))


def judge(d, raw, g):
    """(LLM 수신 값, 보정 후 값, 보정 규칙, 보정 전 일치, 보정 후 일치)"""
    try:
        b = dict(fields.validate_extract(SCHEMA, raw))
    except Exception:  # noqa: BLE001 — 깨진 응답은 빈 값(틀림)
        b = {}
    val = str(((b.get("recipient") or {}).get("value")) or "")
    fixed, why = layout.fix_recipient(d, val)
    return val, fixed, why, ok_field("recipient", val, g), ok_field("recipient", fixed, g)


def summarize(rows):
    s = {}
    for v in VARIANTS:
        rs = [r for r in rows if r["variant"] == v]
        n = len(rs)
        usd = sum(r["usd"] for r in rs)
        s[v] = {"n": n, "ok_raw": sum(r["ok_raw"] for r in rs), "ok_fixed": sum(r["ok_fixed"] for r in rs),
                "errors": sum(bool(r.get("error")) for r in rs), "usd": round(usd, 6),
                "usd_per_doc": round(usd / n, 6) if n else 0.0,
                "in_tokens_mean": round(sum(r["use"].get("in", 0) for r in rs) / n, 1) if n else 0.0}
    return s


def decide(s, min_gain_pp=10.0, max_cost_ratio=2.0):
    """채택 기준 (2026-12-03 사용자 결정, 측정 전 고정): 수신 정답률(보정 후 — 운영 최종 값)이 텍스트만보다 +10%p 이상
    AND 건당 비용 2배 이하. 두 변형의 문서 수가 같을 때만 판정한다"""
    t, i = s["text"], s["image"]
    if not t["n"] or t["n"] != i["n"]:
        return {"decided": False, "why": "두 변형 문서 수가 다르거나 0"}
    gain = 100.0 * (i["ok_fixed"] - t["ok_fixed"]) / t["n"]
    ratio = i["usd_per_doc"] / t["usd_per_doc"] if t["usd_per_doc"] else float("inf")
    return {"decided": True, "gain_pp": round(gain, 1), "cost_ratio": round(ratio, 2),
            "adopt": gain >= min_gain_pp and ratio <= max_cost_ratio}


def save(path, model, rows, spent, est_total):
    s = summarize(rows)
    path.write_text(json.dumps({"model": model, "usd": round(spent, 6), "estimate_usd": round(est_total, 6), "summary": s,
                                "decision": decide(s), "rows": rows}, ensure_ascii=False, indent=1), encoding="utf-8")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--work", required=True, help="합성 work (eval/synth/to_work.py 출력)")
    ap.add_argument("--bundles", required=True, help="합성 철 폴더들이 든 곳 (eval/synth/bundle.py 출력)")
    ap.add_argument("--out", required=True, help="결과 폴더 (저장소 밖)")
    ap.add_argument("--vols", default="", help="쉼표로 철 고르기 (비우면 work의 철 전부)")
    ap.add_argument("--model", default="gpt-4.1-mini", choices=sorted(fv.PRICE))
    ap.add_argument("--max-usd", type=float, default=1.0)
    ap.add_argument("--limit", type=int, default=0, help="앞 N건만 (비용을 먼저 재는 1건 실행)")
    ap.add_argument("--label", default="all")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    cc.label_ok(a.label)
    work = cc.reject_real_data(a.work, "--work")
    bundles = cc.reject_real_data(a.bundles, "--bundles")
    out = cc.reject_real_data(a.out, "--out")
    if out.is_relative_to(APP_ROOT):
        raise SystemExit("결과는 저장소 밖에 쓴다")
    vols = cc.synthetic_vols(work, cc.vols_arg(a.vols), bundles=bundles)  # 합성 철이 아니면 NotSynthetic으로 멈춘다
    ts = targets(work, bundles, vols)
    if a.limit:
        ts = ts[:a.limit]
    jobs = [(t, v, messages(v, t[2], t[3], t[4])) for t in ts for v in VARIANTS]  # 문서마다 두 변형을 붙여 — 중간에 멈춰도 짝이 남게
    ests = [call_estimate(a.model, m, v) for _, v, m in jobs]
    est_total = sum(ests)
    print(f"철 {len(vols)}개, 문서 {len(ts)}건 × {len(VARIANTS)}변형 = 호출 {len(jobs)}, 상한 추정 ${est_total:.4f} (상한 ${a.max_usd})")
    if est_total > a.max_usd:
        print("상한 추정이 비용 상한을 넘어 멈춘다", file=sys.stderr)
        return 2
    if a.dry_run:
        return 0
    client = fv.make_client(fv.openai_key())
    out = cc.out_dir(out.parent, out.name)  # 저장소 밖·드라이브 디스크 여유 확인 뒤 만든다
    dest = out / f"recipient_gpt_{a.label}.json"
    rows, spent = [], 0.0
    try:
        for ((vol, p, d, _doc, _img, g), variant, msgs), est in zip(jobs, ests, strict=True):
            if spent + est * (fv.MAX_RETRIES + 1) > a.max_usd:  # 실패하면 상한 × 시도 수로 세므로 그만큼 남아야 부른다
                print(f"누적 ${spent:.4f} — 다음 호출이 상한을 넘을 수 있어 멈춘다", file=sys.stderr)
                break
            t0, err, raw = time.time(), "", ""
            try:
                r = client.chat.completions.create(model=a.model, temperature=0, max_tokens=llm.EXTRACT_MAX_TOKENS,
                                                   response_format={"type": "json_object"}, messages=msgs)
                raw = r.choices[0].message.content or ""
                pi, po = fv.PRICE[a.model]
                usd = (r.usage.prompt_tokens * pi + r.usage.completion_tokens * po) / 1e6
                use = {"in": r.usage.prompt_tokens, "out": r.usage.completion_tokens}
            except Exception as e:  # noqa: BLE001 — 그 호출만 틀림, 비용은 상한 × 시도 수로 (실제 사용량을 모른다)
                usd, use, err = est * (fv.MAX_RETRIES + 1), {"estimated": True}, type(e).__name__
            spent += usd
            val, fixed, why, ok_raw, ok_fixed = judge(d, raw, g["recipient"])
            rows.append({"vol": vol, "doc_id": p, "variant": variant, "raw": val, "fixed": fixed, "fix": why,
                         "gt": g["recipient"], "ok_raw": ok_raw, "ok_fixed": ok_fixed, "usd": usd, "use": use,
                         "ms": int(1000 * (time.time() - t0)), **({"error": err} if err else {})})
            save(dest, a.model, rows, spent, est_total)
    finally:
        save(dest, a.model, rows, spent, est_total)
    s = summarize(rows)
    for v in VARIANTS:
        k = s[v]
        print(f"{v}: 수신 보정 전 {k['ok_raw']}/{k['n']}, 보정 후 {k['ok_fixed']}/{k['n']}, 오류 {k['errors']}, "
              f"건당 ${k['usd_per_doc']:.6f} (입력 평균 {k['in_tokens_mean']}토큰)")
    print(f"판정: {decide(s)}")
    print(f"호출 {len(rows)}건, 실제 합계 ${spent:.6f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
