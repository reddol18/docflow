"""합성 철 난이도 real (https://github.com/reddol18/docflow/issues/171): 기존 base 철은 그대로, real은 흘림 일련번호·
긴 수신과 결재란 낱말 잡음·늘린 제목 문형. 쪽 그리기는 Pillow만 (낡게 하기는 가짜로 바꿔 빨리 본다).
집계 스크립트(eval/synth/difficulty_counts.py)는 개수만 내고 값은 찍지 않는다."""
import csv
import json
import random
import re
import string
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
SYNTH = ROOT / "eval" / "synth"
sys.path.insert(0, str(SYNTH))

import render  # noqa: E402

pytestmark = pytest.mark.skipif(not Path(render.Fonts().print).is_file(), reason="바탕 글꼴(Windows)이 없음")
NOFONTS = render.Fonts(hand=[])


def hard_page(seed):
    r = random.Random(seed)
    c = render.harden(r, render.new_case(r))
    return c, render.first_page(c, NOFONTS, random.Random(f"{seed}-p"), typewriter=True)


def _fake_age(monkeypatch, bundle):
    monkeypatch.setattr(bundle.age, "age", lambda img, ann, level, seed: (img, [a["box"] for a in ann],
                                                                          {f: 200.0 for f in render.FIELDS}, 0.0))


# ---------- 조건 1: base는 그대로, real은 따로 고른다 ----------

def test_base_plan_unchanged_and_real_differs():
    """기본(base) 계획은 difficulty를 주지 않을 때와 같다 (같은 시드 같은 문서). real은 같은 시드에서 수신·제목만 바뀌고
    문서번호·시행일자 등 base 난수는 첫 문서까지 같다"""
    import bundle

    for seed in (1, 4701, 4710):
        assert bundle.plan(seed, 5) == bundle.plan(seed, 5, "gimhae", "base")
        base = bundle.plan(seed, 5)[2][0][0]
        real = bundle.plan(seed, 5, "gimhae", "real")[2][0][0]
        assert real.hard and not base.hard
        assert (real.docno, real.fields["date"], real.serial) == (base.docno, base.fields["date"], base.serial)


def test_difficulty_checks_and_names():
    import bundle

    assert bundle.vol_name(4701, 1995, 1) == bundle.vol_name(4701, 1995, 1, "gimhae", "base") == "SYNTH4701-1995-0001"
    assert bundle.vol_name(5001, 1995, 1, "gimhae", "real") == "SYNTH5001R-1995-0001"
    for form in ("agency1990", "draft2000", "table1990"):
        with pytest.raises(ValueError, match="난이도"):
            bundle.check_difficulty(form, "real")
    with pytest.raises(ValueError, match="모르는 난이도"):
        bundle.check_difficulty("gimhae", "extreme")
    with pytest.raises(SystemExit):
        bundle.main(["x", "--form", "draft2000", "--difficulty", "real"])
    assert bundle.forms.difficulty_of({}) == "base" and bundle.forms.difficulty_of({"difficulty": "real"}) == "real"


def test_make_meta_marks_real_only(tmp_path, monkeypatch):
    """base 철 meta.json에는 difficulty 키가 없다 (예전 철과 바이트까지 같게), real 철은 difficulty=real·이름 R"""
    import bundle

    _fake_age(monkeypatch, bundle)
    _, _, m0 = bundle.make(tmp_path, seed=31, n_docs=2, level="light", fonts=NOFONTS)
    d1, rows, m1 = bundle.make(tmp_path, seed=31, n_docs=2, level="light", fonts=NOFONTS, difficulty="real")
    assert "difficulty" not in m0 and m1["difficulty"] == "real" and "R-" in d1.name
    meta = json.loads((d1 / "meta.json").read_text(encoding="utf-8"))
    assert meta["difficulty"] == "real" and meta["synthetic"] is True


# ---------- real 쪽: 정답과 그림이 맞고, 같은 시드 같은 쪽 ----------

def test_real_same_seed_same_page():
    c1, p1 = hard_page(7)
    c2, p2 = hard_page(7)
    assert c1 == c2 and p1.ann == p2.ann
    assert np.array_equal(np.asarray(p1.img), np.asarray(p2.img))


@pytest.mark.parametrize("seed", range(25))
def test_real_field_words_match_answer(seed):
    """칸 값 단어를 이으면 정답 (수신이 두 줄로 접혀도 순서 그대로), 상자는 쪽 안, 손글씨는 모두 칸 이름이 있다"""
    c, p = hard_page(seed)
    words = {f: [a["text"] for a in p.ann if a.get("field") == f] for f in render.FIELDS}
    assert "".join(words["docno"]) == c.docno.replace(" ", "")
    assert " ".join(words["recipient"]) == c.recipient
    assert " ".join(words["title"]) == c.title
    for a in p.ann:
        x0, y0, x1, y1 = a["box"]
        assert 0 <= x0 < x1 <= render.W and 0 <= y0 < y1 <= render.H, a
        if a["ttype"] == "handwritten":
            assert a.get("cell") in render.HAND_CELLS
    tb = [a["box"] for a in p.ann if a.get("field") == "title"]
    assert max(b[2] for b in tb) < render.W - 150  # 긴 제목도 쪽 안 (글자 크기를 줄인다)


def test_real_serial_is_cursive_and_tail_not_printed():
    """real: 일련번호(머리)는 흘림 손글씨, 서명란 꼬리의 일련번호도 손글씨(sign_serial) — 인쇄 글자에는 일련번호가 없다"""
    for seed in range(10):
        c, p = hard_page(seed)
        hand = {a["cell"]: a["text"] for a in p.ann if a["ttype"] == "handwritten"}
        assert hand["serial"] == c.serial and hand["sign_serial"] == c.serial
        printed = " ".join(a["text"] for a in p.ann if a["ttype"] != "handwritten")
        assert not re.search(rf"-{c.serial}(?!\d)", printed)
    # base는 예전 그대로 인쇄 꼬리
    r = random.Random(3)
    c = render.new_case(r)
    p = render.first_page(c, NOFONTS, random.Random("3-p"))
    assert any(a["text"] == f"{c.dept[1]}-{c.serial}" for a in p.ann)
    assert not any(a.get("cell") == "sign_serial" for a in p.ann)


def test_cursive_differs_from_plain_hand():
    """흘림(slant>0)은 같은 난수로 그린 보통 손글씨와 그림이 다르고, slant=0은 예전 hand와 같다"""
    def draw(slant):
        p = render.Page(NOFONTS, random.Random(5))
        p.hand((100, 100), "2704", 78, cell="serial", slant=slant)
        return np.asarray(p.img)

    def old():
        p = render.Page(NOFONTS, random.Random(5))
        p.hand((100, 100), "2704", 78, cell="serial")
        return np.asarray(p.img)

    assert np.array_equal(draw(0.0), old())
    assert not np.array_equal(draw(render.SERIAL_SLANT), old())


# ---------- 조건 3: 수신 길이·결재란 잡음 ----------

def test_real_recipient_longer_with_noise():
    """real 수신 평균 길이(공백 뺀)는 실제 김해 철 평균(16자 안팎) ±3자, base(10자 안팎)보다 길다.
    수신 줄(수신 칸 값과 같은 높이)에 결재란 낱말이 붙는 쪽이 있다"""
    def avg(hard):
        out = []
        for s in range(400):
            r = random.Random(s)
            c = render.new_case(r)
            if hard:
                c = render.harden(r, c)
            out.append(len(c.recipient.replace(" ", "")))
        return sum(out) / len(out)

    assert 13 <= avg(True) <= 19 and avg(True) > avg(False) + 3
    noisy = 0
    for seed in range(30):
        c, p = hard_page(seed)
        rb = [a["box"] for a in p.ann if a.get("field") == "recipient"]
        last = max(rb, key=lambda b: (b[1], b[2]))
        noisy += any(a["text"] in render.APPROVAL_NOISE and abs(a["box"][1] - last[1]) < 20 and a["box"][0] > last[2]
                     for a in p.ann)
    assert 5 <= noisy <= 25


# ---------- 조건 4: 제목 문형 ----------

def test_real_title_forms_many_and_invented():
    """제목 문형이 예전 5종보다 많고(틀 15개 이상, 시드 300개에서 서로 다른 틀 15개 이상이 나옴), 지어낸 값만 쓴다"""
    assert len(render.TITLE_FORMS) >= 15 and len(set(render.TITLE_FORMS)) == len(render.TITLE_FORMS)
    fields = {f for t in render.TITLE_FORMS for _, f, _, _ in string.Formatter().parse(t) if f}
    assert fields <= {"case", "case2", "topic", "company", "rep", "year", "month", "n", "road", "dept", "law"}
    base_titles = {render.new_case(random.Random(s)).title for s in range(300)}
    real_titles = []
    for s in range(300):
        r = random.Random(s)
        real_titles.append(render.harden(r, render.new_case(r)).title)
    assert len(base_titles) <= 10  # 예전: 5종 + '알림' 꼬리
    used = {i for i, t in enumerate(render.TITLE_FORMS)
            if any(re.fullmatch(_pattern(t), x) for x in real_titles)}
    assert len(used) >= 15
    # 틀에 넣는 값은 생성기 목록(지어낸 회사·도로·주제, CASES)에서만 — 실제 지명은 없다
    assert not any("김해" in t for t in real_titles + render.TOPICS + render.ROAD)


def _pattern(tmpl):
    out, last = "", 0
    for lit, f, _, _ in string.Formatter().parse(tmpl):
        out += re.escape(lit)
        if f:
            out += ".+?"
    return out


# ---------- 집계 스크립트: 개수만 ----------

def test_difficulty_counts_counts_only(tmp_path, capsys):
    """지어낸 작은 work로 센다 — 결과·출력에 정답 값이 없다 (실제 work에도 돌리므로)"""
    import difficulty_counts as dc

    vol = "SYNTH9001R-1995-0001"
    rows = [
        {"page": f"{vol}-0001", "is_start": "Y", "docno": "도시 13010-2704", "date": "1995-06-27",
         "recipient": "주식회사 가온건설 대표 김민서", "title": "청사 시설 보수 계획 보고"},
        {"page": f"{vol}-0002", "is_start": "Y", "docno": "건축 55142-1188", "date": "1995-07-01",
         "recipient": "내부결재", "title": "건축허가 신청에 대한 보완 요구"},
        {"page": f"{vol}-0003", "is_start": "N", "docno": "", "date": "", "recipient": "", "title": ""},
    ]
    (tmp_path / "gt").mkdir()
    with (tmp_path / "gt" / "review.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    o = tmp_path / "ocr_platform" / vol
    o.mkdir(parents=True)

    def item(t, y, line):
        return {"text": t, "box": [100, y, 400, y + 50], "line": line}

    (o / f"{vol}-0001.json").write_text(json.dumps({"items": [
        item("문서번호", 100, 0), item("도시13010-2704", 100, 0), item("수", 300, 1), item("신", 300, 1),
        item("주식회사 가온건설 대표 김민서 담당", 300, 1), item("청사 시설 보수 계획 보고", 500, 2),
        item("끝", 3000, 3)]}, ensure_ascii=False), encoding="utf-8")
    (o / f"{vol}-0002.json").write_text(json.dumps({"items": [
        item("건축55142-1l88", 100, 0), item("수 신", 300, 1), item("내부결", 300, 1),
        item("건축허가 신청에 대한 보완 요구", 500, 2), item("1188", 3000, 3)]}, ensure_ascii=False), encoding="utf-8")
    out = dc.counts(tmp_path)
    assert out["docs"] == 2 and out["serial_in_ocr"] == 2 and out["serial_in_head"] == 1
    assert out["recipient_in_ocr"] == 1 and out["title_in_ocr"] == 2 and out["recipient_in_ocr_of"] == 2
    assert out["recipient_len_avg"] == round((len("주식회사가온건설대표김민서") + 4) / 2, 1)
    assert out["recipient_line_docs"] == 1  # 첫 쪽은 '수' '신'이 따로 읽혀 항목명을 못 찾는다
    assert out["recipient_line_len_avg"] == 3  # 둘째 쪽 '수 신' 줄의 나머지 낱말 '내부결'
    assert all(isinstance(v, (int, float)) or v is None for v in out.values())
    dc.main([str(tmp_path), "--json", str(tmp_path / "c.json")])
    text = capsys.readouterr().out + (tmp_path / "c.json").read_text(encoding="utf-8")
    for r in rows[:2]:
        for k in ("docno", "recipient", "title"):
            assert r[k] not in text
    assert "2704" not in text and "가온" not in text


def test_difficulty_counts_gt_wildcard():
    """정답의 '?'는 채점(scoring.match)처럼 아무 글자 하나 — 글자 그대로 비교하면 분모에만 들어간다"""
    import difficulty_counts as dc

    assert dc.found("27?4", "도시13010-2704끝")
    assert dc.found("가온건?", "대표가온건설")
    assert not dc.found("27?4", "도시13010-2740")
    assert not dc.found("27?5", "2704")
    assert dc.found("a.b", "a.b") and not dc.found("a.b", "axb")  # '?' 없으면 글자 그대로
