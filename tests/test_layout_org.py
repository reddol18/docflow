"""문서 시작 판별 머리부 기관명 — 지방 소속기관 꼴(사업소·연구원 등, https://github.com/reddol18/docflow/issues/173).
시험 값은 모두 지어낸 것이다 (가상 기관). 붙은 띄어쓰기 꼴만 합성 agency1990 OCR에서 본떴다."""
import pytest

from app import layout

W, H = 2464, 3504


def page(rows):
    """rows = [(y, [(x, 글자, 너비), …]), …] → OCR 결과 모양 {page, lines, items} (tests/test_recipient_fix.py와 같은 꼴)"""
    items, lines = [], []
    for n, (y, words) in enumerate(rows):
        for x, t, w in words:
            items.append({"text": t, "score": 0.9, "box": [x, y, x + w, y + 50], "line": n})
        lines.append(" ".join(t for _, t, _ in sorted(words)))
    items.append({"text": ".", "score": 0.9, "box": [W - 10, H - 10, W, H], "line": len(rows)})  # 쪽 크기
    lines.append(".")
    return {"page": "p1", "lines": lines, "items": items}


@pytest.mark.parametrize("line", [
    "새벌도 도로관리사업소",
    "새벌도도 로관리사업소",  # OCR이 띄어쓰기를 엉뚱한 데 넣음
    "한누리도  보건환경연구원",  # 두 칸 띄움
    "가상도 산림환경연구소",
    "가상시 상수도사업소",
    "가상도 도로건설사업단",
    "가상군 보건소",
    "가상시 공원관리소",
    "가상도 가상출장소",
    "가상시 농업기술센터",
    # 예전 꼴은 그대로
    "김해시", "김 해 군", "경상남도", "가상시", "가상도교육청", "한국가상공사", "가상관리공단",
])
def test_org_matches_agency_names(line):
    assert layout.ORG.match(line)


@pytest.mark.parametrize("line", [
    # 본문 속 언급 — 줄 전체가 기관명이 아니다
    "1.귀사에서 1997.3.1.우리 사업소에 제출한 영업신고 수리 신청에 대하여",
    "가상도 수자원관리사업소에서 알려 드립니다.",
    "가상도 보건환경연구원 검사 결과 통보",
    "가상시 보건소장",
    # 홀로 놓인 짧은 줄 — 앞 한글 2자 이하, 또는 '우리·해당…'으로 시작
    "우리 사업소",
    "우리사업소",
    "우리 가상관리사업소",
    "해당 가상연구원",
    "책임연구원",
    "보건소",
    "선임 연구원",
    # 넣지 않은 끝말 (본문에 흔한 꼴·국가 기관)
    "가상아파트 관리사무소",
    "가상민원센터",
    "가상경찰서",
    "가상시 위원회",
])
def test_org_rejects_body_mentions(line):
    assert not layout.ORG.match(line)


HEAD_DOCNO = (420, [(200, "문서번호", 220), (450, "도관44210-2459", 400), (1000, "시헬일자", 220), (1250, "47. 3.2.", 200)])


def test_agency_header_makes_start_with_docno_only():
    """시행일자 항목명이 OCR로 깨져(시헬일자) 문서번호 신호 하나만 남아도, 기관명 줄이 머리부로 잡혀 시작 쪽"""
    d = page([(200, [(200, "함께 가꾸는 새고장", 600)]),
              (300, [(200, "새벌도도", 200), (420, "로관리사업소", 300)]),
              HEAD_DOCNO,
              (1200, [(200, "제목", 160), (450, "가상 수리 통보", 500)])])
    start, sig = layout.is_start(d)
    assert start and "ORG" in sig and "DOCNO" in sig and "DATE" not in sig


def test_body_mention_in_head_area_is_not_start():
    """머리부 높이에 본문 언급('우리 사업소…')이 있고 다른 문서번호를 인용해도 시작 쪽으로 잡지 않는다"""
    d = page([(200, [(200, "우리", 100), (320, "사업소", 150)]),
              (300, [(200, "가상도 수자원관리사업소에서 알려 드립니다.", 1200)]),
              (500, [(200, "관련: 문서번호 가상 12345-1", 900)])])
    start, sig = layout.is_start(d)
    assert not start and "ORG" not in sig and "DOCNO" in sig


def test_agency_name_below_head_area_is_not_org():
    """기관명 줄이라도 쪽 위 25% 밖(서명란 등)이면 머리부 신호가 아니다"""
    d = page([(300, [(200, "관련: 문서번호 가상 12345-1", 900)]),
              (3000, [(1200, "새벌도 도로관리사업소장", 700)]),
              (3100, [(1200, "새벌도 도로관리사업소", 700)])])
    start, sig = layout.is_start(d)
    assert not start and "ORG" not in sig
