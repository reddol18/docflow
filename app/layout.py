"""OCR 결과(단어 상자)에 거는 규칙들. LLM은 쓰지 않는다.

PoC 스크립트에서 가져왔다. 파일 경로 대신 쪽 dict({"page","lines","items"})를 받도록만 바꿨다.
  문서 시작 판별·항목 값 자르기   scripts/gt_draft.py
  손글씨 칸 위치 찾기            scripts/crop_fields.py (머리부 비율을 인자로 받게 바꿈)
  수신 보정                     scripts/recipient_fix.py
  일련번호·날짜 풀이, 비교용 정규화 scripts/hw_score.py, scripts/score_extract.py
"""
import difflib
import re


def sp(word):
    """'문서번호' → 글자 사이 공백 허용 정규식."""
    return r"\s*".join(map(re.escape, word))


FIELDS = {
    # 첫 글자가 틀리게 읽혀도('둔서번호', '근서번흐'), 끝 글자 호/흐, 일자/인지 혼동도 잡는다
    "docno": re.compile(r"(?:[가-힣]\s*)?서\s*번\s*[호흐]\s*[:：]?\s*"),
    "date": re.compile(r"시\s*행\s*[일인입]\s*[자지]\s*[:：]?\s*"),
    "recipient": re.compile(r"(?<![가-힣])" + sp("수신") + r"(?!\s*자)\s*[:：]?\s*"),
    "title": re.compile(r"(?<![가-힣])" + sp("제목") + r"\s*[:：]?\s*"),
}
# 값 뒤에 붙어 나오는 결재란·처리란 단어. 여기서 값을 끊는다.
STOP = re.compile(
    r"^(취\s*급|보\s*존|보존기간|공개여부|선\s*결|전\s*결|접\s*수|처리과|결재|지\s*시|"
    r"시\s*장|군\s*수|부시장|부군수|과\s*장|국\s*장|실\s*장|계\s*장|담당|경\s*유|참\s*조|기\s*안|협\s*조)"
)
# 지방 소속기관 꼴 기관명 줄 ('새벌도 도로관리사업소', '한누리도 보건환경연구원' — https://github.com/reddol18/docflow/issues/173).
# 소속기관 이름은 길고(시·도 이름 + 기관 이름) OCR이 띄어쓰기를 아무 데나 넣어, 끝말 앞 한글 3~12자(사이 공백 허용)를 받는다.
# 앞 한글이 2자 이하면 받지 않는다 — '우리 사업소', '책임연구원'처럼 본문·서명란에 홀로 놓인 줄.
# 항목명·결재란 낱말(수신·수신처·발신·제목·붙임·참조·경유·협조·기안·과장…)이나 가리키는 말(우리·해당·상기·관내…)로 시작하는 줄도 뺀다
# — '수신 가상시 상수도사업소'처럼 수신·참조 값으로 기관명이 놓인 줄. 글자 사이 공백은 있어도 없어도 같다.
# 한 글자 말(위·이·동·본·당·귀·각)은 기관 이름 첫 글자(이천·동부·당진…)와 겹쳐 뒤에 띄어쓰기가 있을 때만 뺀다.
# 끝말은 본문에서 흔한 낱말 꼴(센터·사무소·위원회 등)과 국가 기관(경찰서·세무서)은 넣지 않았다.
# 민간 연구소·연구원 이름 줄('가상환경기술연구소')도 같은 꼴이라 받는다 — 머리부 기관명 줄이면 발신 기관이라 의도한 것이다.
AGENCY_SUFFIX = ("사업소", "사업단", "연구원", "연구소", "보건소", "관리소", "출장소", "농업기술센터")
NOT_ORG_HEAD = ("수신", "발신", "제목", "붙임", "참조", "경유", "협조", "시행", "기안", "결재", "전결", "선결", "접수", "처리",
                "보존", "과장", "계장", "국장", "실장", "담당", "관련", "다음", "우리", "해당", "관할", "소속", "상기", "저희",
                "인근", "관내", "산하")
NOT_ORG_HEAD1 = ("위", "이", "동", "본", "당", "귀", "각")
ORG_BASE = re.compile(r"^\s*김\s*해\s*[시군]\s*$|^\s*(경\s*상\s*남\s*도|[가-힣]{2,6}(시|군|도|청|공사|공단))\s*$")
AGENCY = re.compile(
    r"^\s*(?!(?:" + "|".join(sp(w) for w in NOT_ORG_HEAD) + r")|(?:" + "|".join(NOT_ORG_HEAD1) + r")\s)"
    r"[가-힣](?:\s*[가-힣]){2,11}\s*(?:" + "|".join(sp(s) for s in AGENCY_SUFFIX) + r")\s*$")
ORG = re.compile(ORG_BASE.pattern + "|" + AGENCY.pattern)  # 줄 하나가 기관명 꼴인가 (머리부 판정은 org_head)
# 수신처 목록 머리('수신처', '수 신 처: …') — 앞 쪽 끝 수신처 목록이 다음 쪽 위로 넘어온 경우
RECIPIENT_LIST = re.compile(r"^\s*수\s*신\s*처")
POST = re.compile(r"우\s*[)）:,.\-]?\s*\(?\s*\d{3}\s*[-~]\s*\d{3}")  # '(우)621-701', '우,621-180'
AN = re.compile(r"\[\s*제\s*\d+\s*안\s*\]")
ATTACH = re.compile(r"\[?\s*별\s*지\s*제?\s*\d+\s*호")  # '[별지 제34호 서식]' = 첨부 서식, 시작 쪽 아님
DATE = re.compile(r"(?<!\d)['`‘’]?\s*((?:19|20)?\d{2})(?:\s*[.,·]\s*|\s+)(\d{1,2})\s*[.,]?\s*(\d{1,2})?")


def page_size(items):
    return (max((it["box"][2] for it in items), default=2464),
            max((it["box"][3] for it in items), default=3504))


def rows_of(items):
    """items(line 번호 포함)를 줄별로 모은다."""
    rows = {}
    for it in items:
        rows.setdefault(it["line"], []).append(it)
    return [sorted(rows[k], key=lambda it: it["box"][0]) for k in sorted(rows)]


def field_value(row, rx, page_w):
    """한 줄(단어 목록)에서 항목명 오른쪽 값을 상자 좌표로 잘라낸다.
    단어 사이 간격이 쪽 너비 5%를 넘거나 결재란 단어가 나오면 멈춘다."""
    text, spans = "", []
    for it in row:
        if text:
            text += " "
        spans.append((len(text), len(text) + len(it["text"])))
        text += it["text"]
    m = rx.search(text)
    if not m:
        return None
    end = m.end()
    nxt = {id(a): b["text"] for a, b in zip(row, row[1:])}  # '실','장'처럼 나뉘어 읽힌 결재란 단어
    out, last_x1 = [], None
    for it, (s, e) in zip(row, spans):
        if e <= end:
            last_x1 = it["box"][2]
            continue
        piece = it["text"][max(0, end - s):] if s < end else it["text"]
        if last_x1 is not None and it["box"][0] - last_x1 > 0.05 * page_w and out:
            break
        if (STOP.match(piece) or STOP.match(piece + nxt.get(id(it), ""))) and out:
            break
        if piece.strip():
            out.append(piece)
        last_x1 = it["box"][2]
    return " ".join(out).strip(" :：")


def norm_date(raw):
    if not raw:
        return "", "날짜 없음"
    s = AN.sub(" ", raw)
    s = re.sub(sp("경유"), " ", s)
    if re.search(r"(?<!\d)199\s+\d", s):  # '199 8 . 16' = 연도 끝자리(손글씨)가 빠짐
        return "", "연도 끝자리 빠짐"
    m = DATE.search(s)
    if not m:
        return "", "날짜 형식 못 읽음"
    y, mo, d = int(m.group(1)), int(m.group(2)), m.group(3)
    if y < 100:
        y += 1900 if y >= 50 else 2000
    if not (1990 <= y <= 2005 and 1 <= mo <= 12):
        return "", "날짜 값 이상"
    if not d:
        return "", f"일자 빠짐({y}-{mo:02d})"
    d = int(d)
    if not 1 <= d <= 31:
        return "", "일자 값 이상"
    return f"{y}-{mo:02d}-{d:02d}", ""


def date_of(s):
    return norm_date((s or "").replace("(", " ").replace(")", " "))[0]


def serial_of(s):
    """문자열에서 일련번호(마지막 '-' 뒤 숫자, 없으면 숫자 전부)."""
    s = s or ""
    parts = re.split(r"[-~―—]", s)
    tail = parts[-1] if len(parts) > 1 else s
    return re.sub(r"\D", "", tail)


def prefix_of(docno):
    m = re.search(r"(\d{5})\s*[-~]", docno or "")
    return m.group(1) if m else ""


def norm(s):
    # 비교용: 주식회사=(주), ⓐ=@(아파트) 로 맞춘 뒤 괄호·구분기호를 지운다
    s = (s or "").replace("주식회사", "(주)").replace("ⓐ", "@")
    return re.sub(r"[\s\"'“”‘’.,:：()~\-]", "", s)


# ---------- 문서 시작 판별 (gt_draft.analyze) ----------

def org_head(top):
    """머리부 줄(쪽 위 25%)에 발신 기관명이 있는가.
    시·군·도·청·공사·공단 꼴(ORG_BASE)은 예전 그대로 한 줄만 있으면 된다. 소속기관 꼴(AGENCY, #173)은 머리부에 그런 줄이
    딱 하나이고 수신처 목록 머리가 없을 때만 — 시행문 머리의 발신 기관명은 한 줄뿐인데, 앞 쪽 끝 수신처 목록이 다음 쪽 위로
    넘어오면 '가상시 보건소'·'가상군 보건소'처럼 기관명 줄이 여럿 놓인다 (목록 머리 '수신처'가 같이 넘어오기도 한다)"""
    if any(ORG_BASE.match(ln) for ln in top):
        return True
    if any(RECIPIENT_LIST.match(ln) for ln in top):
        return False
    return sum(1 for ln in top if AGENCY.match(ln)) == 1


def is_start(d):
    """쪽 하나가 새 문서의 첫 쪽인지와 근거 신호."""
    items = d["items"]
    page_w, page_h = page_size(items)
    rows = rows_of(items)
    top = [ln for ln, row in zip(d["lines"], rows) if row and row[0]["box"][1] < 0.25 * page_h]
    sig = []
    if org_head(top):
        sig.append("ORG")
    if any(POST.search(ln) for ln in top):
        sig.append("POST")
    for key, tag in [("docno", "DOCNO"), ("date", "DATE")]:
        if any(field_value(row, FIELDS[key], page_w) is not None for row in rows):
            sig.append(tag)
    # 머리부(기관명·우편번호) + 문서번호나 시행일자, 또는 문서번호 + 시행일자(머리부 없는 기안 표지).
    # 맨 위 3줄에 '별지 제N호'가 있으면 첨부 서식으로 보고 뺀다.
    head = "ORG" in sig or "POST" in sig
    start = (("DOCNO" in sig or "DATE" in sig) and head) or ("DOCNO" in sig and "DATE" in sig)
    if any(ATTACH.search(ln) for ln in d["lines"][:3]):
        start = False
        sig.append("ATTACH")
    return start, sig


# ---------- 손글씨 칸 위치 (crop_fields) ----------

LABELS = {"docno": "문서번호", "date": "시행일자"}
MAX_W = 0.32  # 값 영역 최대 너비 (쪽 너비 비율)
GAP = 0.05  # 이보다 멀리 떨어진 상자는 결재란으로 보고 멈춤


def label_rx(word):
    # 첫 글자나 끝 글자가 빠져 읽혀도 잡는다 ("서번호", "시행일")
    full = r"\s*".join(word)
    alts = [full, r"\s*".join(word[1:]), r"\s*".join(word[:3])]
    return re.compile(r"^\s*(?:" + "|".join(alts) + r")\s*[:：;]?\s*")


RX = {k: label_rx(v) for k, v in LABELS.items()}


def char_w(c):
    if "가" <= c <= "힣":
        return 1.0
    if c == " ":
        return 0.35
    return 0.55


def x_at(it, idx):
    """상자 안 글자 위치 idx의 x좌표를 글자 폭 가중치로 추정한다."""
    t = it["text"]
    tot = sum(map(char_w, t)) or 1
    x0, x1 = it["box"][0], it["box"][2]
    return x0 + (x1 - x0) * sum(map(char_w, t[:idx])) / tot


def find_label(items, key, page_h, head_ratio):
    """항목명 상자를 찾는다. 쪽 위쪽 head_ratio 안에서 가장 먼저 나오는 것."""
    for it in sorted(items, key=lambda it: it["box"][1]):
        if it["box"][1] > head_ratio * page_h:
            break
        m = RX[key].match(it["text"])
        if m:
            return it, m.end()
    return None, 0


def value_box(items, key, head_ratio):
    """항목명 오른쪽 손글씨 값 칸의 상자 [x0,y0,x1,y1]. 못 찾으면 (None, 사유)."""
    items = [it for it in items if it["text"].strip()]
    page_w, page_h = page_size(items)
    it, end = find_label(items, key, page_h, head_ratio)
    if not it:
        return None, "항목명 못 찾음"
    x0, y0, x1, y1 = it["box"]
    h = y1 - y0
    if end == len(it["text"]):  # 항목명만 따로 읽힘
        vx0, last = x1, x1
    else:  # 항목명과 값이 한 상자에 붙어 읽힘
        vx0, last = x_at(it, end), x1
    cy = (y0 + y1) / 2
    for o in sorted(items, key=lambda o: o["box"][0]):
        if o is it or o["box"][0] < last - 5:
            continue
        if abs((o["box"][1] + o["box"][3]) / 2 - cy) > 0.6 * h:
            continue
        if o["box"][0] - last > GAP * page_w or o["box"][0] > vx0 + MAX_W * page_w:
            break
        last = o["box"][2]
    vx1 = min(max(last, vx0) + 0.04 * page_w, vx0 + MAX_W * page_w)
    if vx1 - vx0 < 0.12 * page_w:  # 값이 안 읽혔으면 기본 너비
        vx1 = vx0 + 0.25 * page_w
    pad = 0.45 * h
    return [int(vx0 - 0.01 * page_w), int(cy - h / 2 - pad), int(vx1), int(cy + h / 2 + pad)], ""


# ---------- 수신 보정 (recipient_fix) ----------

LIST_HEAD = re.compile(r"^\s*(수\s*신\s*처|받\s*는\s*곳)\s*[:：;]?\s*(.*)$")
NOISE_TAIL = re.compile(r"\s+\d{1,3}\s*$")  # 줄 끝 쪽 번호
REF = re.compile(r"(?<![가-힣])" + sp("참조") + r"\s*[:：]?\s*")
OFFICE = re.compile(r"^[가-힣()·]{2,}(과장|소장|담당관|실장|국장|처장|청장|서장|원장|단장)$")


def list_span(lines):
    """쪽 아래쪽 '수신처:' / '받는곳' 목록 줄의 번호 범위 (lines[i:j]) 와 첫 줄의 값. 없으면 None.
    bottom_list(값)와 list_box(잘라낼 상자)가 같이 쓴다 — 값과 이미지가 같은 줄"""
    start = max(0, len(lines) - 12)
    for i in range(start, len(lines)):
        m = LIST_HEAD.match(lines[i])
        if not m or not m.group(2).strip() or m.group(2).strip().startswith("참조"):
            continue
        j = i + 1
        while j < len(lines):  # 다음 줄은 쉼표로 이어지는 목록일 때만 붙인다
            nxt = lines[j]
            if re.fullmatch(r"[\s\d\W]*", nxt) or re.match(r"^\s*(붙\s*임|끝)", nxt) or not re.search(r"[,，·]", nxt):
                break
            j += 1
        return i, j, m.group(2)
    return None


def bottom_list(lines):
    """쪽 아래쪽 '수신처:' / '받는곳' 목록. 없으면 빈칸."""
    span = list_span(lines)
    if span is None:
        return ""
    i, j, first = span
    return NOISE_TAIL.sub("", "".join([first, *lines[i + 1:j]])).strip(" :：,.")


def ref_office_row(d):
    """머리부 '참조' 줄의 부서장 값과 그 상자들 (항목명 + 값). 결재란 글자뿐이거나 없으면 ("", []).
    ref_office(값)와 수신 줄 자르기가 같이 쓴다 — 값에 붙는 부서장 줄만 이미지에 들어간다"""
    page_w, page_h = page_size(d["items"])
    for row in rows_of(d["items"]):
        if row[0]["box"][1] > 0.4 * page_h:
            break
        v = field_value(row, REF, page_w)
        if v is None:
            continue
        v = re.sub(r"\s", "", v)
        if OFFICE.match(v) and len(v) <= 12 and not STOP.match(v) and not v.startswith("담당자"):
            hit = _labeled(row, REF, page_w, True, anywhere=True)
            return v, (hit[0] if hit else [])
        return "", []
    return "", []


def ref_office(d):
    """머리부 '참조' 줄의 부서장 값. 결재란 글자뿐이면 빈칸."""
    return ref_office_row(d)[0]


def value_x0(row, rx):
    """항목명 뒤 첫 값 단어의 x 시작점."""
    text = " ".join(it["text"] for it in row)
    m = rx.search(text)
    pos = 0
    for it in row:
        e = pos + len(it["text"])
        if e > m.end() and it["text"][max(0, m.end() - pos):].strip():
            return it["box"][0] if pos >= m.end() else it["box"][2] - 1
        pos = e + 1
    return None


TITLE_ROW = re.compile(r"^\s*\[?\s*(제\W*목|경\W*유)")  # "제'목"·"제 목"도
# 항목명 '제목'이 '제' 한 글자로만 읽힌 상자 ('제', '제 가상사업 승인'처럼 값과 한 상자). 상자가 값 칸 왼쪽(항목명 자리)에서
# 시작할 때만 제목 줄로 본다 — 값 칸에서 따로 읽힌 '제 일가상' 조각은 아님 (title_label)
TITLE_JE = re.compile(r"^\s*\[?\s*제(\W*$|\s+\S)")
# 제목·본문 줄 (항목명이 안 읽혀도): 공문 제목 끝말로 끝나거나, '1.' 같은 본문 번호로 시작하거나, 서술문 끝말이 있는 줄.
# 수신 값(주소·상호·'대표')은 이렇게 끝나지 않는다 (https://github.com/reddol18/docflow/issues/1 사람 표본 회귀)
TITLE_WORDS = ("통보", "교부", "알림", "요청", "회신", "제출", "결과", "신청", "안내", "보고", "승인", "허가",
               "반환", "송부", "통지", "의뢰", "처리", "개최")
TITLE_END = re.compile("(" + "|".join(r"\s*".join(w) for w in TITLE_WORDS) + r")\s*[\])）.]*\s*$")
# 제목 끝말이 OCR에서 자모 하나 틀리게 읽힌 줄 ('회신'→'화신', '신청'→'신정' — https://github.com/reddol18/docflow/issues/188).
# 글자 단위 한 글자 차이는 너무 넓어('통신'·'회사'·'처장'·'의원'도 걸림) 자모 단위 한 개 차이로 좁히고,
# 자모 한 개 차이도 정상 수신 끝말('시청'·'의회'·'교수'·'제철'…)에 흔하므로 제목다운 줄에만 쓴다:
# 끝말 앞에 제목 표지('에 대한'·'에 관한'·'관련'·'협조')나 바르게 읽힌 다른 제목 끝말('…허가 신정')이 있을 때.
# 그 위에 정상 끝말 예외 목록(TITLE_MISREAD_OK)을 보조로 둔다 (PR 239 리뷰)
# 낱말 경계 (PR 239 2차 리뷰): 끝말은 두 글자 낱말이어야 한다 — 앞이 공백·줄 처음, 또는 붙여 쓴 '에대한'·'에관한' 바로 뒤
# (사람 이름 끝 '김승민'·'김신정'은 아님). 표지는 글자 사이를 띄우지 않고, 뒤에 한글이 바로 붙지 않아야 한다
# ('대학교 부속'의 '교 부', '에 대한민국', 부서명 '민원처리과'·'건축허가과'·'민원안내센터'·'교부금'은 아님)
TITLE_END_TAIL = re.compile(r"(?:(?<!\S)|(?<=에대한)|(?<=에관한)|(?<=에 대한)|(?<=에 관한))([가-힣])([가-힣])[\])）.]*\s*$")
TITLE_MARK = re.compile(r"(?:에 ?대한|에 ?관한|관련|협조|" + "|".join(TITLE_WORDS) + r")(?![가-힣])")
TITLE_MISREAD_OK = frozenset({"시청", "의회", "의료", "교수", "교구", "교무", "보호", "보조", "제철", "통제", "성인", "승원"})


def _jamo(s):
    """한글 음절을 초성·중성·종성 번호로 푼다 (종성 없으면 두 개)"""
    out = []
    for ch in s:
        c = ord(ch) - 0xAC00
        out += [c // 588, 19 + c % 588 // 28] + ([47 + c % 28] if c % 28 else [])
    return out


def _one_edit(a, b):
    """두 열의 편집 거리가 정확히 1인가 (바꿈·넣음·뺌 하나)"""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b, strict=True)) == 1
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    return any(long_[:i] + long_[i + 1:] == short for i in range(len(long_)))


def title_end_misread(text):
    """줄 끝말이 제목 끝말과 자모 하나만 다르고, 그 앞에 제목 표지나 다른 제목 끝말이 있는가"""
    m = TITLE_END_TAIL.search(text)
    if not m or m.group(1) + m.group(2) in TITLE_MISREAD_OK or not TITLE_MARK.search(text[:m.start()]):
        return False
    tail = _jamo(m.group(1) + m.group(2))
    return any(_one_edit(tail, _jamo(w)) for w in TITLE_WORDS)


# 상호 표지 — 이런 줄은 '…처리'·'…개최'로 끝나도 제목으로 보지 않는다 ('(주)가상폐기물처리').
# '건설'·'산업'·'공사' 같은 낱말은 제목에도 흔해('주택건설 사업 승인') 넣지 않는다. '대표'는 줄 끝일 때만 ('대표자 변경 신청'은 제목)
COMPANY = re.compile(r"\(\s*[주유합]\s*\)|[㈜㈲]|주식회사|유한회사|대\s*표\W*$")
BODY_ROW = re.compile(r"^\s*(\d{1,2}|[가나다라마바사아자차카타파하])\s*[.)]\s*[가-힣]|"
                      r"(습\s*니\s*다|바\s*랍\s*니\s*다|하\s*오\s*니|하\s*여\s*야)")


def title_or_body(text):
    """수신 다음 줄이 제목·본문으로 보이나 (이어 붙이지 않는다). 제목 끝말(OCR 자모 한 개 오독 포함)은 상호 표지가 없는 줄에만"""
    if TITLE_ROW.match(text) or BODY_ROW.search(text):
        return True
    return bool(TITLE_END.search(text) or title_end_misread(text)) and not COMPANY.search(text)


def title_label(row, x0, page_w):
    """줄이 제목·경유 항목명으로 시작하나. 한 글자 '제' 상자(TITLE_JE)는 값 칸(x0) 왼쪽 항목명 자리에서 시작할 때만"""
    head = " ".join(it["text"] for it in row[:2])
    return bool(TITLE_ROW.match(head) or (TITLE_JE.match(row[0]["text"]) and row[0]["box"][0] < x0 - 0.02 * page_w))


def continuation(rows, i, x0, page_w, max_rows=3):
    """수신 값이 다음 줄로 이어지면 이어 붙인다. 값 칸 x0 근처에서 시작하는 단어만 쓰고,
    줄 맨 앞 '참조' 항목명은 건너뛴다. 제목·경유 줄이나 제목·본문으로 보이는 줄(title_or_body)이 나오면 멈춘다."""
    out = []
    for row in rows[i + 1:i + 1 + max_rows]:
        if title_label(row, x0, page_w):
            break
        cols = [it for it in row if it["box"][0] >= x0 - 0.02 * page_w]
        if not cols or cols[0]["box"][0] > x0 + 0.1 * page_w:
            continue  # 결재란만 있는 줄
        pieces, last = [], None
        for j, it in enumerate(cols):
            nxt = cols[j + 1]["text"] if j + 1 < len(cols) else ""
            if last is not None and it["box"][0] - last > 0.05 * page_w:
                break
            if STOP.match(it["text"]) or STOP.match(it["text"] + nxt):
                break
            pieces.append(it["text"])
            last = it["box"][2]
        if pieces and title_or_body(" ".join(pieces)):
            break
        if pieces:
            out.append(" ".join(pieces))
    return out


def join_lines(parts):
    """이어지는 줄을 띄어쓰기로 잇되, 번지 '1119-'처럼 숫자 뒤 '-'로 끝난 줄은 다음 줄에 붙인다 ('1119-81')"""
    s = ""
    for p in parts:
        s = s + p if re.search(r"\d\s*-$", s) else (f"{s} {p}" if s else p)
    return s


def rule_recipient(d):
    """규칙으로 읽은 수신 값 (여러 줄 이어 붙임). PoC gt_draft.analyze의 수신 부분."""
    page_w, _ = page_size(d["items"])
    rows = rows_of(d["items"])
    rx = FIELDS["recipient"]
    for i, row in enumerate(rows):
        v = field_value(row, rx, page_w)
        if v is None:
            continue
        v = re.sub(r"^\]\s*", "", v)
        if v and not re.match(r"처|내부\s*결재", v):
            x0 = value_x0(row, rx)
            more = continuation(rows, i, x0, page_w) if x0 is not None else []
            v = join_lines([v] + more)
        return v
    return ""


def is_list_ref(val):
    """수신 값이 '수신처 참조'(실제 수신처는 쪽 아래 목록)인가"""
    val = val or ""
    return bool(re.search(r"수\s*신\s*처\s*참\s*조", val)) or norm(val) in ("수신처", "처참조")


# ---------- 수신·제목 줄 자르기 (https://github.com/reddol18/docflow/issues/35) ----------
# 손글씨 칸(value_box)과 달리 인쇄 글자 줄 전체를 자른다: 항목명 + 값, 값이 다음 줄로 이어지면 그 줄까지.
# '수신처 참조'면 머리부 대신 쪽 아래 수신처 목록 줄(bottom_list가 값을 가져오는 줄)을 자른다.

LINE_KINDS = ("recipient", "title")  # 잘라 둘 줄 종류 = 잘라낸 파일 {doc_id}_{종류}.png (스키마 칸의 crop:)
LINE_TOP = 0.6  # 항목명을 찾는 범위 (쪽 위 비율). 아래쪽의 다른 '수신' 줄(붙은 공문)은 보지 않는다
LABEL_ROW = re.compile(r"^\s*\[?\s*(제\s*목|경\s*유|참\s*조|수\s*신|발\s*신|문\s*서\s*번\s*호|시\s*행\s*일\s*자)")
WRAP_X = 0.75  # 제목 첫 줄 끝이 이보다 오른쪽이면 다음 줄로 이어질 수 있다 (쪽 너비 비율)
ENUM = re.compile(r"^\s*(\d{1,2}|[가-하])\s*[.)]")  # 본문 항목 '1.', '가.'


def _row_text(row):
    text, spans = "", []
    for it in row:
        if text:
            text += " "
        spans.append((len(text), len(text) + len(it["text"])))
        text += it["text"]
    return text, spans


def split_rows(rows):
    """OCR이 두 줄을 한 줄 번호로 묶은 경우('참 수 조:… 신:…')를 세로 위치로 다시 나눈다. 줄마다 x 순서"""
    out = []
    for row in rows:
        hs = sorted(it["box"][3] - it["box"][1] for it in row)
        h = hs[len(hs) // 2] or 1
        groups = []
        for it in sorted(row, key=lambda it: (it["box"][1] + it["box"][3]) / 2):
            cy = (it["box"][1] + it["box"][3]) / 2
            if groups and cy - groups[-1][0] <= 0.6 * h:
                g = groups[-1]
                g[1].append(it)
                g[0] = sum((o["box"][1] + o["box"][3]) / 2 for o in g[1]) / len(g[1])
            else:
                groups.append([cy, [it]])
        out += [(g[0], sorted(g[1], key=lambda it: it["box"][0])) for g in groups]
    return [row for _, row in sorted(out, key=lambda x: x[0])]


def _union(boxes):
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def _labeled(row, rx, page_w, stop_words, anywhere=False):
    """항목명 줄에서 항목명부터 값 끝까지의 상자들과 값 시작 x, 값 글자. 항목명이 줄 앞(두 단어 안)에 없으면 None
    (anywhere면 줄 어디든). 값은 field_value와 같은 곳에서 끊는다: 간격 5%, 결재란 단어('실','장'처럼 나뉜 것 포함)"""
    text, spans = _row_text(row)
    m = rx.search(text)
    if not m or (not anywhere and m.start() >= spans[min(1, len(spans) - 1)][1]):
        return None
    end = m.end()
    boxes, vals, vx0, last = [], [], None, None
    for k, (it, (s, e)) in enumerate(zip(row, spans)):
        if e <= m.start():
            continue
        if e <= end:  # 항목명만 든 상자
            boxes.append(it["box"])
            last = it["box"][2]
            continue
        piece = it["text"][max(0, end - s):]
        nxt = row[k + 1]["text"] if k + 1 < len(row) else ""
        if last is not None and it["box"][0] - last > 0.05 * page_w and vals:
            break
        if stop_words and (STOP.match(piece) or STOP.match(piece + nxt)) and vals:
            break
        boxes.append(it["box"])
        if piece.strip():
            vals.append(piece)
            if vx0 is None:
                vx0 = x_at(it, end - s) if s < end else it["box"][0]
        last = it["box"][2]
    return boxes, vx0, " ".join(vals).strip(" :：")


# 항목명 첫 글자를 못 읽은 경우 ('신 내부결재', '스 신 부산시 …') — 왼쪽 항목명 열의 줄에만 쓴다
# 앞 글자로 다른 항목명이 되는 꼴은 뺀다: '발신'·'송신'·'통신'·'회신'·'답신'·'착신', '항목'·'품목'·'과목'·'종목'·'세목'·'조목'·'명목'
FRAG = {"recipient": re.compile(r"^\s*(?:(?:(?:(?![발송통회답착])[가-힣]\s*)?신|수)(?=[\s:：!]|$)"
                                r"|받\s*[는음](?:\s*[이곳](?=[\s:：]))?)\s*[!:：]?\s*"),
        "title": re.compile(r"^\s*(?:(?:(?![항품과종세조명])[가-힣]\s*)?목|제)(?=[\s:：]|$)\s*[:：]?\s*")}


VIA = re.compile(r"^\s*(?:경\s*)?유\s*[.:：]?\s*$")
NO_LABEL = re.compile(r"^")


def _after_via(rows, top, col, page_w, left):
    """항목명 없이 값만 읽힌 수신 줄: 왼쪽 열의 '경유' 줄 다음, 결재란만 있는 줄을 건너뛴 첫 줄 (값 칸에서 시작)"""
    via = next((i for i in col if VIA.match(rows[i][0]["text"]) or VIA.match(_row_text(rows[i][:2])[0])), None)
    if via is None:
        return None, None
    for i in top:
        if i <= via:
            continue
        row = [it for it in rows[i] if it["box"][0] < 0.45 * page_w]
        if not row:
            continue  # 결재란만 있는 줄
        if row[0]["box"][0] <= left or LABEL_ROW.match(row[0]["text"]):
            return None, None  # 다음 항목명(참조·제목) — 값 줄이 없음
        return i, _labeled(row, NO_LABEL, page_w, True)
    return None, None


def _find_label(rows, cand, rx, page_w, stop_words):
    """후보 줄(cand = rows 번호) 가운데 항목명이 처음 나오는 줄. (번호, _labeled 결과) 또는 (None, None)"""
    for i in cand:
        hit = _labeled(rows[i], rx, page_w, stop_words)
        if hit is not None:
            return i, hit
    return None, None


def _next_rows(rows, i, vx0, page_w, h, max_rows, title):
    """항목명 줄 i 다음에 값이 이어지는 줄의 상자들. 값 칸 x(vx0) 근처에서 시작하는 단어만 쓴다.
    다른 항목명 줄(제목·경유 등)이나 본문 항목('1.')이 나오면 멈춘다. 제목은 줄 간격이 벌어져도 멈춘다 (본문과 빈 줄)"""
    out, prev_y = [], rows[i][0]["box"][1]
    for row in rows[i + 1:]:
        if len(out) >= max_rows:
            break
        head = " ".join(it["text"] for it in row[:2])
        if title_label(row, vx0, page_w) or (title and LABEL_ROW.match(head)):
            break
        cols = [it for it in row if it["box"][0] >= vx0 - 0.03 * page_w]
        if not cols or cols[0]["box"][0] > vx0 + 0.1 * page_w:
            if title:
                break
            continue  # 결재란만 있는 줄
        y = min(it["box"][1] for it in cols)
        if title and (y - prev_y > 1.9 * h or ENUM.match(cols[0]["text"])):
            break
        if not title and y - prev_y > 3.5 * h:
            break
        boxes, texts, last = [], [], None
        for j, it in enumerate(cols):
            nxt = cols[j + 1]["text"] if j + 1 < len(cols) else ""
            if last is not None and it["box"][0] - last > 0.05 * page_w:
                break
            if not title and (STOP.match(it["text"]) or STOP.match(it["text"] + nxt)):
                break
            boxes.append(it["box"])
            texts.append(it["text"])
            last = it["box"][2]
        if not boxes:
            continue
        out.append((boxes, " ".join(texts)))
        prev_y = y
    return out


def _pad(box, page_w, h):
    pad = 0.45 * h
    return [int(box[0] - 0.01 * page_w), int(box[1] - pad), int(box[2] + 0.01 * page_w), int(box[3] + pad)]


def list_box(d):
    """쪽 아래 수신처 목록 줄(bottom_list가 읽는 줄)의 상자. 없으면 None"""
    items = [it for it in d["items"] if it["text"].strip()]
    if not items:
        return None
    page_w, _ = page_size(items)
    rows = rows_of(d["items"])  # d["lines"]와 줄마다 맞는다 (OCR 결과는 줄 번호마다 한 줄)
    span = list_span(d["lines"])
    if span is None or len(rows) != len(d["lines"]):
        return None
    sel = rows[span[0]:span[1]]
    boxes = [it["box"] for row in sel for it in row if it["text"].strip()
             and not (re.fullmatch(r"\d{1,3}", it["text"].strip()) and it is row[-1] and len(row) > 1)]  # 줄 끝 쪽 번호
    if not boxes:
        return None
    h = min(b[3] - b[1] for b in boxes)
    return _pad(_union(boxes), page_w, h)


def line_box(d, kind, fix=None, value=None):
    """수신·제목 줄 상자 [x0,y0,x1,y1]. (상자 또는 None, 출처 'head'|'list', 못 찾은 사유).
    d = 문서 첫 쪽 OCR. fix·value = 그 문서 수신 값에 적용된 보정 규칙(fix_recipient 반환, 문서 info.recipient_fix)과
    최종 수신 값. 값과 이미지가 같은 줄을 가리키게 fix_recipient와 같은 판단을 쓴다 (모르면 None — 머리부 OCR 값으로):
      목록  fix가 '목록'이면 쪽 아래 수신처 목록 줄 (bottom_list와 같은 list_span)
      참조  머리부 '참조' 부서장(ref_office와 같은 ref_office_row)이 수신 값에 들어 있으면 그 줄도
    이어지는 줄은 값과 상관없이 값 칸에서 이어지는 원본 줄 (값이 빠뜨린 줄을 사람이 보게)"""
    if kind not in LINE_KINDS:
        raise ValueError(kind)
    items = [it for it in d["items"] if it["text"].strip()]
    if not items:
        return None, "", "OCR 글자 없음"
    page_w, page_h = page_size(items)
    rows = split_rows(rows_of(items))
    title = kind == "title"
    top = [i for i, row in enumerate(rows) if row[0]["box"][1] <= LINE_TOP * page_h]
    i, hit = _find_label(rows, top, FIELDS[kind], page_w, not title)
    if hit is None and top:  # 항목명 첫 글자를 못 읽음 ('신', '스 신'): 왼쪽 항목명 열에서 끝 글자로 찾는다
        left = min(rows[i][0]["box"][0] for i in top) + 0.06 * page_w
        col = [i for i in top if rows[i][0]["box"][0] <= left]
        i, hit = _find_label(rows, col, FRAG[kind], page_w, not title)
        if hit is None and not title:  # 항목명을 아예 못 읽음: 경유 줄 바로 다음의 값 칸 줄
            i, hit = _after_via(rows, top, col, page_w, left)
    if hit is not None:
        boxes, vx0, val = hit
        if not title and (fix == "목록" if fix is not None else is_list_ref(val)):
            lb = list_box(d)
            if lb:
                return lb, "list", ""
        h = min(b[3] - b[1] for b in boxes)
        # 제목은 첫 줄이 오른쪽 끝 가까이까지 찼을 때만 다음 줄로 넘어간다 (아니면 다음 줄은 본문)
        wraps = not title or max(b[2] for b in boxes) > WRAP_X * page_w
        if vx0 is not None and wraps and not re.match(r"내\s*부\s*결", val):
            # 이어지는 줄은 값과 상관없이 원본대로 넣는다 — LLM 값이 줄을 빠뜨렸으면 사람이 이미지에서 알아채야 하므로.
            # 단 '참조' 부서장 줄은 아래 참조 판단(값 규칙과 같음)으로만 넣는다
            office_boxes = [] if title else ref_office_row(d)[1]
            for more, _text in _next_rows(rows, i, vx0, page_w, h, 2 if title else 3, title):
                boxes += [b for b in more if b not in office_boxes]
        if not title:
            office, ref = ref_office_row(d)
            if value is not None:  # 최종 수신 값을 알면: 그 값에 부서장이 들어 있을 때 (붙였든 LLM이 이미 넣었든)
                joins = bool(office) and norm(office) in norm(value)
            else:  # 모르면 fix_recipient 조건을 머리부 OCR 값으로
                joins = bool(val) and not re.match(r"내\s*부\s*결", val) and not is_list_ref(val)
            if office and joins:
                boxes += ref
        return _pad(_union(boxes), page_w, h), "head", ""
    return None, "", "항목명 못 찾음"


# 수신 값에 낱말 하나로 끼어드는 결재란 글자 (https://github.com/reddol18/docflow/issues/1).
# 1990년대 표 양식은 OCR 한 줄에 수신 칸과 결재란이 섞여, LLM·규칙 값 끝(또는 이어 붙인 줄 사이)에 '국장'·'실장'·'국'이 남는다.
# 낱말 전체가 이것일 때만 뗀다 — '환경관리국'·'보건위생과장'처럼 이름에 붙은 글자는 그대로
APPROVAL_WORD = re.compile(r"(?:국|국\s*장|과\s*장|부\s*시\s*장|부\s*군\s*수|실\s*장|계\s*장|담\s*당|심\s*사\s*자|결\s*재|전\s*결|선\s*결)")
RULE_MAX = 60  # 이보다 긴(정규화 글자 수) 규칙 값은 본문까지 읽어 들인 것으로 보고 쓰지 않는다


def strip_approval_tail(val):
    """값 끝에 낱말로 붙은 결재란 글자를 뗀다 ('가상시 가상면 가상리 국' → '가상시 가상면 가상리'). 값이 그 낱말뿐이면 그대로"""
    words = (val or "").split()
    n = len(words)
    while len(words) > 1 and APPROVAL_WORD.fullmatch(words[-1]):
        words.pop()
    return " ".join(words) if len(words) < n else (val or "")  # 뗀 낱말이 없으면 띄어쓰기도 원래 값 그대로


def _lot_digit(words, i):
    """words[i](숫자 한 글자)가 번지 일부로 보이나 — 앞 낱말이 두 글자 넘는 리·동·가·로·길 꼴이고 숫자가 마지막 낱말이 아님"""
    prev = words[i - 1] if i > 0 else ""
    return i + 1 < len(words) and bool(re.fullmatch(r"[가-힣\d]+[리동가로길]", prev))


def clean_rule(val, keep_lot=False):
    """규칙 값(여러 줄 이어 붙임)을 LLM 값과 견줄 꼴로: 낱말로 끼어든 결재란 글자, 글자 하나짜리 기호·숫자 낱말('1', '−')과 '과'·'기',
    맨 앞 한 글자 한글 낱말(항목명 '참조'의 '조' 같은 조각)을 떼고 '_'·'·'는 띄어쓰기로.
    keep_lot=True(값을 채울 때)면 번지로 보이는 숫자 한 글자('가상리 5')는 남긴다 — 견줄 때만 떼고 값에서는 잃지 않게"""
    words = re.sub(r"[_·]", " ", val or "").split()
    keep = []
    for i, w in enumerate(words):
        if APPROVAL_WORD.fullmatch(w) or re.fullmatch(r"과|기", w):  # '과'·'기' = 과장·기안 칸 조각
            continue
        if re.fullmatch(r"[^가-힣A-Za-z]", w) and not (keep_lot and w.isdigit() and _lot_digit(words, i)):
            continue
        keep.append(w)
    if len(keep) > 1 and re.fullmatch(r"[가-힣A-Za-z]", keep[0]):
        keep = keep[1:]
    return " ".join(keep)


# 규칙 값이 다른 항목명 줄까지 읽어 들였으면(OCR이 두 줄을 한 줄로 묶음) 쓰지 않는다
OTHER_LABEL = re.compile(sp("시행일자") + "|" + sp("문서번호") + "|" + sp("경유") + "|" + sp("제목"))


def _in_order(val, rule):
    """val의 낱말(정규화)이 모두 rule(정규화) 안에 차례대로 들어 있나 — LLM이 주소·상호 일부를 빠뜨린 값"""
    nr, pos = norm(rule), 0
    for w in (norm(w) for w in val.split()):
        if not w:
            continue
        k = nr.find(w, pos)
        if k < 0:
            return False
        pos = k + len(w)
    return True


# 규칙 값 뒤에 이어 붙이지 않는 낱말 (결재·처리란 글자, 다른 항목명). 낱말 전체가 이것(뒤에 ':'·숫자만 붙음)일 때만 —
# '일자리경제과'·'시행사'·'심사평가원'·'보존과'처럼 이름 속 글자는 그대로
TAIL_JUNK = re.compile(r"(취급|보존|보존기간|공개여부|선결|전결|접수|접수번호|처리과|결재|시행|시행일자|기안|기안자|협조|경유|"
                       r"참조|심사|심사자|담당자|일자|문서번호|번호|전화|우)[:：]?[\d.\-~()]*")


def merge_with_rule(val, rule):
    """규칙 값을 쓰되 LLM 값(val)과 겹치는 낱말은 LLM 글자·띄어쓰기 그대로 두고, 빠진 부분(앞·가운데·뒤)만 규칙 값 원문에서 채운다.
    OCR 줄 나눔이 만든 띄어쓰기('1119- 81번지', '17번지(주)')가 LLM이 바로 읽은 값을 덮지 않게.
    채운 부분은 원문에서 앞뒤가 붙어 있었으면 붙이고 띄어 있었으면 띄운다. val 낱말이 차례대로 다 안 맞으면 규칙 값 그대로"""
    keep = [i for i, ch in enumerate(rule) if norm(ch)]  # 정규화 글자 k → 원문 위치
    nr = "".join(norm(rule[i]) for i in keep)
    if nr != norm(rule):  # '주식회사' 같은 여러 글자 치환이 있으면 위치를 못 맞춘다
        return rule
    parts, pos, end = [], 0, 0  # parts = [(글자, 앞에 붙임)], pos = 정규화 위치, end = 원문 위치
    for w in val.split():
        nw = norm(w)
        if not nw:
            continue
        k = nr.find(nw, pos)
        if k < 0:
            return rule
        start = keep[k]
        while start > end and not rule[start - 1].isspace() and not norm(rule[start - 1]):
            start -= 1  # 낱말 앞 괄호·따옴표('(주)'의 '(')는 LLM 낱말 쪽으로
        gap = rule[end:start]
        glue = False
        if norm(gap):
            parts.append((gap.strip(), bool(parts) and not gap[:1].isspace()))
            glue = not gap[-1:].isspace()
        parts.append((w, glue))
        pos, end = k + len(nw), keep[k + len(nw) - 1] + 1
    tail = rule[end:]
    words = tail.split()
    for j, w in enumerate(words):  # 뒤에 붙일 부분은 결재·처리란 글자·항목명 낱말에서 끊는다 ('… 대표 접수 2001.1.2')
        if TAIL_JUNK.fullmatch(w):
            tail = tail[:len(tail) - len(tail.lstrip())] + " ".join(words[:j])
            break
    if norm(tail):
        parts.append((tail.strip(), bool(parts) and not tail[:1].isspace()))
    s = ""
    for text, glue in parts:
        s = s + text if glue or not s else f"{s} {text}"
    return s


OVERLAP_MIN = 0.6  # 결재란 낱말이 있던 LLM 값을 규칙 값으로 바꿀 때 — LLM 값 글자 중 규칙 값과 겹쳐야 하는 몫


def _overlap(val, rule):
    """LLM 값(정규화) 글자 중 규칙 값과 같은 차례로 겹치는 몫 (0~1)"""
    a, b = norm(val), norm(rule)
    if not a:
        return 0.0
    return sum(m.size for m in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()) / len(a)


def _usable_rule(rule):
    nr = norm(rule)
    return (bool(nr) and len(nr) <= RULE_MAX and not is_list_ref(rule) and not OTHER_LABEL.search(rule)
            and not re.match(r"\s*(내\s*부\s*결|처|참\s*조)", rule) and not re.search(r"내\s*부\s*결\s*재", rule))


def fix_recipient(d, val):
    """LLM이 뽑은 수신 값을 규칙으로 보정한다. (새 값, 적용한 규칙 이름('·'로 이음) 또는 '')
      목록    '수신처 참조'면 쪽 아래 수신처 목록
      결재란  값 끝의 결재란 낱말('국장'·'실장'·'국' 등)을 뗌
      잘림·규칙  배치 규칙 값(rule_recipient, 결재란 낱말을 뗀 것)이 LLM 값을 차례대로 다 담고 더 길면 규칙 값을 쓴다
              (잘림 = 규칙 값이 LLM 값으로 시작, 규칙 = 가운데·앞을 빠뜨림). LLM 값에 결재란 낱말이 있었으면 길이가 같아도.
              LLM 값과 겹치는 낱말은 LLM 띄어쓰기 그대로 (merge_with_rule)
      참조    머리부 '참조' 부서장을 붙임"""
    val = val or ""
    if is_list_ref(val):
        lst = bottom_list(d["lines"])
        if lst:
            return lst, "목록"
    if not val or re.match(r"내부\s*결", val):
        return val, ""
    why = []
    out = strip_approval_tail(val)
    had_stop = out != val or any(APPROVAL_WORD.fullmatch(w) for w in val.split())
    if out != val:
        why.append("결재란")
    raw = rule_recipient(d)
    rule = clean_rule(raw)  # 견주기용
    # 가운데 결재란 낱말('가상도지사 국장 가상담당관')을 뺀 LLM 값. 견주기(길이·같음·앞부분)는 모두 이 값으로
    core = " ".join(w for w in out.split() if not APPROVAL_WORD.fullmatch(w))
    core = core or out  # 값이 결재란 낱말뿐('과장')이면 그 낱말로 견준다 — 빈 값은 아무 규칙 값에나 '차례대로 들어 있음'이 되므로
    nv, nr = norm(core), norm(rule)
    office = ref_office(d)
    stripped = out
    if _usable_rule(rule) and nr != nv and (
            (len(nr) > len(nv) and _in_order(core, rule))
            or (had_stop and len(nr) >= len(nv) and nr[:2] == nv[:2] and _overlap(core, rule) >= OVERLAP_MIN)):
        # 규칙 값이 LLM 값 + 참조 부서장뿐이면 '참조'로 센다 (부서장 줄이 규칙 값에 이어 붙은 것)
        tag = "참조" if office and nr == nv + norm(office) else ("잘림" if nr.startswith(nv) else "규칙")
        out = merge_with_rule(core, clean_rule(raw, keep_lot=True))  # 채울 때는 번지 숫자를 남긴 값에서
        if norm(out) != nv:  # 붙일 부분이 다 끊겨 LLM 값 그대로면 규칙 이름을 남기지 않는다
            why.append(tag)
    elif _usable_rule(rule) and nr == nv:
        out = core  # 규칙 값(결재란 낱말 없음)과 같으면 가운데 결재란 낱말만 뗀다
    if core != stripped and out != stripped and "결재란" not in why:  # 가운데 결재란 낱말을 뗐다
        why.insert(0, "결재란")
    if office and norm(office) not in norm(out):
        out = f"{out} {office}"
        why.append("참조")
    return out, "·".join(why)
