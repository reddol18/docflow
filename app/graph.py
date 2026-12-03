"""문서 처리 흐름 (LangGraph). 철(스캔 묶음) 하나가 그래프 실행 한 번(thread_id = 철 id)이다.

철 그래프
  ocr → split ─(문서마다 Send)→ doc(하위 그래프) → validate ─(검토 필요 있음 + human)→ review(interrupt) → index
                                                              └(없음 또는 auto)──────────────────────→ index
문서 하위 그래프
  extract(GPT 텍스트) → locate(손글씨 칸 찾기) ─(못 찾음)→ widen(머리부 범위 넓힘) → locate …
                                              └(찾음 또는 더 못 넓힘)→ read(수신·제목 줄 잘라 두기 + GPT 비전) → merge

PoC에서 스크립트를 차례로 돌리던 단계(run_ocr → gt_draft → 추출 → recipient_fix → crop_fields → hw_read → hw_flags)를
노드로 옮겼다. OCR 결과는 쪽마다 파일로 남겨, 중간에 Pod가 죽어도 다시 돌리면 이미 읽은 쪽은 건너뛴다.

LLM_PROVIDER=off (app/llm.py)면 추출·판독·임베딩을 부르지 않고 건너뛴다: 추출 칸은 빈 값·확신도 0, 손글씨 칸은 못 읽음,
벡터는 넣지 않고 그 문서의 예전 벡터는 지운다. 건너뛴 단계는 문서 info.llm_skipped와
events(extract·read의 skipped, index의 embedded)로 드러난다. 건너뛴 문서는 스키마와 상관없이(app/flags.py 규칙과 별도로)
LLM이 채울 칸에 'LLM 꺼짐' 검토 표시가 붙고, review_mode가 auto여도 사람 검토(review)에서 멈춘다.

추출 응답은 칸마다 확인한다(app/fields.py validate_extract, https://github.com/reddol18/docflow/issues/27). 모양이 틀린 칸만
'추출 실패': 그 칸은 빈 값·확신도 0, 문서 info.llm_failed(칸 이름)와 events(extract의 failed: extract_invalid, failed_fields)에
드러나고 그 칸에 '추출 실패' 검토 표시가 붙는다. 맞는 칸은 값을 그대로 쓴다. 응답이 JSON 객체가 아니면 추출 칸 모두가 실패.
철 실행은 멈추지 않는다 — 표시가 있으니 human이면 사람 검토에서 멈추고, auto(평가용)면 실패 칸을 빈 값·표시로 둔 채 색인까지
간다(내보내기 전 검증 /export/check의 '검토 안 끝난 건'과 검토 목록이 잡는다).
추출 값이 OCR 텍스트(지시처럼 보이는 줄은 빼고)에 근거가 없으면 그 칸에 'OCR 근거 없음' 검토 표시 (값은 그대로, info.llm_ungrounded,
app/grounding.py) — 문서에 심은 지시로 넣은 값을 사람이 보게 한다 (레드팀 세트 E3).
"""
import json
import operator
import os
import re
import sys
import time
from typing import Annotated, TypedDict

import cv2
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send, interrupt

from app import cancel, errors, fields, flags, grounding, kinds, layout, line_crops, llm, ocr, store, tracing

# 검토 표시 규칙은 app/flags.py. 환경변수 FLAG_CONFIG(JSON)로 기준값·추가 규칙을 덮어쓸 수 있다.
# 예: FLAG_CONFIG='{"conf_date": 0.9, "rules": ["doc_head", "rec_part"]}'
# 예전 환경변수 CONF_SERIAL·CONF_DATE도 계속 받는다 (FLAG_CONFIG가 우선)
FLAG_CONFIG = {
    **flags.DEFAULT,
    **{k: float(os.environ[e]) for k, e in [("conf_serial", "CONF_SERIAL"), ("conf_date", "CONF_DATE")] if os.environ.get(e)},
    **json.loads(os.environ.get("FLAG_CONFIG") or "{}"),
}
HEAD_RATIOS = [0.40, 0.48, 0.56]  # 머리부가 쪽 위 몇 % 안에 있다고 볼지. PoC는 0.40 고정이라 창원 양식(41~43%)에서 놓쳤다

# 색인 칸은 스키마(app/fields.py, FIELD_SCHEMA)에서. 스키마의 rule 칸은 아래 규칙이 값을 만든다 (merge).
# docno·serial·date는 김해 양식의 손글씨 칸 판독 + LLM 값, recipient는 LLM 값을 배치로 고친 값, pages는 쪽수.
# 칸 이름이 아니라 rule 이름으로 판단한다 — 기관 매핑이 칸 이름을 바꿔도 손글씨 칸·검토 표시가 그대로 돈다
# (https://github.com/reddol18/docflow/issues/72). 검토 표시 규칙(app/flags.py)도 rule 이름으로 칸을 찾는다.
SCHEMA = fields.SCHEMA
# kind = 문건 종류 (app/kinds.py classify — https://github.com/reddol18/docflow/issues/90)
RULES = ("docno", "serial", "date", "recipient", "pages", "kind")  # 글자 그대로 (tests/test_synth_forms.py가 글자에서 읽는다)
if fields.KIND_RULE not in RULES:
    raise RuntimeError("graph.RULES에 fields.KIND_RULE이 없음")
# 손글씨 칸을 찾아 읽어야 하는 규칙 → 그 규칙이 쓰는 잘라낸 칸 (layout.value_box 종류 = 잘라낸 파일 {doc_id}_{칸}.png
# = 문서 hw 키). 일련번호는 문서번호 칸에서 나온다
HW_CELLS = {"docno": "docno", "serial": "docno", "date": "date"}
HW_RULES = flags.HW_RULES  # 검토 표시 규칙도 이 rule 칸은 LLM 확신도가 아니라 판독 확신도로 본다
if set(HW_CELLS) != HW_RULES:  # 두 목록이 어긋나면 시작할 때 멈춘다
    raise RuntimeError(f"HW_CELLS {sorted(HW_CELLS)} != flags.HW_RULES {sorted(HW_RULES)}")
CELLS = tuple(dict.fromkeys(HW_CELLS.values()))  # 잘라낸 칸 전부 (찾는 순서)
# 잘라 둘 인쇄 글자 줄 (스키마 crop: → 잘라낸 파일 {doc_id}_{종류}.png). 손글씨 칸과 달리 읽지 않고 보여 주기만 한다
LINE_CROPS = line_crops.kinds(SCHEMA)
if set(CELLS) & set(layout.LINE_KINDS):  # 잘라낸 파일 이름이 겹치면 안 된다
    raise RuntimeError(f"CELLS {CELLS}와 layout.LINE_KINDS {layout.LINE_KINDS}가 겹침")
# 사람이 원천 칸을 고치면 다시 계산하는 규칙 (스키마 derive_from)
DERIVE = {"serial": layout.serial_of}  # 원천 칸(derive_from) 값 → 이 칸 값
fields.check_rules(SCHEMA, RULES)


def check_derive(schema):
    bad = sorted({f["rule"] for f in schema["fields"] if "derive_from" in f} - set(DERIVE))
    if bad:
        raise fields.SchemaError(f"다시 계산할 수 없는 rule {bad} (가능: {sorted(DERIVE)})")


check_derive(SCHEMA)


def rederive(values, changed, schema=None):
    """사람이 고친 칸(changed)에서 나오는 칸을 다시 계산한다 (김해: 문서번호 → 일련번호). values를 바꿔서 돌려준다"""
    for f in (schema or SCHEMA)["fields"]:
        if f.get("derive_from") in changed:
            values[f["name"]] = fields.normalize(f, DERIVE[f["rule"]](values.get(f["derive_from"]) or ""))
    return values


def hw_cell(field):
    """칸이 보여 줄 잘라낸 손글씨 칸 (없으면 None) — 화면(/schema hw)·검토 화면·잘라낸 칸 경로가 이것으로 판단"""
    return HW_CELLS.get(field.get("rule"))


def hw_cells(schema):
    """이 스키마로 찾아 읽을 잘라낸 칸 (CELLS 순서)"""
    need = {hw_cell(f) for f in schema["fields"]}
    return [c for c in CELLS if c in need]


def uses_hw(schema):
    return bool(hw_cells(schema))


def llm_kinds(schema):
    """이 스키마로 흐름·검색이 쓰는 LLM 기능 (local 제공자의 모델 이름 확인용)"""
    return ({"embed", "chat"} | ({"extract"} if fields.extract_prompt(schema) else set())
            | ({"cell"} if uses_hw(schema) else set()))


llm.require_models(llm_kinds(SCHEMA))  # local인데 쓰는 기능의 모델 이름이 없으면 시작할 때 멈춘다
OFF_FLAG = "LLM 꺼짐"
FAIL_FLAG = "추출 실패"  # 추출 응답 모양이 틀림 (https://github.com/reddol18/docflow/issues/27)


def off_flags(d, schema=None):
    """LLM을 건너뛰었거나 추출 응답이 틀린 문서의 검토 표시 {flag_key: [사유]}.
    건너뜀(info.llm_skipped): 추출 칸(스키마 prompt 칸)·손글씨 규칙 칸(판독)마다 'LLM 꺼짐'.
    추출 실패(info.llm_failed = 응답 모양이 틀린 추출 칸 이름, fields.validate_extract): 그 칸에만 '추출 실패'"""
    schema = schema or SCHEMA
    info = d.get("info") or {}
    skipped = set(info.get("llm_skipped") or ())
    prompt_names = {f["name"] for f in fields.prompt_fields(schema)}
    names = set(prompt_names) if "extract" in skipped else set()
    if "read" in skipped:
        names |= {f["name"] for f in schema["fields"] if f.get("rule") in HW_RULES}
    failed = prompt_names & set(info.get("llm_failed") or ())
    out = {}
    for why, ns in ((OFF_FLAG, names), (FAIL_FLAG, failed)):
        for k in sorted({fields.flag_key(f) for f in schema["fields"] if f["name"] in ns}):
            out.setdefault(k, []).append(why)
    return dict(sorted(out.items()))


GROUND_FLAG = "OCR 근거 없음"  # 추출 값이 OCR(지시 꼴 줄 빼고)에 없음 — app/grounding.py (https://github.com/reddol18/docflow/issues/27)


def ground_flags(d, schema=None):
    """추출 값이 OCR 텍스트에 근거가 없는 칸(info.llm_ungrounded)의 검토 표시 {flag_key: ['OCR 근거 없음']}. 값은 그대로 둔다"""
    schema = schema or SCHEMA
    names = {f["name"] for f in fields.prompt_fields(schema)} & set((d.get("info") or {}).get("llm_ungrounded") or ())
    return {k: [GROUND_FLAG] for k in sorted({fields.flag_key(f) for f in schema["fields"] if f["name"] in names})}


def _llm_of(b, rule, schema=None):
    """규칙이 재료로 쓰는 LLM 추출값: 그 rule을 가진 칸의 이름으로 찾는다 (매핑에서 칸 이름을 바꿔도 되게). 그런 칸이 없으면 빈 값"""
    f = fields.by_rule(schema or SCHEMA, rule)
    return ((b.get(f["name"]) or {}).get("value") or "") if f else ""


def traced(name, fn):
    """노드 시작·끝·오류를 events 표에 남긴다 (대시보드 진행 화면용).
    추적이 켜져 있으면(app/tracing.py) 노드마다 span 하나 — 이름·철·문서 id·지연·오류 종류만 (상태·입출력 값 없음)"""
    def run(s):
        vol, doc = s.get("vol"), s.get("doc_id")
        cancel.check(vol)  # 워커가 그래프 임대를 잃었으면 노드 경계에서 끊는다 (app/cancel.py)
        store.event(vol, name, "start", doc)
        t0 = time.time()
        try:
            with tracing.span(name, vol, doc):
                out = fn(s)
        except Exception as e:
            # 비용 한도는 오류가 아니라 멈춤 (https://github.com/reddol18/docflow/issues/7) — 진행 화면이 따로 그린다
            phase = "budget" if isinstance(e, llm.BudgetExceeded) else "error"
            store.event(vol, name, phase, doc, **errors.public(e))  # 화면엔 분류 코드만, 상세는 main.submit이 서버 로그로
            raise
        store.event(vol, name, "end", doc, seconds=round(time.time() - t0, 2), **_brief(name, out))
        return out
    run.__name__ = name
    return run


def _brief(name, out):
    """이벤트에 붙일 짧은 요약."""
    if not isinstance(out, dict):
        return {}
    if name == "split":
        return {"documents": len(out["segments"]), "orphans": len(out["orphans"])}
    if name == "validate":
        return {"flagged": sum(bool(d["flags"]) for d in out["docs"])}
    if name == "locate":
        return {"missing": [k for k, b in out["boxes"].items() if b is None]}
    if name in ("extract", "read") and out.get("skipped"):
        return {"skipped": "llm_off"}
    if name == "extract" and out.get("failed"):  # 진행 화면에 분류 코드·칸 이름만 (응답 값 없이)
        return {"failed": "extract_invalid", "failed_fields": list(out["failed"])}
    if name == "read":
        return {k: v["text"] for k, v in out["hw"].items()}
    if name == "index":
        return {"indexed": out["indexed"], "embedded": out.get("embedded", out["indexed"])}
    return {}


def merge_docs(a, b):
    """문서 목록 합치기: 같은 doc_id는 새 값으로 바꾸고 쪽 순서로 정렬한다."""
    m = {d["doc_id"]: d for d in (a or [])}
    for d in b or []:
        m[d["doc_id"]] = d
    return [m[k] for k in sorted(m)]


class VolState(TypedDict, total=False):
    vol: str
    review_mode: str  # human = 검토 필요 문서가 있으면 사람 검토에서 멈춤, auto = 멈추지 않음(평가용)
    pages: list[str]
    segments: list[dict]
    orphans: list[str]  # 첫 시작 쪽 앞에 있어 어느 문서에도 못 붙인 쪽
    docs: Annotated[list[dict], merge_docs]
    indexed: int
    embedded: int  # 벡터를 넣은 문서 수 (LLM_PROVIDER=off면 0)


class DocState(TypedDict, total=False):
    vol: str
    doc_id: str
    pages: list[str]
    skipped: Annotated[list[str], operator.add]  # LLM_PROVIDER=off로 건너뛴 단계 (extract·read)
    # 응답 모양이 틀려 빈 값으로 둔 추출 칸 이름 (https://github.com/reddol18/docflow/issues/27)
    failed: Annotated[list[str], operator.add]
    ungrounded: Annotated[list[str], operator.add]  # 값이 OCR에 근거가 없는 추출 칸 이름 (app/grounding.py)
    b: dict  # GPT 텍스트 추출 (PoC의 B 갈래)
    recipient: str
    recipient_fix: str
    ratio_i: int
    boxes: dict
    box_fail: dict
    hw: dict  # 손글씨 칸 판독 {field: {text, conf}}
    docs: Annotated[list[dict], merge_docs]


class DocOut(TypedDict):
    docs: Annotated[list[dict], merge_docs]


# ---------- 철 단위 노드 ----------

def vol_pages(vol):
    return sorted(p.stem for p in store.pages_dir(vol).glob("*.jpg"))


def ocr_one(vol, p):
    """쪽 하나 OCR → 결과 파일. 이미 있으면 건너뛴다 (False). 대기열 워커의 쪽 작업(app/worker.py)과 아래 ocr 노드가 같이 쓴다.
    결과는 임시 파일에 다 쓴 뒤 바꿔 넣는다 — 두 워커가 같은 쪽을 읽어도(되찾기) 반쯤 쓴 결과 파일이 보이지 않는다"""
    out = store.ocr_path(vol, p)
    if out.exists():
        return False
    t0 = time.time()
    d = ocr.ocr_page(store.page_path(vol, p))
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f".{out.name}.{os.getpid()}.{time.monotonic_ns()}.tmp")
    tmp.write_text(json.dumps({"page": p, "seconds": round(time.time() - t0, 2), **d}, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, out)
    print(f"ocr {p} {time.time() - t0:.1f}s boxes={len(d['items'])}", flush=True)
    store.event(vol, "ocr_page", "end", None, page=p, seconds=round(time.time() - t0, 2), boxes=len(d["items"]))
    return True


def ocr_pages(s: VolState):
    """대기열을 쓰면 쪽 OCR은 워커의 쪽 작업이 먼저 끝내 두므로 여기서는 건너뛰기만 한다 (남은 쪽이 있으면 읽는다)"""
    vol = s["vol"]
    pages = vol_pages(vol)
    for p in pages:
        ocr_one(vol, p)
    return {"pages": pages}


def split(s: VolState):
    segs, orphans = [], []
    for p in s["pages"]:
        start, sig = layout.is_start(store.load_ocr(s["vol"], p))
        if start:
            segs.append({"doc_id": p, "pages": [p], "signals": sig})
        elif segs:
            segs[-1]["pages"].append(p)
        else:
            orphans.append(p)
    return {"segments": segs, "orphans": orphans}


def fan_out(s: VolState):
    if not s["segments"]:
        return "validate"
    return [Send("doc", {"vol": s["vol"], "doc_id": g["doc_id"], "pages": g["pages"], "ratio_i": 0})
            for g in s["segments"]]


def validate(s: VolState):
    """검토 필요 표시. 앞뒤 문서·같은 분류번호 문서와 비교하는 규칙이 있어 철 단위로 한다 (규칙은 app/flags.py)."""
    docs = [dict(d) for d in s.get("docs", [])]
    # 표시 규칙은 칸을 rule 이름으로 찾는다 — 스키마에 없는 rule의 규칙만 건너뛰고, LLM 추출 칸은 확신도로 본다.
    # 표시 원천을 더할 때는 여기서 같은 {표시 키: [사유]}로 합친다 — 칸 검증 규칙 위반(기계 검수, 스키마 validate)도
    machine = flags.machine(docs, SCHEMA)
    for d, fl, mf in zip(docs, flags.for_schema(docs, SCHEMA, FLAG_CONFIG), machine):
        # LLM을 건너뛴 문서는 스키마와 상관없이 표시. 그 칸의 'LLM'(낮은 확신도) 사유는 뺀다 — 건너뛴 추출의 확신도 0은
        # LLM이 낮게 본 값이 아니라 부르지 않은 것이라, 'LLM 꺼짐' 하나가 사람에게 맞는 이유다 (손글씨 판독 확신도 0이
        # 확신도 표시를 내지 않는 것과 같게). 다른 사유(일자 형식 등 — 빈 값이라 실제로 틀림)는 그대로 둔다.
        # 추출 실패 칸(응답 모양이 틀림, https://github.com/reddol18/docflow/issues/27)도 같다 — 빈 값·확신도 0은 LLM이 낮게 본
        # 값이 아니라 쓸 수 없던 응답이다
        for k, v in off_flags(d).items():
            rest = [x for x in fl.get(k, []) if x != "LLM"]
            fl[k] = [*rest, *v]
        for k, v in mf.items():
            fl.setdefault(k, []).extend(v)
        for k, v in ground_flags(d).items():  # 근거 없는 추출 값 — 확신도 사유('LLM')와 따로 붙인다
            fl.setdefault(k, []).extend(v)
        for k, v in kinds.review_flags(d, SCHEMA).items():  # 확신도 낮은 종류 제안 (kinds 없는 스키마는 없음)
            fl.setdefault(k, []).extend(v)
        d["flags"] = fl
    return {"docs": docs}


def skipped_llm(d):
    return bool((d.get("info") or {}).get("llm_skipped"))


def route_review(s: VolState):
    docs = s.get("docs", [])
    if any(skipped_llm(d) for d in docs):  # LLM을 건너뛴 문서는 auto여도 사람이 본다
        return "review"
    if s.get("review_mode", "human") == "human" and any(d["flags"] for d in docs):
        return "review"
    return "index"


def review(s: VolState):
    """사람 검토. interrupt()에서 멈추고 상태가 체크포인트(Postgres)에 남는다.
    검토 화면에서 고친 값이 Command(resume={<interrupt id>: {doc_id: {칸: 값}}})로 들어오면 여기서부터 이어 간다
    (id로 집어 넘기므로 고친 칸이 없는 {}도 버려지지 않는다 — https://github.com/reddol18/docflow/issues/120).
    (이어 갈 때 이 노드는 처음부터 다시 실행되므로 interrupt 앞에는 부수효과를 두지 않는다.)"""
    flagged = [{"doc_id": d["doc_id"], "pages": d["pages"], "fields": d["fields"], "flags": d["flags"], "hw": d["hw"]}
               for d in s["docs"] if d["flags"]]
    fixes = interrupt({"vol": s["vol"], "flagged": flagged})
    if not isinstance(fixes, dict):  # None·문자열·목록 등 — 고친 값 없음으로 본다
        fixes = {}
    docs = []
    for d in s["docs"]:
        if d["flags"]:
            fix = fixes.get(d["doc_id"], {})
            if not isinstance(fix, dict):  # 문서별 값도 dict가 아니면 고친 값 없음
                fix = {}
            d = dict(d, fields=rederive({**d["fields"], **fix}, fix), reviewed=True)
        docs.append(d)
    # 고친 값으로 기계 검수(칸 검증 규칙)를 다시 본다 — 철 안 중복은 다른 문서에도 걸리므로 철 전체. 규칙 없는 스키마는 그대로
    return {"docs": flags.refresh(docs, SCHEMA)}


def doc_text(vol, d):
    """임베딩할 글: 스키마 search.embed 칸('표시명: 값' 줄) + 첫 쪽 본문"""
    body = " ".join(store.load_ocr(vol, d["pages"][0])["lines"][:60])
    return f"{fields.embed_text(SCHEMA, d['fields'])}\n본문: {body}"


def index(s: VolState):
    docs = s.get("docs", [])
    store.save_documents(docs)
    if not llm.enabled():  # LLM_PROVIDER=off: 문서는 저장하고 벡터는 넣지 않는다. 다시 돌린 철의 예전 벡터도 지운다
        store.delete_doc_vectors(s["vol"], [d["doc_id"] for d in docs])
        return {"indexed": len(docs), "embedded": 0}
    for i in range(0, len(docs), 64):
        chunk = docs[i:i + 64]
        with tracing.docs([d["doc_id"] for d in chunk]):  # 추적: 이 임베딩 호출의 입력 문서 id
            vecs = llm.embed(s["vol"], [doc_text(s["vol"], d) for d in chunk])
        store.upsert_vectors(chunk, vecs)
    return {"indexed": len(docs), "embedded": len(docs)}


# ---------- 문서 하위 그래프 ----------

def extract(s: DocState):
    d = store.load_ocr(s["vol"], s["doc_id"])
    skipped, failed = [], []
    try:
        b = llm.extract(s["vol"], d["lines"], SCHEMA)
        # 칸마다 확인한 결과: 모양이 틀린 칸(칸 없음·null·문자열·confidence가 문자열 등)만 빈 값, 그 칸 이름
        failed, why = list(getattr(b, "failed", ())), "; ".join(getattr(b, "problems", ()))
        b = dict(b)  # 상태(체크포인트)에는 보통 dict로
    except llm.LLMOff:  # 추출 칸은 빈 값·확신도 0 (가짜 값 없음) → 검토 표시로 사람에게
        b, skipped = fields.parse_extract(SCHEMA, "{}"), ["extract"]  # LLMOff는 prompt 칸이 있을 때만 난다
    except llm.ExtractInvalid as e:  # 응답이 JSON 객체가 아님 → 추출 칸 모두 실패
        b = fields.parse_extract(SCHEMA, "{}")
        failed, why = list(b), str(e)
    if failed:
        # 그 칸만 '추출 실패'(빈 값, 검토 표시), 철 실행은 이어 간다 (https://github.com/reddol18/docflow/issues/27).
        # 서버 로그에는 칸 이름·오류 종류만 (응답 값·원문 없음)
        print(f"[graph] extract 응답 형식 오류 {s['vol']}/{s['doc_id']}: {why}", file=sys.stderr, flush=True)
    # 근거 확인: 값이 OCR(지시 꼴 줄은 빼고)에 없으면 그 칸만 검토 표시 (값은 그대로). 칸 이름만 남긴다 (app/grounding.py)
    ungrounded = [] if skipped else grounding.check_extract(fields.prompt_fields(SCHEMA), b, d["lines"], failed)
    rec, why = layout.fix_recipient(d, _llm_of(b, "recipient"))
    return {"b": b, "recipient": rec, "recipient_fix": why, "skipped": skipped, "failed": failed,
            "ungrounded": ungrounded}


def locate(s: DocState):
    """손글씨 칸 찾기 — 스키마의 손글씨 규칙 칸(docno·serial·date rule)이 쓰는 칸만. 없으면 찾지 않는다 (비전 호출도 없음)"""
    cells = hw_cells(SCHEMA)
    if not cells:
        return {"boxes": {}, "box_fail": {}}
    items = store.load_ocr(s["vol"], s["doc_id"])["items"]
    ratio = HEAD_RATIOS[s["ratio_i"]]
    boxes, fail = {}, {}
    for k in cells:
        boxes[k], fail[k] = layout.value_box(items, k, ratio)
    return {"boxes": boxes, "box_fail": fail}


def route_locate(s: DocState):
    missing = [k for k, b in s["boxes"].items() if b is None]
    return "widen" if missing and s["ratio_i"] + 1 < len(HEAD_RATIOS) else "read"


def widen(s: DocState):
    return {"ratio_i": s["ratio_i"] + 1}


def crop_lines(s: DocState, img=None):
    """수신·제목 등 인쇄 글자 줄을 잘라 둔다 (스키마 crop:, https://github.com/reddol18/docflow/issues/35).
    OCR 상자만 쓰고 LLM은 부르지 않는다. 수신은 보정 규칙·값(extract의 recipient_fix·recipient)과 같은 줄을 자른다.
    실패해도 문서 처리는 이어 간다 — 화면은 이미지 자리를 숨길 뿐. 실패는 events에 분류 코드로만 남긴다 (값·이미지 없이)"""
    if not LINE_CROPS:
        return
    try:
        line_crops.save(s["vol"], s["doc_id"], LINE_CROPS, img=img, fix=s.get("recipient_fix"), value=s.get("recipient"))
    except Exception as e:  # noqa: BLE001 — 보여 주기용 이미지라 처리를 멈추지 않는다
        print(f"crop_lines {s['vol']}/{s['doc_id']} 실패: {type(e).__name__}", flush=True)
        try:
            store.event(s["vol"], "crop_lines", "error", s["doc_id"], **errors.public(e))
        except Exception:  # noqa: BLE001, S110 — 기록 실패도 처리를 멈추지 않는다 (위 print가 남음)
            pass


def read(s: DocState):
    # 쪽 이미지는 한 번만 읽어 손글씨 칸과 줄 자르기가 같이 쓴다
    img = ocr.read_image(store.pages_dir(s["vol"]) / f"{s['doc_id']}.jpg") if s["boxes"] else None
    crop_lines(s, img)
    if not s["boxes"]:  # 손글씨 칸을 찾지 않는 스키마 — 줄 자르기만 (필요하면 거기서 읽는다)
        return {"hw": {}}
    H, W = img.shape[:2]
    hw, skipped = {}, []
    for k, b in s["boxes"].items():
        if not b:
            hw[k] = {"text": "", "conf": 0.0}
            continue
        x0, y0, x1, y1 = max(b[0], 0), max(b[1], 0), min(b[2], W), min(b[3], H)
        ok, buf = cv2.imencode(".png", img[y0:y1, x0:x1])
        p = store.crop_path(s["vol"], s["doc_id"], k)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(buf.tobytes())  # 잘라낸 칸은 남긴다 — 검토 화면에서 사람이 읽는다
        try:
            text, conf = llm.read_cell(s["vol"], k, buf.tobytes())
        except llm.LLMOff:  # 못 읽은 칸과 같게 (빈 글자·확신도 0)
            text, conf, skipped = "", 0.0, ["read"]
        hw[k] = {"text": text, "conf": conf}
    return {"hw": hw, "skipped": skipped}


def rule_values_of(b, hw, recipient, n_pages):
    """규칙 칸 값 (merge와 레드팀 하네스가 같이 씀) → (rule_values, 덧붙일 info). hw = {칸: {text, conf}} (없으면 못 읽은 칸)"""
    hw = {k: (hw or {}).get(k) or {"text": "", "conf": 0.0} for k in CELLS}
    b_doc = _llm_of(b, "docno")
    b_date = _llm_of(b, "date") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", _llm_of(b, "date")) else ""
    doc_text_ = hw["docno"]["text"]
    s_doc = layout.serial_of(doc_text_) if re.search(r"[-~]", doc_text_) else ""
    # 문서번호 칸이 '-'로 끝나면 일련번호 빈칸 문서로 본다 (경찰서 통보 등)
    blank = bool(re.search(r"[-~―—][\s.]*$", doc_text_))
    serial = "" if blank else (s_doc or layout.serial_of(b_doc))
    date = layout.date_of(hw["date"]["text"]) or b_date
    # 문서번호 = 부서 약칭 + 5자리 분류번호 + 손글씨 일련번호.
    # 앞부분은 손글씨 칸 판독(칸만 잘라 읽어 우편번호 등이 안 섞임)을 먼저 쓰고, 없으면 B 값.
    # (처음엔 B 값을 먼저 썼다가 '우621-363'처럼 우편번호를 문서번호로 뽑은 B 값이 그대로 남았다)
    head, head_from_b = "", False
    for i, src in enumerate((doc_text_, b_doc)):
        m = re.search(r"([가-힣]{1,4})\s*(\d{5})", src or "")
        if m:
            head, head_from_b = f"{m.group(1)} {m.group(2)}", i == 1
            break
    docno = f"{head}-{serial}" if (head or serial) else ""
    rule_values = {"docno": docno, "serial": serial, "date": date, "recipient": recipient, "pages": str(n_pages)}
    info = {"prefix": layout.prefix_of(b_doc) or layout.prefix_of(doc_text_), "blank": blank,
            "conf_serial": hw["docno"]["conf"], "conf_date": hw["date"]["conf"],
            "b_serial": layout.serial_of(b_doc), "b_date": b_date}
    # 어느 부분이 LLM 값(b)에서 왔나 — 근거 없는 LLM 값의 표시를 그 값이 최종 칸에 들어간 칸에만 붙이려고 (from_b_flags)
    serial_from_b = bool(serial) and not s_doc
    from_b = {"head": head_from_b, "serial": serial_from_b, "date": bool(date) and not layout.date_of(hw["date"]["text"])}
    return rule_values, {**info, "from_b": from_b}


def from_b_flags(schema, b, final, cand, from_b, recipient_fix=""):
    """근거 없는 추출 칸(cand, grounding.check_extract) 중 그 LLM 값(일부라도)이 최종 칸 값에 들어간 칸. 규칙 칸은 rule_values_of가 센
    출처(from_b)로 — 문서번호는 부분별('칸:head' 부서·분류번호, '칸:serial' 일련번호): 근거 없는 부분이 b에서 와 최종 값에 들어갔으면.
    수신은 배치 규칙이 쪽 아래 목록으로 바꾼 때('목록')만 빼고 LLM 값이 그대로 있으면. 그 밖의 칸(llm_extract 등)은 LLM 값이 최종 값에
    들어 있으면 (grounding.reached)"""
    rules = {f["name"]: f.get("rule") for f in schema["fields"]}
    out = []
    for c in cand:
        n, _, part = c.partition(":")
        rule = rules.get(n)
        if n in out:
            continue
        if part:  # 문서번호 부분
            hit = from_b.get(part, False)
        elif rule == "docno":  # 예전 체크포인트의 부분 없는 'docno' — 앞부분·일련번호 중 하나라도 b에서 왔으면
            hit = from_b.get("head", False) or from_b.get("serial", False)
        elif rule == "date":
            hit = from_b.get("date", False)
        elif rule == "recipient":
            hit = recipient_fix != "목록" and grounding.reached((b.get(n) or {}).get("value"), final.get(n))
        else:
            hit = grounding.reached((b.get(n) or {}).get("value"), final.get(n))
        if hit:
            out.append(n)
    return out


def merge(s: DocState):
    """B 값에 손글씨 칸 판독을 끼워 넣어 규칙 값을 만들고(PoC hw_flags.build와 같은 규칙), 스키마대로 칸을 조립한다."""
    b = s["b"]
    rule_values, info = rule_values_of(b, s["hw"], s["recipient"], len(s["pages"]))
    from_b = info.pop("from_b")
    # 문건 종류 제안: 규칙(첫 쪽 OCR) 먼저, 그다음 추출 호출에 함께 받은 LLM 값 — 새 호출 없음 (kinds 없는 스키마는 None)
    kind = kinds.classify(SCHEMA, store.load_ocr(s["vol"], s["doc_id"])["lines"], b) if kinds.enabled(SCHEMA) else None
    if kind is not None:
        rule_values[fields.KIND_RULE] = kind["value"]
        info["kind"] = kind
    final = fields.assemble(SCHEMA, b, rule_values)
    # 근거 없는 추출 값 표시는 그 LLM 값(일부라도)이 최종 칸 값에 실제로 들어간 칸만 (손글씨 판독·배치 규칙이 만든 값이면 화면에 안 감)
    ungrounded = from_b_flags(SCHEMA, b, final, s.get("ungrounded") or (), from_b, s["recipient_fix"])
    return {"docs": [{
        "doc_id": s["doc_id"], "vol": s["vol"], "pages": s["pages"],
        "fields": final,
        "b": b, "hw": s["hw"],
        "info": {**info, "recipient_fix": s["recipient_fix"], "head_ratio": HEAD_RATIOS[s["ratio_i"]],
                 "box_fail": s["box_fail"], "llm_skipped": s.get("skipped") or [], "llm_failed": s.get("failed") or [],
                 "llm_ungrounded": ungrounded},
        "flags": {},
    }]}


def doc_graph():
    g = StateGraph(DocState, input_schema=DocState, output_schema=DocOut)
    for name, fn in [("extract", extract), ("locate", locate), ("widen", widen), ("read", read), ("merge", merge)]:
        g.add_node(name, traced(name, fn))
    g.add_edge(START, "extract")
    g.add_edge("extract", "locate")
    g.add_conditional_edges("locate", route_locate, ["widen", "read"])
    g.add_edge("widen", "locate")
    g.add_edge("read", "merge")
    g.add_edge("merge", END)
    return g.compile()


def build(checkpointer):
    g = StateGraph(VolState)
    g.add_node("ocr", traced("ocr", ocr_pages))
    g.add_node("split", traced("split", split))
    g.add_node("doc", doc_graph())
    g.add_node("validate", traced("validate", validate))
    g.add_node("review", review)  # interrupt가 예외로 멈추므로 감싸지 않고 main에서 기록한다
    g.add_node("index", traced("index", index))
    g.add_edge(START, "ocr")
    g.add_edge("ocr", "split")
    g.add_conditional_edges("split", fan_out, ["doc", "validate"])
    g.add_edge("doc", "validate")
    g.add_conditional_edges("validate", route_review, ["review", "index"])
    g.add_edge("review", "index")
    g.add_edge("index", END)
    return g.compile(checkpointer=checkpointer)
