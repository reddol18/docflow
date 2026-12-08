"""저장된 쪽 OCR을 지금 운영 split(layout.is_start)으로 다시 나눠 문서 시작 판별(경계)을 다시 잰다 — OCR·LLM 다시 안 부름
(https://github.com/reddol18/docflow/issues/173). 경계 규칙(app/layout.py ORG 등)을 바꾼 뒤 저장 결과와 견주는 도구.

  score  work 폴더의 <work>/ocr_platform/<철>/<쪽>.json을 다시 나눠 정답(<work>/gt/review.csv)과 견준다.
         경계 재현율·정밀도·나눈 문서 수와, 저장 split(<work>/platform/<철>.json) 대비 시작이 되거나 빠진 쪽 번호만 찍는다.
         합성 work(synth_manifest.json)면 양식별로도. 실제 자료 work도 받는다 — 문서 글자(OCR 줄)는 찍지 않는다.
  synth  합성 work를 새 폴더로 복사(gt·synth_manifest·ocr_platform)하고 platform/*.json을 다시 나눈 split으로 고쳐 쓴다 →
         eval/forms_compare.py에 저장된 promptfoo 결과와 같이 준다. 그대로 시작 쪽인 문서는 저장 문서를 그대로(쪽 목록만 고침),
         새 시작 쪽은 eval/synth/to_work.stored_doc(빈 추출 — 저장 응답이 없어 forms_compare에서 읽기 실패로 센다).
         합성 work만 받는다 (compare_common.reject_real_data). 새 폴더는 없어야 하고 저장소 밖이어야 한다.
  --org before   #173 전 기관명 판정(ORG_BEFORE_173, 소속기관 꼴 없음)으로 바꿔 끼워 잰다 (전/후 비교, 저장 결과 재현 확인용)

실행 (doc_platform 폴더 — 앱 시험 환경, OCR 모델 불필요):
  uv run --no-project --with-requirements requirements-test.txt python -I -X utf8 eval/resplit_boundary.py
         score [--work ..\\work] [--org before]
  uv run --no-project --with-requirements requirements-test.txt python -I -X utf8 eval/resplit_boundary.py
         synth --src ..\\work_synth\\c8\\work --dst <저장소 밖 새 폴더> [--org before]
  → python -I -X utf8 eval/forms_compare.py --work <새 폴더> --results ..\\work_synth\\c8\\work\\promptfoo\\results.json
         --out <폴더> --name <이름>
     (김해 합성 w47: --src ..\\work_synth\\w47, --results ..\\work_synth\\w47\\promptfoo\\results_gpt41mini.json)
--work 기본은 PoC work (records_poc/work, 실제 7철).
"""
import argparse
import json
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP_ROOT = HERE.parent
for _p in (APP_ROOT, HERE, HERE / "synth"):  # python -I는 스크립트 폴더를 path에 넣지 않는다
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import compare_common as cc  # noqa: E402
from scoring import load_gt  # noqa: E402

from app import layout  # noqa: E402

# #173 전 ORG — 전/후 비교용으로만 둔다 (#173 전 머리부 판정 = 이 정규식에 맞는 줄이 하나라도 있으면)
ORG_BEFORE_173 = re.compile(r"^\s*김\s*해\s*[시군]\s*$|^\s*(경\s*상\s*남\s*도|[가-힣]{2,6}(시|군|도|청|공사|공단))\s*$")
NEVER = re.compile(r"(?!)")
PATCHED = ("ORG", "ORG_BASE", "AGENCY")


def use_org(which):
    """'before'면 layout의 기관명 판정을 #173 전으로 바꿔 끼운다 (이 프로세스 안에서만: ORG·ORG_BASE = ORG_BEFORE_173,
    소속기관 꼴 AGENCY = 맞는 줄 없음). 반환: 원래 값 — restore_org로 되돌린다"""
    orig = {k: getattr(layout, k) for k in PATCHED}
    if which == "before":
        layout.ORG = layout.ORG_BASE = ORG_BEFORE_173
        layout.AGENCY = NEVER
    elif which != "current":
        raise ValueError(which)
    return orig


def restore_org(orig):
    for k, v in orig.items():
        setattr(layout, k, v)


def load_ocrs(vdir):
    return {f.stem: json.loads(f.read_text(encoding="utf-8")) for f in sorted(Path(vdir).glob("*.json"))}


def split(ocrs):
    """app/graph.py split과 같다 (eval/synth/to_work.split) → 문서 목록. 첫 시작 쪽 앞 쪽은 버린다"""
    segs = []
    for p, d in ocrs.items():
        if layout.is_start(d)[0]:
            segs.append({"doc_id": p, "pages": [p]})
        elif segs:
            segs[-1]["pages"].append(p)
    return segs


def vol_dirs(work):
    root = Path(work) / "ocr_platform"
    if not root.is_dir():
        raise SystemExit(f"쪽 OCR 폴더가 없다: {root} — 저장된 쪽 OCR이 있는 work를 준다 (합성은 eval/synth/to_work.py)")
    return [d for d in sorted(root.iterdir()) if d.is_dir()]


def boundary(bnd, starts):
    """score.metrics와 같은 셈 → (재현율 (맞음, 정답 시작), 정밀도 (맞음, 확인 쪽 중 시작으로 본 것))"""
    tp = sum(1 for p, s in bnd.items() if s and p in starts)
    return (tp, sum(bnd.values())), (tp, sum(1 for p in bnd if p in starts))


def forms_of(work):
    p = Path(work) / "synth_manifest.json"
    if not p.exists():
        return {}
    return {v["vol"]: v.get("form", "gimhae") for v in json.loads(p.read_text(encoding="utf-8")).get("vols", [])}


def score(work):
    """→ 결과 dict (수와 쪽 번호만)"""
    work = Path(work)
    dirs = vol_dirs(work)
    gt_p = work / "gt" / "review.csv"
    if not gt_p.exists():
        raise SystemExit(f"정답 파일이 없다: {gt_p}")
    _, _, bnd, _ = load_gt(gt_p)
    starts, stored, vols = set(), set(), []
    for vdir in dirs:
        vols.append(vdir.name)
        starts |= {s["doc_id"] for s in split(load_ocrs(vdir))}
        pf = work / "platform" / f"{vdir.name}.json"
        if pf.exists():
            stored |= {d["doc_id"] for d in json.loads(pf.read_text(encoding="utf-8"))}
    out = {"vols": len(vols), "docs_split": len(starts), "docs_stored": len(stored)}
    out["recall"], out["precision"] = boundary(bnd, starts)
    out["stored_recall"], out["stored_precision"] = boundary(bnd, stored)
    out["new_starts"], out["lost_starts"] = sorted(starts - stored), sorted(stored - starts)
    fm = forms_of(work)
    by = {}
    for form in sorted(set(fm.values())):
        vs = {v for v, f in fm.items() if f == form}
        sub = {p: s for p, s in bnd.items() if p.rsplit("-", 1)[0] in vs}
        r, pr = boundary(sub, starts)
        by[form] = {"recall": r, "precision": pr}
    out["forms"] = by
    return out


def frac(pair):
    a, b = pair
    return f"{a}/{b} ({100.0 * a / b:.1f}%)" if b else f"{a}/{b}"


def synth(src, dst):
    """합성 work src → dst (다시 나눈 platform). 반환: {철: (새 시작 쪽, 빠진 시작 쪽)} (바뀐 철만)"""
    import to_work  # noqa: PLC0415 — app.fields 등 (score만 쓸 때는 안 부른다)
    src, dst = cc.reject_real_data(src, "--src"), cc.reject_real_data(dst, "--dst")
    if dst.is_relative_to(APP_ROOT):
        raise SystemExit("--dst는 저장소 밖에 둔다")
    if dst.exists():
        raise SystemExit(f"--dst가 이미 있다: {dst}")
    fm = forms_of(src)
    if not fm or any(not v.startswith(cc.SYNTH_PREFIX) for v in fm):
        raise SystemExit(f"합성 work가 아니다 (synth_manifest.json, 철 이름 {cc.SYNTH_PREFIX}…): {src}")
    pfs = sorted((src / "platform").glob("*.json"))
    if any(pf.stem not in fm for pf in pfs):
        raise SystemExit(f"합성 목록에 없는 철이 platform/에 있다: {src}")
    if any(d.name not in fm for d in vol_dirs(src)):  # 복사하기 전에 — 쪽 OCR도 합성 철 것만
        raise SystemExit(f"합성 목록에 없는 철이 ocr_platform/에 있다: {src}")
    if not (src / "gt" / "review.csv").exists():
        raise SystemExit(f"정답 파일이 없다: {src / 'gt' / 'review.csv'}")
    try:
        return _rewrite(src, dst, fm, pfs, to_work)
    except BaseException:
        shutil.rmtree(dst, ignore_errors=True)  # 반쯤 만든 사본을 남기지 않는다 (다음 실행이 '이미 있다'로 막히지 않게)
        raise


def _rewrite(src, dst, fm, pfs, to_work):
    (dst / "platform").mkdir(parents=True)
    shutil.copytree(src / "gt", dst / "gt")
    shutil.copy2(src / "synth_manifest.json", dst / "synth_manifest.json")
    shutil.copytree(src / "ocr_platform", dst / "ocr_platform")
    changed = {}
    for pf in pfs:
        vol = pf.stem
        old = {d["doc_id"]: d for d in json.loads(pf.read_text(encoding="utf-8"))}
        ocrs = load_ocrs(src / "ocr_platform" / vol)
        docs, new = [], []
        for s in split(ocrs):
            if s["doc_id"] in old:
                d = dict(old[s["doc_id"]], pages=s["pages"])
            else:
                d = to_work.stored_doc(vol, s, ocrs[s["doc_id"]], to_work.schema_of(fm[vol]))
                new.append(s["doc_id"])
            docs.append(d)
        gone = sorted(set(old) - {d["doc_id"] for d in docs})
        (dst / "platform" / f"{vol}.json").write_text(json.dumps(docs, ensure_ascii=False, indent=1), encoding="utf-8")
        if new or gone:
            changed[vol] = (new, gone)
    return changed


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("score")
    s.add_argument("--work", default=str(cc.POC_WORK))
    s.add_argument("--org", choices=["current", "before"], default="current")
    y = sub.add_parser("synth")
    y.add_argument("--src", required=True)
    y.add_argument("--dst", required=True)
    y.add_argument("--org", choices=["current", "before"], default="current")
    a = ap.parse_args(argv)
    orig = use_org(a.org)
    try:
        if a.cmd == "score":
            r = score(a.work)
            print(f"ORG {a.org}: 철 {r['vols']}, 나눈 문서 {r['docs_split']} (저장 {r['docs_stored']})")
            print(f"  경계 재현율 {frac(r['recall'])} · 정밀도 {frac(r['precision'])}"
                  f"   (저장 split {frac(r['stored_recall'])} · {frac(r['stored_precision'])})")
            for form, m in r["forms"].items():
                print(f"  {form}: 재현율 {frac(m['recall'])} · 정밀도 {frac(m['precision'])}")
            print(f"  저장 대비 새 시작 쪽 {r['new_starts']}, 빠진 시작 쪽 {r['lost_starts']}")
        else:
            for vol, (new, gone) in synth(a.src, a.dst).items():
                print(f"{vol}: 새 시작 {new}, 빠진 시작 {gone}")
            print(f"→ {Path(a.dst).resolve()}")
    finally:
        restore_org(orig)
    return 0


if __name__ == "__main__":
    sys.exit(main())
