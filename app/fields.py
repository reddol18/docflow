"""색인 칸 스키마 — 칸 목록·표시명·단위·추출 방식·표기 규칙을 설정 파일로 (https://github.com/reddol18/docflow/issues/9).

스키마 파일(`app/field_schemas/*.yaml`)은 두 가지다.
  기본 스키마  `isad_g.yaml` — 칸마다 ISAD(G) 영역(area)이 적혀 있다. 그대로 써도 된다.
  기관 매핑    `gimhae.yaml` 등 — `base:`로 기본 스키마를 가리키고, 칸마다 `isad:`로 기본 스키마의 칸에 잇는다.
쓰는 스키마는 환경변수 FIELD_SCHEMA(파일 경로). 없으면 김해 매핑(지금 운영 자료).

추출 방식(method)
  rule         코드 규칙이 만든다 (`rule:` 이름 — app/graph.py RULES)
  llm_extract  LLM이 OCR 텍스트에서 뽑는다 (`prompt:` 한 줄이 추출 지시문에 들어간다)
  llm_generate LLM이 문장을 지어 쓴다 (요약 등, `prompt:`)
  vocab        LLM이 통제어휘(`vocab:`) 중에서 고른다. 목록에 없는 답은 빈칸
  fixed        사업 고정값(`value:`) — 모든 건에 같은 값
  manual       사람이 입력 (처음엔 빈칸)
  hidden       화면·검색 결과에 안 보이는 칸 (`rule:`로 값을 만들 수 있다)
rule 칸도 `prompt:`를 가질 수 있다 — 그 규칙이 LLM 추출값을 재료로 쓸 때 (김해 문서번호·일자·수신).
코드(검토 표시·손글씨 칸·화면)는 칸 이름이 아니라 rule 이름과 이 파일의 표시 정보로 칸을 찾는다
(https://github.com/reddol18/docflow/issues/72) — 기관 매핑은 칸 이름을 마음대로 지어도 된다.

원본 줄 자르기(crop): 칸에 `crop: recipient|title`을 적으면 그 종류의 인쇄 글자 줄(app/layout.py line_box)을 OCR 상자로
찾아 잘라 두고({doc_id}_{종류}.png), 검토 화면이 그 칸 아래에 보여 준다 (https://github.com/reddol18/docflow/issues/35).
종류마다 칸 하나. 칸 이름과 상관없다 — 기관 매핑이 칸 이름을 바꿔도 된다.

검색(search): keyword 낱말 검색 칸, embed 임베딩 머리 칸, year 연도 필터 칸, columns 검색 결과 화면 열 (기본 보이는 칸 전부).

표기 규칙(normalize)은 칸 값에 차례로 적용하는 후처리다 (NORMALIZE).
칸 검증 규칙(validate: 필수·길이·정규식·코드표·철 안 중복)은 app/field_rules.py — 읽을 때 검사·컴파일한다
(https://github.com/reddol18/docflow/issues/87).

문건 종류(kinds, https://github.com/reddol18/docflow/issues/90): 스키마 맨 위 `kinds:`에 종류 목록(이름·설명·규칙 정규식·
목록 칸)을 적고, 건 단위 칸 하나를 `method: rule, rule: kind`로 둔다. 그 칸 값이 건의 종류다 (규칙이 먼저, 칸에 prompt가 있으면
LLM 추출값을 재료로 — app/kinds.py classify). 종류 칸에는 '필수 + 종류 이름 코드표' 검증 규칙이 저절로 붙고, 순서 칸(order_field)
에는 정수 형식 규칙이 붙는다 (적어 둔 validate가 없을 때). kinds가 없는 스키마는 지금과 같다.
  kinds:
    confidence_min: 0.8          종류 확신도가 이보다 낮으면 검토 표시 '종류 확인' (기본 0.8)
    order_field: list_order      목록 순서를 사람이 정하는 칸 (manual 건 단위 칸, 정수 — 없으면 쪽 순서)
    exclude_field: exception_reason  예외 사유 칸 (manual 건 단위 칸) — 사유가 적힌 건은 목록에서 빠진다
    pages_field: page_count      면수 칸 (건 단위 칸, 정수 — 없으면 건의 쪽 수)
    items:
      - name: 증거서류            종류 이름 (종류 칸에 들어가는 값)
        description: …            설명 (화면·LLM 지시문에)
        match: ['[갑을] ?제?[0-9]+호증']   규칙: 첫 쪽 OCR 줄에서 찾을 정규식 (field_rules.compile_pattern으로 거름)
        list: {title: 증거목록, columns: [...]}  목록 칸 — 납품 양식 시트와 같은 꼴 (app/kinds.py load_lists가 검사)
"""
import dataclasses
import functools
import json
import math
import os
import re
from pathlib import Path

import yaml

from app import field_rules, layout

DIR = Path(__file__).parent / "field_schemas"
BASE = DIR / "isad_g.yaml"  # 기본 스키마 (ISAD(G))
DEFAULT = DIR / "gimhae.yaml"  # 지금 운영 자료(김해 인·허가)의 기관 매핑

METHODS = ("rule", "llm_extract", "llm_generate", "vocab", "fixed", "manual", "hidden")
LLM = ("llm_extract", "llm_generate", "vocab")
LEVELS = ("volume", "document")  # 철 / 건
# ISAD(G) 2판 7개 영역
AREAS = {"identity": "식별", "context": "배경", "content": "내용과 구조", "access": "열람과 이용 조건",
         "allied": "관련 자료", "notes": "주기", "control": "기술 통제"}
NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")
# 문서 dict·검색 결과에 같은 이름의 키가 따로 있다
RESERVED = {"doc_id", "vol", "pages", "flags", "reviewed", "edited", "rrf", "vector_rank", "keyword_rank", "body",
            "score", "year"}
FIELD_KEYS = {"name", "label", "level", "method", "area", "isad", "prompt", "vocab", "value", "rule", "normalize",
              "derive_from", "flag_key", "note", "validate", "crop"}
TOP_KEYS = {"name", "base", "fields", "extract", "search", "note", "kinds"}
KIND_RULE = "kind"  # 문건 종류 칸의 rule 이름 (https://github.com/reddol18/docflow/issues/90)
KINDS_KEYS = {"items", "confidence_min", "order_field", "exclude_field", "pages_field"}
KIND_KEYS = {"name", "description", "match", "list"}
KINDS_MAX = 50  # 종류 수 상한
KIND_MATCH_MAX = 20  # 종류 하나의 규칙 정규식 수 상한
KIND_NAME_MAX = 50
KIND_DESC_MAX = 200
ORDER_PATTERN = "[0-9]{1,4}"  # 순서 칸에 저절로 붙는 형식 규칙


class SchemaError(ValueError):
    pass


# ---------- 표기 규칙 ----------

UNKNOWN = re.compile(r"(미상|불명|알\s*수\s*없음|unknown)", re.I)
DECADE = re.compile(r"(\d{3})0\s*년대")
LOC_WORDS = re.compile(r"(서고|서가|층|열|번|제)")


def date_unknown(v):
    """생산시기 미상 → 9999-99-99"""
    return "9999-99-99" if UNKNOWN.fullmatch(v.strip()) else v


def decade(v):
    """'1950년대' → '1950-00-00 ~ 1959-00-00'"""
    m = DECADE.fullmatch(v.strip())
    return f"{m.group(1)}0-00-00 ~ {m.group(1)}9-00-00" if m else v


def location(v):
    """위치를 '서고-서가-층-열'로. 숫자·기호 네 마디를 찾으면 '-'로 잇고, 아니면 그대로 둔다 (형식 검사는 출력 단계)"""
    parts = [p for p in re.split(r"[\s\-_/.,]+", LOC_WORDS.sub(" ", v)) if p]
    return "-".join(parts) if len(parts) == 4 and all(re.fullmatch(r"[0-9A-Za-z]+", p) for p in parts) else v


HANJA_TABLE = DIR / "hanja_hangul.tsv"  # Unicode Unihan kHangul 대표 음 (scripts/build_hanja_table.py)
_hanja = None


def hanja_hangul(v):
    """한자 → 한글 음 (글자마다 대표 음 하나, 두음법칙 없음). 표에 없는 글자는 그대로 둔다"""
    global _hanja
    if _hanja is None:  # 다 만든 뒤 한 번에 넣는다 — 문서 하위 그래프가 여러 스레드에서 돌 때 덜 찬 표를 보지 않게
        table = {}
        for line in HANJA_TABLE.read_text(encoding="utf-8").splitlines():
            if line and not line.startswith("#"):
                h, k = line.split("\t")
                table[ord(h)] = k
        _hanja = table
    return v.translate(_hanja)


NORMALIZE = {"date_unknown": date_unknown, "decade": decade, "location": location, "hanja_hangul": hanja_hangul,
             "strip": str.strip}


def normalize(field, value):
    v = "" if value is None else str(value)
    for n in field.get("normalize", ()):
        v = NORMALIZE[n](v)
    return v


def normalize_input(s, values):
    """사람이 고친 값 {칸: 값}에도 같은 표기 규칙을 적용한다 (검토·수정·검사 입력). 모르는 칸은 그대로"""
    by = by_name(s)
    return {k: normalize(by[k], v) if k in by else v for k, v in values.items()}


# ---------- 읽기·검사 ----------

def _str(f, k, where):
    if not isinstance(f.get(k), str) or not f[k].strip():
        raise SchemaError(f"{where}: {k} 없음")


def _validate(f, where, root):
    """칸 검증 규칙 읽기 (app/field_rules.py). 사람이 고칠 수 있는 건 단위 칸만 — 숨김·철 단위 칸은 표시를 볼 자리가 없고,
    고정값 칸은 고칠 수 없어 풀 수 없는 표시가 생긴다 (editable과 같은 기준)"""
    if not is_editable(f):
        raise SchemaError(f"{where}: validate는 사람이 고칠 수 있는 건 단위 칸만 (숨김·고정값·철 단위 칸 제외)")
    try:
        f["validate"] = field_rules.compile_rules(f["validate"], root)
    except field_rules.RuleError as e:
        raise SchemaError(f"{where}: {e}") from None


def _field(f, i, base_names, root=None):
    where = f"fields[{i}]"
    if not isinstance(f, dict):
        raise SchemaError(f"{where}: 항목이 아님")
    extra = set(f) - FIELD_KEYS
    if extra:
        raise SchemaError(f"{where}: 모르는 키 {sorted(extra)}")
    for k in ("name", "label", "level", "method"):
        _str(f, k, where)
    where = f"칸 {f['name']}"
    if not NAME.fullmatch(f["name"]) or f["name"] in RESERVED:
        raise SchemaError(f"{where}: 이름은 영문 소문자·숫자·_ (예약어 제외)")
    if f["level"] not in LEVELS:
        raise SchemaError(f"{where}: level은 {LEVELS} 중 하나")
    m = f["method"]
    if m not in METHODS:
        raise SchemaError(f"{where}: 모르는 추출 방식 {m!r}")
    if m in LLM:
        _str(f, "prompt", where)
    if "prompt" in f and m not in (*LLM, "rule"):
        raise SchemaError(f"{where}: prompt는 LLM·규칙 칸만")
    if m == "vocab" and (not isinstance(f.get("vocab"), list) or not f["vocab"]
                        or not all(isinstance(x, str) and x for x in f["vocab"])):
        raise SchemaError(f"{where}: vocab 목록 없음")
    if m == "fixed" and not isinstance(f.get("value"), str):
        raise SchemaError(f"{where}: 고정값(value) 없음")
    if m == "rule":
        _str(f, "rule", where)
    if "rule" in f and m not in ("rule", "hidden"):
        raise SchemaError(f"{where}: rule은 rule·hidden 칸만")
    if f["level"] == "volume" and m not in ("fixed", "manual"):
        raise SchemaError(f"{where}: 철 단위 칸은 지금 fixed·manual만 (철 단위 추출은 아직 없음)")
    norm = f.get("normalize", [])
    if not isinstance(norm, list) or any(n not in NORMALIZE for n in norm):
        raise SchemaError(f"{where}: 모르는 표기 규칙 {norm!r} (가능: {sorted(NORMALIZE)})")
    if base_names is None:
        if f.get("area") not in AREAS:
            raise SchemaError(f"{where}: 기본 스키마 칸에는 ISAD(G) 영역(area: {list(AREAS)})이 있어야 함")
    elif f.get("isad") not in base_names:
        raise SchemaError(f"{where}: isad가 기본 스키마 칸 이름이 아님 ({f.get('isad')!r})")
    if "validate" in f:
        _validate(f, where, root)
    if "crop" in f and (f["crop"] not in layout.LINE_KINDS or not is_shown(f)):
        raise SchemaError(f"{where}: crop은 보이는 건 단위 칸에 {list(layout.LINE_KINDS)} 중 하나")


def parse(s, base=None, root=None):
    """스키마 dict 검사. base(기본 스키마 dict)를 주면 기관 매핑으로 본다. 빠진 항목·모르는 방식은 SchemaError.
    root = 스키마 파일 폴더 (validate.code_table 경로의 기준 — 파일에서 읽을 때 load가 준다)"""
    if not isinstance(s, dict):
        raise SchemaError("스키마가 객체가 아님")
    extra = set(s) - TOP_KEYS
    if extra:
        raise SchemaError(f"모르는 키 {sorted(extra)}")
    _str(s, "name", "스키마")
    fl = s.get("fields")
    if not isinstance(fl, list) or not fl:
        raise SchemaError("fields 없음")
    base_names = {f["name"] for f in base["fields"]} if base else None
    for i, f in enumerate(fl):
        _field(f, i, base_names, root)
    names = [f["name"] for f in fl]
    if len(set(names)) != len(names):
        raise SchemaError(f"칸 이름 중복: {sorted({n for n in names if names.count(n) > 1})}")
    crops = [f["crop"] for f in fl if "crop" in f]
    if len(set(crops)) != len(crops):
        raise SchemaError(f"crop 중복: {sorted({c for c in crops if crops.count(c) > 1})}")
    by = {f["name"]: f for f in fl}
    for f in fl:
        for k in ("derive_from", "flag_key"):
            if k in f and f[k] not in by:
                raise SchemaError(f"칸 {f['name']}: {k}가 없는 칸 {f[k]!r}")
        if "derive_from" in f and "rule" not in f:
            raise SchemaError(f"칸 {f['name']}: derive_from에는 rule이 있어야 함")
    if any("prompt" in f for f in fl):
        ex = s.get("extract")
        if not isinstance(ex, dict) or set(ex) - {"preamble", "rules"}:
            raise SchemaError("extract(preamble·rules) 없음 — prompt가 있는 칸이 있다")
        for k in ("preamble", "rules"):
            _str(ex, k, "extract")
    shown = [f["name"] for f in fl if f["method"] != "hidden" and f["level"] == "document"]
    se = s.get("search") or {}
    if not isinstance(se, dict) or set(se) - {"keyword", "embed", "year", "columns"}:
        raise SchemaError("search는 keyword·embed·year·columns만")
    for k in ("keyword", "embed", "columns"):  # columns = 검색 결과 화면의 열 (순서대로)
        v = se.setdefault(k, list(shown))
        # 숨김·철 단위 칸은 넣지 않는다 — 검색 순위로 숨긴 값이 드러나지 않게
        if not isinstance(v, list) or not v or any(n not in shown for n in v):
            raise SchemaError(f"search.{k}: 보이는 건 단위 칸 이름 목록이어야 함")
    if se.get("year") is not None and se["year"] not in by:
        raise SchemaError(f"search.year: 없는 칸 {se['year']!r}")
    se.setdefault("year", None)
    s["search"] = se
    if "kinds" in s or any(f.get("rule") == KIND_RULE for f in fl):
        _kinds(s, by)
    return s


def _kinds(s, by):
    """문건 종류(kinds) 읽기·검사 (https://github.com/reddol18/docflow/issues/90). 종류 칸에 '필수 + 종류 이름 코드표',
    순서 칸에 정수 형식 규칙을 붙인다 (기계 검수 — 검토 표시·출력 전 검증이 같은 규칙). 다시 읽어도 같은 결과"""
    k = s.get("kinds")
    kfs = [f for f in s["fields"] if f.get("rule") == KIND_RULE]
    if not isinstance(k, dict):
        raise SchemaError("kinds 없음 — rule: kind 칸에는 스키마 kinds(종류 목록)가 있어야 함")
    if len(kfs) != 1 or kfs[0]["method"] != "rule" or kfs[0]["level"] != "document":
        raise SchemaError("kinds에는 rule: kind인 건 단위 rule 칸이 꼭 하나 있어야 함")
    extra = set(k) - KINDS_KEYS
    if extra:
        raise SchemaError(f"kinds: 모르는 키 {sorted(extra)}")
    items = k.get("items")
    if not isinstance(items, list) or not items or len(items) > KINDS_MAX:
        raise SchemaError(f"kinds.items: 종류 목록 1~{KINDS_MAX}개")
    names = []
    for i, it in enumerate(items):
        where = f"kinds.items[{i}]"
        if not isinstance(it, dict):
            raise SchemaError(f"{where}: 항목이 아님")
        extra = set(it) - KIND_KEYS
        if extra:
            raise SchemaError(f"{where}: 모르는 키 {sorted(extra)}")
        for key in ("name", "description"):
            _str(it, key, where)
        it["name"] = it["name"].strip()
        if len(it["name"]) > KIND_NAME_MAX or CONTROL_CHARS.search(it["name"]):
            raise SchemaError(f"{where}: name은 {KIND_NAME_MAX}자까지, 제어 문자 없이")
        if len(it["description"]) > KIND_DESC_MAX:  # 추출 지시문에 들어간다 — 문서마다 입력 토큰
            raise SchemaError(f"{where}: description은 {KIND_DESC_MAX}자까지")
        names.append(it["name"])
        m = it.setdefault("match", [])
        if not isinstance(m, list) or len(m) > KIND_MATCH_MAX:
            raise SchemaError(f"{where}: match는 정규식 목록 ({KIND_MATCH_MAX}개까지)")
        try:
            it["match"] = [p if isinstance(p, re.Pattern) else field_rules.compile_pattern(p) for p in m]
        except field_rules.RuleError as e:
            raise SchemaError(f"{where}: match {str(e).replace('validate.pattern', '정규식')}") from None
        if "list" in it and not isinstance(it["list"], dict):
            raise SchemaError(f"{where}: list는 시트 양식 (title·columns)")
    if len(set(names)) != len(names):
        raise SchemaError(f"kinds.items: 종류 이름 중복 {sorted({n for n in names if names.count(n) > 1})}")
    cm = k.setdefault("confidence_min", 0.8)
    if isinstance(cm, bool) or not isinstance(cm, (int, float)) or not 0 <= cm <= 1:
        raise SchemaError("kinds.confidence_min은 0~1 숫자")
    kf = kfs[0]
    used = {kf["name"]}
    for key, manual in (("order_field", True), ("exclude_field", True), ("pages_field", False)):
        n = k.get(key)
        if n is None:
            continue
        f = by.get(n) if isinstance(n, str) else None
        if f is None or not is_shown(f) or (manual and f["method"] != "manual") or n in used:
            raise SchemaError(f"kinds.{key}: {'사람 입력(manual) ' if manual else ''}건 단위 칸 이름이어야 함 "
                              f"(종류 칸·다른 kinds 칸과 달라야 함, 받은 값 {n!r})")
        used.add(n)
    # 종류 칸: 필수 + 종류 이름만 (적어 둔 다른 규칙 — 길이 등 — 은 함께 둔다. 코드표를 따로 주면 종류 이름과 겹쳐 거부)
    r = kf.get("validate") or field_rules.Rules()
    if r.codes is not None and r.codes != frozenset(names):
        raise SchemaError(f"칸 {kf['name']}: 종류 칸의 코드표는 kinds.items 이름이 정한다 (validate.code_table을 쓰지 않는다)")
    kf["validate"] = dataclasses.replace(r, required=True, codes=frozenset(names))
    if any(field_rules.check_value(kf["validate"], n, skip=("code_table",)) for n in names):
        raise SchemaError(f"칸 {kf['name']}: 종류 이름이 그 칸의 길이·정규식 규칙과 안 맞음")
    of = by.get(k.get("order_field"))
    if of is not None and "validate" not in of:
        of["validate"] = field_rules.Rules(pattern=field_rules.compile_pattern(ORDER_PATTERN))


CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def _read(path):
    try:
        return yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise SchemaError(f"{Path(path).name}: YAML 오류 {e}") from None


def load(path=None):
    """스키마 파일을 읽고 검사한다. base:가 있으면 같은 폴더의 기본 스키마도 읽어 isad 연결을 확인한다"""
    path = Path(path or os.environ.get("FIELD_SCHEMA") or DEFAULT)
    s = _read(path)
    base = None
    if isinstance(s, dict) and s.get("base"):
        bp = path.parent / s["base"]
        if bp.parent != path.parent or not bp.is_file():
            raise SchemaError(f"base 파일 없음: {s['base']!r} (같은 폴더의 파일 이름)")
        base = parse(_read(bp), root=bp.parent)
    return parse(s, base, root=path.parent)


# ---------- 쓰기 ----------

def by_name(s):
    return {f["name"]: f for f in s["fields"]}


def doc_fields(s):
    """문서마다 값을 두는 칸 (철 단위 고정값도 '전 건에 채움'이라 포함)"""
    return [f for f in s["fields"] if f["level"] == "document" or f["method"] == "fixed"]


def shown(s):
    """화면·검색 결과에 보이는 건 단위 칸 이름 (숨김 제외, 스키마 순서)"""
    return tuple(f["name"] for f in s["fields"] if is_shown(f))


def editable(s):
    """사람이 고칠 수 있는 칸 (숨김·고정값 제외)"""
    return tuple(f["name"] for f in s["fields"] if is_editable(f))


def is_editable(f):
    """사람이 고칠 수 있는 칸인가 (editable과 같은 기준 — 칸 검증 규칙도 이 칸에만)"""
    return f["method"] not in ("hidden", "fixed") and f["level"] == "document"


def labels(s):
    return {f["name"]: f["label"] for f in s["fields"]}


def flag_keys(s):
    """{검토 표시 키: 사람이 고치는 칸} — 김해는 일련번호(serial) 표시를 문서번호(docno) 칸에서 고친다"""
    return {f["flag_key"]: f["name"] for f in s["fields"] if "flag_key" in f}


def flag_key(field):
    """칸의 검토 표시가 붙는 키 (스키마 flag_key, 없으면 칸 이름) — 기본값은 여기 한 곳"""
    return field.get("flag_key", field["name"])


def by_rule(s, rule):
    """rule 이름으로 칸 찾기 (없으면 None). 코드는 칸 이름 대신 이것으로 칸을 찾는다
    (https://github.com/reddol18/docflow/issues/72 — 기관 매핑은 칸 이름을 마음대로 짓는다). 같은 rule이 둘이면 앞 칸"""
    return next((f for f in s["fields"] if f.get("rule") == rule), None)


def line_crops(s):
    """{칸 이름: 잘라 둘 줄 종류} — 스키마 crop: (layout.LINE_KINDS 순서)"""
    by = {f["crop"]: f["name"] for f in s["fields"] if "crop" in f}
    return {by[k]: k for k in layout.LINE_KINDS if k in by}


def is_shown(f):
    """화면·검색 결과에 보이는 건 단위 칸인가 (shown과 같은 기준)"""
    return f["method"] != "hidden" and f["level"] == "document"


def prompt_fields(s):
    return [f for f in s["fields"] if "prompt" in f]


def extract_prompt(s):
    """LLM 추출 지시문. prompt가 있는 칸이 없으면 None (LLM을 부르지 않는다)"""
    items = prompt_fields(s)
    if not items:
        return None
    lines = []
    for f in items:
        extra = f" (다음 중 하나: {', '.join(f['vocab'])})" if f["method"] == "vocab" else ""
        if f.get("rule") == KIND_RULE:  # 문건 종류 — 종류 이름과 설명 (https://github.com/reddol18/docflow/issues/90)
            extra = (" (다음 중 하나, 이름만 적는다: "
                     + "; ".join(f"{it['name']} = {it['description'].strip()}" for it in s["kinds"]["items"]) + ")")
        lines.append(f"- {f['name']}: {f['prompt']}{extra}")
    first, *rest = (f["name"] for f in items)
    example = "{" + ", ".join([f'"{first}": {{"value": "...", "confidence": 0.0}}', *(f'"{n}": {{...}}' for n in rest)]) + "}"
    ex = s["extract"]
    return (f"{ex['preamble'].strip()}\n\n아래 {len(items)}칸을 뽑는다.\n" + "\n".join(lines)
            + f"\n\n{ex['rules'].strip()}\n출력: JSON 객체 하나\n{example}")


def parse_extract(s, content):
    """추출 응답 JSON 글자 → prompt 칸별 {value, confidence}. 모양이 틀린 칸은 빈 값·확신도 0, JSON 자체가 깨지면 ValueError.
    틀린 칸을 알려 주지 않는 너그러운 읽기 — 지금은 빈 추출 값(parse_extract(s, "{}"))을 만들 때만 쓴다.
    운영 추출·평가 하네스의 응답 판정은 validate_extract (https://github.com/reddol18/docflow/issues/27)"""
    out = json.loads(content)
    if not isinstance(out, dict):
        out = {}

    def cell(v):
        v = v if isinstance(v, dict) else {}
        try:
            conf = float(v.get("confidence") or 0)
        except (TypeError, ValueError):
            conf = 0.0
        return {"value": str(v.get("value") or ""), "confidence": conf}
    return {f["name"]: cell(out.get(f["name"])) for f in prompt_fields(s)}


class ExtractInvalid(ValueError):
    """운영 추출 응답이 스키마에 맞지 않음 (https://github.com/reddol18/docflow/issues/27).
    메시지는 칸 이름·오류 종류만 — 응답 값(OCR에서 온 원문)은 넣지 않는다 (서버 로그에 그대로 남아도 되게)"""


class Extracted(dict):
    """validate_extract 결과: prompt 칸별 {value, confidence} (보통 dict처럼 쓴다) + 틀린 칸.
    failed  모양이 틀려 빈 값으로 둔 칸 이름 (스키마 순서)
    problems  칸마다 오류 분류 ('recipient: model_type' 꼴 — 칸 이름·종류만, 응답 값 없음. 서버 로그용)"""
    failed: tuple = ()
    problems: tuple = ()


@functools.cache
def _cell_model():
    """추출 응답의 칸 하나 {value, confidence} pydantic 모델 — 처음 쓸 때 만든다 (pydantic은 여기서만 불러온다:
    평가 하네스 eval/promptfoo가 문서마다 Python을 새로 띄워 이 모듈을 부르므로, 불러오는 비용을 쓰는 곳으로 미룬다).
    value: 글자·숫자(글자로 바꿈 — 예전 parse_extract도 받던 것. 정수인 소수는 정수 꼴, NaN·Infinity는 validate_extract가
    틀린 칸으로)·null. confidence: 0~1 숫자 (문자열 "0.9"·true·범위 밖은 틀림).
    다른 키는 버린다"""
    from typing import Annotated

    from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt, StrictStr

    class ExtractCell(BaseModel):
        model_config = ConfigDict(extra="ignore", strict=True)
        value: StrictStr | StrictInt | StrictFloat | None
        confidence: Annotated[float, Field(ge=0, le=1)]
    return ExtractCell


def validate_extract(s, content):
    """추출 응답(운영 app/llm.extract, 평가 하네스 eval/promptfoo check.py·gate.py가 같이 씀) → Extracted.
    칸마다 따로 본다 (https://github.com/reddol18/docflow/issues/27): 칸이 없음·null·객체가 아님(문자열 등)·value가 글자/숫자가
    아님·confidence가 숫자가 아님·0~1 밖이면 그 칸만 빈 값·확신도 0으로 두고 failed에 넣는다. 맞는 칸은 값을 그대로 쓴다.
    응답 전체가 JSON 객체가 아닐 때만 ExtractInvalid (부른 쪽이 그 문서의 추출 칸을 모두 실패로).
    모르는 칸은 버린다. pydantic 오류는 입력 값을 싣기 때문에 위치·종류만 옮긴다 (include_input=False)"""
    from pydantic import ValidationError
    try:
        out = json.loads(content)
    except (TypeError, ValueError):
        raise ExtractInvalid("JSON이 아님") from None
    if not isinstance(out, dict):
        raise ExtractInvalid(f"JSON 객체가 아님 ({type(out).__name__})")
    model = _cell_model()
    res, failed, probs = Extracted(), [], []
    for f in prompt_fields(s):
        n = f["name"]
        res[n] = {"value": "", "confidence": 0.0}
        if out.get(n) is None:
            failed.append(n)
            probs.append(f"{n}: {'null' if n in out else '칸 없음'}")
            continue
        try:
            c = model.model_validate(out[n])
        except ValidationError as e:
            failed.append(n)
            probs += [n + "".join(f".{x}" for x in err["loc"]) + f": {err['type']}"
                      for err in e.errors(include_input=False, include_url=False, include_context=False)]
            continue
        v = c.value
        if isinstance(v, float) and not math.isfinite(v):  # NaN·Infinity(json이 받아 줌)는 값이 아니다
            failed.append(n)
            probs.append(f"{n}.value: finite_number")
            continue
        if isinstance(v, float) and v.is_integer():  # 12345.0 → "12345" (문서번호·연도 등이 소수점 꼴로 오면)
            v = int(v)
        res[n] = {"value": "" if v is None else str(v), "confidence": float(c.confidence)}
    res.failed, res.problems = tuple(failed), tuple(probs)
    return res


def assemble(s, llm_out, rule_values):
    """칸 값 조립: 방식별 원천 → 통제어휘 확인 → 표기 규칙. llm_out = {칸: {value, confidence}}"""
    out = {}
    for f in doc_fields(s):
        m = f["method"]
        if m == "fixed":
            v = f["value"]
        elif "rule" in f:
            v = rule_values.get(f["rule"], "")
        elif m in LLM:
            v = str((llm_out.get(f["name"]) or {}).get("value") or "")
        else:
            v = ""
        if m == "vocab" and v not in f["vocab"]:
            v = ""
        out[f["name"]] = normalize(f, v)
    return out


def search_text(s, values):
    """낱말 검색 대상 글자 (search.keyword 칸을 공백으로 이음)"""
    return " ".join(str(values.get(k) or "") for k in s["search"]["keyword"])


def embed_text(s, values):
    """임베딩에 넣는 머리 (search.embed 칸 '표시명: 값' 줄)"""
    lab = labels(s)
    return "\n".join(f"{lab[k]}: {values.get(k) or ''}" for k in s["search"]["embed"])


def year_of(s, values):
    """연도 필터용 정수: search.year 칸 값 앞 네 자리. 미상(9999)은 None"""
    k = s["search"]["year"]
    v = str(values.get(k) or "") if k else ""
    return int(v[:4]) if v[:4].isdigit() and v[:4] != "9999" else None


def check_rules(s, known):
    """스키마의 rule 이름이 코드에 있는지 (graph가 불러올 때 확인)"""
    bad = sorted({f["rule"] for f in s["fields"] if "rule" in f} - set(known))
    if bad:
        raise SchemaError(f"모르는 rule {bad} (가능: {sorted(known)})")


SCHEMA = load()
