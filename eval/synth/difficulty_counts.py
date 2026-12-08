"""합성 철 난이도를 실제와 견주는 집계 — 개수만 낸다 (https://github.com/reddol18/docflow/issues/171).

work 폴더(eval/synth/to_work.py 출력, 또는 PoC work)의 정답 시작 쪽마다 첫 쪽 OCR 글자(ocr_platform/<철>/<쪽>.json)에
정답 값이 그대로 들어 있는지 센다. 실제 자료(AI Hub 88 PoC work)에도 돌리므로 **값·글자는 찍지도 남기지도 않는다** —
건수·비율·평균 길이만 낸다 (--json으로 남겨도 숫자뿐).

맞추기는 채점과 같은 eval/scoring.norm(주식회사=(주), 공백·따옴표·마침표·쉼표·쌍점·괄호·물결·붙임표 지움)으로,
일련번호는 eval/scoring.gt_serial(정답 끝 '-' 뒤 숫자)로 한다. 칸마다 정답이 있는 시작 쪽만 분모에 넣는다.

  serial_in_ocr      문서번호 일련번호가 첫 쪽 OCR 글자에 그대로 든 문서
  serial_in_head     같은데 머리부(쪽 높이 위 HEAD_RATIO) OCR만 본다 — 서명란 꼬리(과-일련번호)를 빼고
  recipient_in_ocr   수신 정답이 첫 쪽 OCR 글자에 든 문서
  title_in_ocr       제목 정답이 든 문서
  recipient_len      수신 정답 길이 평균 (공백 뺀 글자 수)
  recipient_line_len 수신 줄(OCR에서 '수신' 항목명과 같은 line 번호인 낱말들)의 공백 뺀 길이 평균 — 그 줄에 섞인 잡음 크기.
                     항목명은 '수신'·'수 신'만 (수신처·수신자 참조는 값이라 뺀다)

실행 (표준 라이브러리만, doc_platform 폴더에서):
  python -I -X utf8 eval/synth/difficulty_counts.py <work 폴더> [--json 결과.json]
"""
import argparse
import csv
import json
import re
import sys
from pathlib import Path

EVAL = Path(__file__).resolve().parents[1]
if str(EVAL) not in sys.path:  # python -I는 스크립트 폴더를 path에 넣지 않는다
    sys.path.insert(0, str(EVAL))

from scoring import gt_serial, norm  # noqa: E402

HEAD_RATIO = 0.40  # to_work.HEAD_RATIOS 첫 값 — 운영이 손글씨 칸을 찾는 머리부
KEYS = ("serial_in_ocr", "serial_in_head", "recipient_in_ocr", "title_in_ocr")
_RECV_LABEL = re.compile(r"^\(?수\s*신\)?$")


def gt_starts(work):
    with (Path(work) / "gt" / "review.csv").open(encoding="utf-8-sig", newline="") as f:
        return [r for r in csv.DictReader(f) if r.get("is_start") == "Y"]


def ocr_of(work, page):
    vol = page.rsplit("-", 1)[0]
    p = Path(work) / "ocr_platform" / vol / f"{page}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def page_height(items):
    return max((it["box"][3] for it in items), default=0) or 1


def recipient_line_len(items):
    """'수신' 항목명 낱말과 같은 line 번호인 낱말들(항목명 빼고)의 공백 뺀 길이. 항목명이 없으면 None"""
    lines = [it.get("line") for it in items if _RECV_LABEL.match(it["text"].strip())]
    if not lines:
        return None
    ln = lines[0]
    return len(re.sub(r"\s+", "", "".join(it["text"] for it in items
                                          if it.get("line") == ln and not _RECV_LABEL.match(it["text"].strip()))))


def found(gt, text):
    """gt가 text 안에 있는지. 채점(scoring.match)처럼 정답의 '?'는 아무 글자 하나"""
    if "?" not in gt:
        return gt in text
    return re.search("".join("." if c == "?" else re.escape(c) for c in gt), text) is not None


def counts(work):
    hit = dict.fromkeys(KEYS, 0)
    den = dict.fromkeys(KEYS, 0)
    docs = miss = 0
    rlen, line_lens = [], []
    for r in gt_starts(work):
        ocr = ocr_of(work, r["page"])
        if ocr is None:
            miss += 1
            continue
        docs += 1
        items = ocr.get("items", [])
        full = norm("".join(it["text"] for it in items))
        lim = page_height(items) * HEAD_RATIO
        head = norm("".join(it["text"] for it in items if it["box"][1] < lim))
        serial = gt_serial(r.get("docno"))
        if serial:
            den["serial_in_ocr"] += 1
            den["serial_in_head"] += 1
            hit["serial_in_ocr"] += found(serial, full)
            hit["serial_in_head"] += found(serial, head)
        rec = norm(r.get("recipient"))
        if rec:
            den["recipient_in_ocr"] += 1
            hit["recipient_in_ocr"] += found(rec, full)
            rlen.append(len(re.sub(r"\s+", "", r["recipient"])))
        title = norm(r.get("title"))
        if title:
            den["title_in_ocr"] += 1
            hit["title_in_ocr"] += found(title, full)
        ll = recipient_line_len(items)
        if ll is not None:
            line_lens.append(ll)
    out = {"docs": docs, "ocr_missing": miss}
    for k in KEYS:
        out[k] = hit[k]
        out[f"{k}_of"] = den[k]
        out[f"{k}_pct"] = round(100 * hit[k] / den[k], 1) if den[k] else None
    out["recipient_len_avg"] = round(sum(rlen) / len(rlen), 1) if rlen else None
    out["recipient_line_len_avg"] = round(sum(line_lens) / len(line_lens), 1) if line_lens else None
    out["recipient_line_docs"] = len(line_lens)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("work")
    ap.add_argument("--json", help="숫자만 담은 결과 파일")
    a = ap.parse_args(argv)
    out = counts(a.work)
    for k, v in out.items():
        print(f"{k}\t{v}")
    if a.json:
        Path(a.json).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
