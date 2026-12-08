"""eval/resplit_boundary.py — 저장 쪽 OCR을 다시 나눠 경계를 다시 잼 (https://github.com/reddol18/docflow/issues/173).
작은 지어낸 합성 work만 쓴다 (실제 자료 없음)."""
import csv
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))
import resplit_boundary as rb  # noqa: E402

from app import layout  # noqa: E402

W, H = 2464, 3504
VOL = "SYNTH0001A-1995-0001"
P1, P2, P3 = (f"{VOL}-000{i}" for i in (1, 2, 3))
SECRET = "새벌도도 로관리사업소"  # 찍히면 안 되는 OCR 글자 (문서 글자 대신 셈만 찍는지)


def ocr(pid, rows):
    items, lines = [], []
    for n, (y, words) in enumerate(rows):
        for x, t, w in words:
            items.append({"text": t, "score": 0.9, "box": [x, y, x + w, y + 50], "line": n})
        lines.append(" ".join(t for _, t, _ in sorted(words)))
    items.append({"text": ".", "score": 0.9, "box": [W - 10, H - 10, W, H], "line": len(rows)})
    lines.append(".")
    return {"page": pid, "lines": lines, "items": items}


PAGES = {
    # 예전 ORG로도 시작 쪽 (시·군 기관명 + 문서번호 + 시행일자)
    P1: ocr(P1, [(200, [(200, "가상시", 200)]),
                 (400, [(200, "문서번호", 220), (450, "도관44210-1", 300), (1000, "시행일자", 220), (1250, "95. 3. 2.", 200)])]),
    P2: ocr(P2, [(200, [(200, "1. 우리 사업소에 제출한 신청에 대하여 알려 드립니다.", 1500)])]),
    # 시행일자 오독 + 사업소 기관명 — #173 뒤에만 시작 쪽
    P3: ocr(P3, [(300, [(200, "새벌도도", 200), (420, "로관리사업소", 300)]),
                 (400, [(200, "문서번호", 220), (450, "도관44210-2", 300), (1000, "시헬일자", 220), (1250, "95. 3. 9.", 200)])]),
}


@pytest.fixture
def work(tmp_path):
    w = tmp_path / "work_synth" / "w"
    (w / "ocr_platform" / VOL).mkdir(parents=True)
    for pid, d in PAGES.items():
        (w / "ocr_platform" / VOL / f"{pid}.json").write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    (w / "platform").mkdir()
    stored = [{"doc_id": P1, "vol": VOL, "pages": [P1, P2, P3], "b": {}, "fields": {}, "hw": {}, "info": {"keep": 1},
               "flags": {}}]
    (w / "platform" / f"{VOL}.json").write_text(json.dumps(stored, ensure_ascii=False), encoding="utf-8")
    (w / "gt").mkdir()
    with (w / "gt" / "review.csv").open("w", encoding="utf-8-sig", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=["page", "확인", "is_start", "docno", "date", "recipient", "title", "check",
                                           "note", "saved"], extrasaction="ignore")
        wr.writeheader()
        for pid, s in ((P1, "Y"), (P2, "N"), (P3, "Y")):
            wr.writerow({"page": pid, "확인": "경계", "is_start": s})
    (w / "synth_manifest.json").write_text(json.dumps({"vols": [{"vol": VOL, "form": "agency1990"}]}), encoding="utf-8")
    return w


def test_score_before_and_current(work):
    orig = rb.use_org("before")
    try:
        r = rb.score(work)
    finally:
        rb.restore_org(orig)
    assert r["recall"] == (1, 2) and r["precision"] == (1, 1) and r["new_starts"] == []
    assert r["stored_recall"] == (1, 2)
    r = rb.score(work)  # 지금 판정
    assert r["recall"] == (2, 2) and r["precision"] == (2, 2)
    assert r["new_starts"] == [P3] and r["lost_starts"] == []
    assert r["forms"]["agency1990"] == {"recall": (2, 2), "precision": (2, 2)}


def test_main_before_restores_layout(work, capsys):
    """main --org before 뒤 layout의 기관명 판정이 원래 것으로 돌아온다"""
    want = {k: getattr(layout, k) for k in rb.PATCHED}
    assert rb.main(["score", "--work", str(work), "--org", "before"]) == 0
    assert "1/2" in capsys.readouterr().out
    assert {k: getattr(layout, k) for k in rb.PATCHED} == want
    assert layout.AGENCY is not rb.NEVER and layout.ORG is not rb.ORG_BEFORE_173


def test_main_prints_counts_not_ocr_text(work, capsys):
    assert rb.main(["score", "--work", str(work)]) == 0
    out = capsys.readouterr().out
    assert "2/2" in out and P3 in out
    assert SECRET not in out and "로관리사업소" not in out and "우리 사업소" not in out


def test_score_without_ocr_folder(tmp_path):
    with pytest.raises(SystemExit, match="쪽 OCR 폴더가 없다"):
        rb.score(tmp_path / "empty")


def test_synth_rewrites_platform(work, tmp_path):
    dst = tmp_path / "work_synth" / "after"
    changed = rb.synth(work, dst)
    assert changed == {VOL: ([P3], [])}
    docs = json.loads((dst / "platform" / f"{VOL}.json").read_text(encoding="utf-8"))
    assert [d["doc_id"] for d in docs] == [P1, P3]
    assert docs[0]["pages"] == [P1, P2] and docs[0]["info"] == {"keep": 1}  # 저장 문서는 그대로, 쪽 목록만
    assert docs[1]["pages"] == [P3] and docs[1]["info"]["synthetic"] is True  # 새 시작 = 빈 추출
    assert (dst / "gt" / "review.csv").exists() and (dst / "ocr_platform" / VOL / f"{P3}.json").exists()
    with pytest.raises(SystemExit, match="이미 있다"):
        rb.synth(work, dst)


def test_synth_rejects_real_and_non_synthetic(work, tmp_path):
    with pytest.raises(SystemExit, match="실제 자료"):
        rb.synth(tmp_path / "records_poc" / "work", tmp_path / "x")
    with pytest.raises(SystemExit, match="저장소 밖"):
        rb.synth(work, rb.APP_ROOT / "tmp_resplit_dst")
    assert not (rb.APP_ROOT / "tmp_resplit_dst").exists()
    (work / "ocr_platform" / "5350109-1995-0001").mkdir()  # 목록에 없는 (실제 자료 꼴) 철의 쪽 OCR
    with pytest.raises(SystemExit, match="ocr_platform/에 있다"):
        rb.synth(work, tmp_path / "z")
    assert not (tmp_path / "z").exists()  # 복사 전에 멈춤
    m = json.loads((work / "synth_manifest.json").read_text(encoding="utf-8"))
    m["vols"][0]["vol"] = "5350109-1995-0001"
    (work / "synth_manifest.json").write_text(json.dumps(m), encoding="utf-8")
    with pytest.raises(SystemExit, match="합성 work가 아니다"):
        rb.synth(work, tmp_path / "y")


def test_synth_removes_partial_dst_on_failure(work, tmp_path, monkeypatch):
    dst = tmp_path / "work_synth" / "broken"

    def boom(*a, **k):
        raise RuntimeError("중간 실패")

    monkeypatch.setattr(rb, "load_ocrs", boom)
    with pytest.raises(RuntimeError, match="중간 실패"):
        rb.synth(work, dst)
    assert not dst.exists()
