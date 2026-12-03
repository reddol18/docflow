"""문건 종류 분류와 종류별 목록 (https://github.com/reddol18/docflow/issues/90).

지어낸 소송기록식 철(쪽 10장, 문건 8건)로 분류(규칙·LLM·애매·없음) → 검토 표시 → 사람 확정 → 종류별 목록(순서 변경·제외) →
면수 대조를 앱 전체로 돌린다 (tests/schema_app_probe.py, 새 프로세스). 스키마는 tests/fixtures/schemas/court_kinds.yaml.
LLM·OCR·DB 호출 없음. 이름·번호·사유는 모두 지어낸 것 — 실제 기록·기관 양식을 옮기지 않았다."""
import copy
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from openpyxl import load_workbook

from app import export, fields, kinds

ROOT = Path(__file__).resolve().parent.parent
FIX = Path(__file__).parent / "fixtures"

# 지어낸 소송기록식 철: 쪽 → 첫 쪽 OCR 줄 (문서 시작 쪽만)
OCR = {
    "p-0001": ["가상지방법원", "준비서면", "사건 가상 2099가합0001"],  # 주장서면 (규칙) 2쪽
    "p-0003": ["갑 제1호증", "가상 계약서 사본"],  # 증거서류 (규칙)
    "p-0004": ["갑제2호증", "가상 영수증"],  # 증거서류 (규칙, 띄어쓰기 없음) 2쪽
    "p-0006": ["위임장", "가상 대리인"],  # 첨부서류 (규칙, 목록 없는 종류)
    "p-0007": ["가상 사진 설명"],  # 규칙 없음 → LLM 값 증거서류 (확신도 0.5 → 검토 표시)
    "p-0008": ["답변서", "을 제1호증 첨부"],  # 두 종류 규칙이 맞음, LLM 값 없음 → 스키마 첫 종류(주장서면) 확신도 0.5
    "p-0009": ["을 제2호증", "가상 확인서"],  # 증거서류 (규칙)
    "p-0010": ["가상 메모"],  # 아무것도 없음 → 빈 종류 (검토 표시 + 기계 검수 필수 칸)
}
PAGES = [f"p-{i:04d}" for i in range(1, 11)]
CONF = {"pages": PAGES, "starts": sorted(OCR), "ocr": OCR, "kind_llm": {"p-0007": "증거서류"}}
IDX = {p: i for i, p in enumerate(sorted(OCR))}  # 문서 순번 (doc_id = 시작 쪽)
REASON = "원본 반환 요청 (가상)"
STEPS = [
    {"doc": IDX["p-0010"], "fields": {"doc_kind": "첨부서류"}},  # 1) 미분류 건을 사람이 확정
    {"doc": IDX["p-0009"], "fields": {"list_order": "1"}},  # 2) 증거목록 순서 변경: 을 제2호증을 맨 앞으로
    {"doc": IDX["p-0004"], "fields": {"exception_reason": REASON}},  # 3) 갑 제2호증 제외 (예외 사유)
    {"doc": IDX["p-0001"], "fields": {"page_count": "3"}},  # 4) 면수를 실제보다 많게 → 대조 불일치
    {"doc": IDX["p-0009"], "fields": {"list_order": "앞"}},  # 5) 순서 칸에 정수가 아닌 값 → 기계 검수, 쪽 순서로
]


def _schema_dir(tmp):
    d = tmp / "schemas"
    d.mkdir()
    shutil.copy(ROOT / "app" / "field_schemas" / "isad_g.yaml", d / "isad_g.yaml")
    shutil.copy(FIX / "schemas" / "court_kinds.yaml", d / "court_kinds.yaml")
    return d


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("court_kinds")
    d = _schema_dir(tmp)
    env = {k: v for k, v in os.environ.items() if k not in ("FIELD_SCHEMA", "EXPORT_TEMPLATE", "FLAG_CONFIG")}
    env.update(FIELD_SCHEMA=str(d / "court_kinds.yaml"), EXPORT_TEMPLATE=str(FIX / "export" / "court_kinds.yaml"),
               LLM_PROVIDER="openai", AUTH_MODES="local", PYTHONUTF8="1")
    (tmp / "work").mkdir()
    (tmp / "conf.json").write_text(json.dumps({**CONF, "steps": STEPS}, ensure_ascii=False), encoding="utf-8")
    out = tmp / "out.json"
    p = subprocess.run([sys.executable, "-I", str(Path(__file__).parent / "schema_app_probe.py"), str(tmp / "work"), str(out),
                        str(tmp / "conf.json")], env=env, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=300)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(out.read_text(encoding="utf-8"))


def _by_id(docs):
    return {d["doc_id"]: d for d in docs}


def _list(view, title):
    return next(x for x in view["lists"] if x["title"] == title)


def test_classify_rule_first_then_llm_with_confidence(run):
    """완료 조건 2: 건마다 종류 제안(규칙 먼저, 없으면 LLM)과 확신도. 낮은 확신도는 종류 칸 검토 표시"""
    docs = _by_id(run["docs"])
    kind = {k: d["info"]["kind"] for k, d in docs.items()}
    assert {k: (v["value"], v["source"], v["confidence"]) for k, v in kind.items()} == {
        "p-0001": ("주장서면", "rule", 1.0), "p-0003": ("증거서류", "rule", 1.0), "p-0004": ("증거서류", "rule", 1.0),
        "p-0006": ("첨부서류", "rule", 1.0), "p-0007": ("증거서류", "llm", 0.5), "p-0008": ("주장서면", "rule", 0.5),
        "p-0009": ("증거서류", "rule", 1.0), "p-0010": ("", "none", 0.0)}
    assert kind["p-0008"]["matched"] == ["주장서면", "증거서류"]
    # 제안이 종류 칸 값으로 들어간다 (사람 검토 전)
    flagged = _by_id(run["flagged"])
    assert {k: d["fields"]["doc_kind"] for k, d in flagged.items()}["p-0007"] == "증거서류"
    # 확신도 0.8 아래(0.5·0)만 '종류 확인'. 규칙 한 종류(1.0)는 표시 없음. 종류 칸은 LLM 확신도('LLM') 표시를 따로 받지 않는다
    low = {k for k, d in flagged.items() if kinds.FLAG in d["flags"].get("doc_kind", [])}
    assert low == {"p-0007", "p-0008", "p-0010"}
    assert all("LLM" not in d["flags"].get("doc_kind", []) for d in flagged.values())
    # 빈 종류는 기계 검수(필수 칸)로도 잡힌다, 종류 값은 OCR 근거 표시를 받지 않는다 (분류지 옮겨 적은 값이 아님)
    assert "기계 검수 · 문건 종류 · 필수 칸 빈칸" in flagged["p-0010"]["flags"]["doc_kind"]
    assert all("OCR 근거 없음" not in d["flags"].get("doc_kind", []) for d in flagged.values())
    # 검토 화면이 종류를 고를 수 있게 /schema가 종류 목록을 준다 (규칙 정규식은 싣지 않는다)
    sk = run["schema"]["kinds"]
    assert sk["field"] == "doc_kind" and [i["name"] for i in sk["items"]] == ["주장서면", "첨부서류", "증거서류"]
    assert sk["items"][2]["list"] == {"title": "증거목록", "columns": ["번호", "서증번호", "문건명", "제출일자", "면수"]}
    assert sk["items"][1]["list"] is None and "match" not in json.dumps(sk)
    assert (sk["order_field"], sk["exclude_field"], sk["pages_field"]) == ("list_order", "exception_reason", "page_count")


def test_lists_and_reconcile_before_edits(run):
    """완료 조건 3·4: 종류별 목록(쪽 순서, 번호 1부터)과 면수 대조 — 처음엔 철 장수와 맞다"""
    v = run["kinds"]
    assert run["kinds_status"] == 200 and v["stage"] == "done"
    ev = _list(v, "증거목록")
    assert [r["doc_id"] for r in ev["rows"]] == ["p-0003", "p-0004", "p-0007", "p-0009"]
    assert [r["no"] for r in ev["rows"]] == [1, 2, 3, 4] and ev["columns"][0] == "번호"
    assert [r["cells"][4] for r in ev["rows"]] == [1, 2, 1, 1]  # 면수 열
    assert [r["doc_id"] for r in _list(v, "서면목록")["rows"]] == ["p-0001", "p-0008"]
    assert [u["doc_id"] for u in v["unclassified"]] == ["p-0010"]
    r = v["reconcile"]
    assert r == {"volume_pages": 10, "listed_pages": 8, "excluded_pages": 0, "unlisted_pages": 1, "unclassified_pages": 1,
                 "total": 10, "diff": 0, "orphan_pages": 0, "bad_pages": [], "match": True}
    ec = run["export_check"]
    assert ec["kind_pages"] == 0 and ec["rule"] == 1  # 빈 종류 1건 (필수 칸)


def test_confirm_reorder_exclude_and_mismatch(run):
    """사람 확정 → 순서 변경 → 제외(사유) → 면수 바꿈(불일치 표시) → 순서 칸 형식 위반"""
    s1, s2, s3, s4, s5 = run["steps"]
    assert all(s["status"] == 200 for s in run["steps"])
    # 1) 미분류 건 확정: 기계 검수(필수) 표시가 풀리고 미분류가 비고, 목록 없는 종류 면수로 간다
    assert s1["kinds"]["unclassified"] == []
    assert s1["kinds"]["reconcile"]["unlisted_pages"] == 2 and s1["export_check"]["rule"] == 0
    i10 = IDX["p-0010"]
    assert not any(x.startswith("기계 검수") for x in s1["flags"][i10].get("doc_kind", []))
    # 2) 순서 칸 1 → 을 제2호증이 맨 앞, 번호 다시 1부터
    ev = _list(s2["kinds"], "증거목록")["rows"]
    assert [r["doc_id"] for r in ev] == ["p-0009", "p-0003", "p-0004", "p-0007"] and ev[0]["order"] == 1
    assert [r["no"] for r in ev] == [1, 2, 3, 4]
    # 3) 예외 사유를 적은 건은 목록에서 빠지고 제외 목록에 사유와 함께. 장수 대조는 그대로 맞다 (제외 면수로 셈)
    k3 = s3["kinds"]
    assert [r["doc_id"] for r in _list(k3, "증거목록")["rows"]] == ["p-0009", "p-0003", "p-0007"]
    assert k3["excluded"] == [{"kind": "증거서류", "doc_id": "p-0004", "first_page": "p-0004", "pages": 2, "reason": REASON}]
    assert k3["reconcile"]["excluded_pages"] == 2 and k3["reconcile"]["match"]
    # 4) 면수 칸을 실제보다 크게 → 합계 11 ≠ 철 장수 10 → 불일치, 출력 전 검증 kind_pages
    r4 = s4["kinds"]["reconcile"]
    assert (r4["total"], r4["volume_pages"], r4["diff"], r4["match"]) == (11, 10, 1, False)
    assert s4["export_check"]["kind_pages"] == 1
    p = next(x for x in s4["export_check"]["problems"] if x["kind"] == "kind_pages")
    assert (p["total"], p["pages"], p["doc_id"]) == (11, 10, None)
    # 5) 순서 칸에 정수가 아닌 값: 기계 검수 표시, 목록은 쪽 순서 순위로
    i9 = IDX["p-0009"]
    assert "기계 검수 · 목록 순서 · 형식(정규식) 불일치" in s5["flags"][i9]["list_order"]
    assert [r["doc_id"] for r in _list(s5["kinds"], "증거목록")["rows"]] == ["p-0003", "p-0007", "p-0009"]


def test_kinds_xlsx(run):
    """종류별 목록 엑셀: 목록마다 시트 + 제외 목록 + 면수 대조 (마지막 단계 뒤 상태)"""
    assert run["kinds_xlsx_status"] == 200
    x = run["kinds_xlsx"]
    assert list(x) == ["서면목록", "증거목록", "제외 목록", "면수 대조"]
    assert x["증거목록"][0] == ["번호", "서증번호", "문건명", "제출일자", "면수"]
    assert [row[0] for row in x["증거목록"][1:]] == [1, 2, 3]
    assert x["서면목록"][1][3] == 3  # 사람이 바꾼 면수
    assert x["제외 목록"][1] == ["1234567-1999-0001", "증거서류", "p-0004", "p-0004", 2, REASON]
    assert x["면수 대조"][1] == ["1234567-1999-0001", 10, 7, 2, 2, 0, 11, 1, "불일치"]


# ---------- 단위 시험 (앱 없이) ----------

def _raw():
    return yaml.safe_load((FIX / "schemas" / "court_kinds.yaml").read_text(encoding="utf-8"))


def _base():
    return fields.parse(yaml.safe_load((ROOT / "app" / "field_schemas" / "isad_g.yaml").read_text(encoding="utf-8")))


def _parse(raw):
    return fields.parse(raw, _base())


@pytest.fixture(scope="module")
def schema():
    return _parse(_raw())


def test_schema_kinds_parsed_and_idempotent(schema):
    by = fields.by_name(schema)
    assert by["doc_kind"]["validate"].required and by["doc_kind"]["validate"].codes == {"주장서면", "첨부서류", "증거서류"}
    assert by["list_order"]["validate"].pattern.pattern == fields.ORDER_PATTERN
    again = _parse(copy.deepcopy(schema))  # 다시 읽어도 같은 규칙
    assert fields.by_name(again)["doc_kind"]["validate"] == by["doc_kind"]["validate"]
    # 지시문: 종류 칸 줄에 종류 이름·설명
    p = fields.extract_prompt(schema)
    assert "- doc_kind: 이 문건의 종류 (다음 중 하나, 이름만 적는다: 주장서면 = " in p and "증거서류 = 갑 제1호증처럼" in p


def test_schemas_without_kinds_unchanged():
    """완료 조건 1: kinds 없는 스키마는 지금과 같다 — 규칙 칸·지시문·목록 없음"""
    for name in ("gimhae.yaml", "isad_g.yaml"):
        s = fields.load(ROOT / "app" / "field_schemas" / name)
        assert "kinds" not in s and kinds.load_lists(s) == {} and not kinds.enabled(s)
        assert kinds.classify(s, ["갑 제1호증"], {}) is None and kinds.review_flags({"info": {}}, s) == {}
        assert kinds.problems(s, {}, [("v", ["p1"], [])]) == []
    assert export.summary([]) == {"required_blank": 0, "format": 0, "not_reviewed": 0, "problems": [], "problems_total": 0}


@pytest.mark.parametrize("change, msg", [
    (lambda r: r.pop("kinds"), "kinds 없음"),
    (lambda r: r["fields"].__setitem__(3, {**r["fields"][3], "rule": "pages"}), "rule: kind인"),
    (lambda r: r["kinds"]["items"].append({"name": "증거서류", "description": "중복"}), "종류 이름 중복"),
    (lambda r: r["kinds"]["items"][0].__setitem__("match", ["(a+)+"]), "match"),
    (lambda r: r["kinds"]["items"][0].__setitem__("color", "red"), "모르는 키"),
    (lambda r: r["kinds"].__setitem__("order_field", "case_no"), "kinds.order_field"),
    (lambda r: r["kinds"].__setitem__("pages_field", "doc_kind"), "kinds.pages_field"),
    (lambda r: r["kinds"].__setitem__("confidence_min", 2), "confidence_min"),
    (lambda r: r["kinds"].__setitem__("items", []), "kinds.items"),
    (lambda r: r["kinds"]["items"][0].__setitem__("description", ""), "description"),
])
def test_schema_kinds_rejects(change, msg):
    raw = _raw()
    change(raw)
    with pytest.raises(fields.SchemaError, match=msg):
        _parse(raw)


@pytest.mark.parametrize("change, msg", [
    (lambda r: r["kinds"]["items"][0]["list"]["columns"].append({"name": "x", "source": "field.nope"}), "모르는 source"),
    (lambda r: r["kinds"]["items"][2]["list"].__setitem__("title", "서면목록"), "겹침"),
    (lambda r: r["kinds"]["items"][2]["list"].__setitem__("title", "면수 대조"), "겹침"),
])
def test_kind_lists_rejected(change, msg):
    raw = _raw()
    change(raw)
    with pytest.raises(export.TemplateError, match=msg):
        kinds.load_lists(_parse(raw))


def _doc(doc_id, pages, **f):
    return {"doc_id": doc_id, "pages": pages, "fields": {"page_count": str(len(pages)), **f}}


def test_order_ties_and_orphans(schema):
    """순서 칸: 적은 건이 그 자리로 (같은 수면 적은 건이 먼저). 어느 건에도 안 붙은 쪽이 있으면 대조 불일치"""
    lists = kinds.load_lists(schema)
    docs = [_doc("a", ["a"], doc_kind="증거서류"), _doc("b", ["b"], doc_kind="증거서류"),
            _doc("c", ["c"], doc_kind="증거서류", list_order="1"), _doc("d", ["d"], doc_kind="증거서류", list_order="0002")]
    v = kinds.volume_view(schema, lists, "v", ["x", "a", "b", "c", "d"], docs)
    assert [r["doc_id"] for r in _list(v, "증거목록")["rows"]] == ["c", "a", "d", "b"]
    r = v["reconcile"]
    assert (r["orphan_pages"], r["total"], r["volume_pages"], r["match"]) == (1, 4, 5, False)
    # 면수 칸이 정수가 아니면 불일치 + 어느 건인지
    docs[0]["fields"]["page_count"] = "한 장"
    r = kinds.volume_view(schema, lists, "v", ["a", "b", "c", "d"], docs)["reconcile"]
    assert r["bad_pages"] == ["a"] and not r["match"]


def test_classify_edge_cases(schema):
    c = kinds.classify
    assert c(schema, ["을제12호증"], {})["value"] == "증거서류"
    # 규칙 정규식은 줄마다 앞 LINE_MAX자만, 앞 LINES줄만 본다
    assert c(schema, ["x"] * kinds.LINES + ["준비서면"], {})["source"] == "none"
    assert c(schema, ["가" * kinds.LINE_MAX + "준비서면"], {})["source"] == "none"
    # LLM 확신도가 이상한 값이어도 0~1로
    assert c(schema, [], {"doc_kind": {"value": "첨부서류", "confidence": 7}})["confidence"] == 1.0
    assert c(schema, [], {"doc_kind": {"value": "첨부서류", "confidence": "x"}})["confidence"] == 0.0
    # 종류 목록 밖 LLM 값은 버린다 (확신도가 높아도)
    assert c(schema, [], {"doc_kind": {"value": "없는종류", "confidence": 1.0}}) == {
        "value": "", "confidence": 0.0, "source": "none", "matched": []}


def test_llm_only_kind_always_flagged(schema):
    """규칙 근거 없이 LLM이 고른 종류는 확신도가 높아도 '종류 확인' — 문서에 심은 글로 확신도를 올려 표시 없이 다른 목록으로
    옮기지 못하게 (보안 리뷰 LLM01). 규칙 한 종류(1.0)는 표시 없음"""
    llm = kinds.classify(schema, ["가상 메모"], {"doc_kind": {"value": "증거서류", "confidence": 1.0}})
    assert llm["source"] == "llm" and kinds.review_flags({"info": {"kind": llm}}, schema) == {"doc_kind": [kinds.FLAG]}
    rule = kinds.classify(schema, ["갑 제1호증"], {})
    assert kinds.review_flags({"info": {"kind": rule}}, schema) == {}


def test_kind_description_length_capped():
    raw = _raw()
    raw["kinds"]["items"][0]["description"] = "가" * (fields.KIND_DESC_MAX + 1)
    with pytest.raises(fields.SchemaError, match="description은"):
        _parse(raw)


def test_xlsx_sheet_values_are_strings(schema):
    """사람이 적은 예외 사유가 '='로 시작해도 엑셀 수식이 아니다 (export.to_xlsx와 같은 처리)"""
    lists = kinds.load_lists(schema)
    docs = [_doc("a", ["a"], doc_kind="증거서류", exception_reason="=1+1", doc_name="=HYPERLINK(\"x\")")]
    body = export.to_xlsx(kinds.sheets(schema, lists, [("v", ["a"], docs)]))
    ws = load_workbook(io.BytesIO(body))["제외 목록"]
    assert ws["F2"].value == "=1+1" and ws["F2"].data_type == "s" and ws["F2"].quotePrefix
