"""문건 종류 분류와 종류별 목록 (https://github.com/reddol18/docflow/issues/90).

종류 목록은 색인 스키마의 `kinds:` (app/fields.py 머리말). 건의 종류는 종류 칸(rule: kind)의 값이다.

제안 (classify — 그래프 merge 노드가 건마다 한 번, 새 LLM 호출 없음)
  1. 규칙: 첫 쪽 OCR 앞 LINES줄에서 종류마다 match 정규식을 찾는다. 한 종류만 맞으면 그 종류 (확신도 1.0, source rule)
  2. 여러 종류가 맞으면: LLM 값이 그중 하나면 그것(확신도 = LLM 확신도), 아니면 스키마 순서 첫 종류 (확신도 AMBIGUOUS)
  3. 규칙이 하나도 안 맞으면: 종류 칸에 prompt가 있을 때 LLM 추출값(기존 추출 호출 한 번에 함께 — app/llm.extract,
     비용 장부·지시문은 그대로, 지시문 글은 스키마로 만든다)이 종류 이름이면 그것 (확신도 = LLM 확신도, source llm)
  4. 아무것도 없으면 빈 값 (확신도 0, source none)
  결과는 문서 info.kind {value, confidence, source, matched}. 확신도가 kinds.confidence_min보다 낮거나
  LLM이 고른·가른 종류(source llm)면 종류 칸에 검토 표시
  FLAG ('종류 확인'). 사람은 검토 화면에서 종류 칸 값을 확정·변경한다 (보통 칸 고치기 — 수정 이력·감사 로그 그대로).
  종류 칸에는 '필수 + 종류 이름 코드표' 기계 검수가 붙어 있어(app/fields.py _kinds) 빈 종류·모르는 종류도 표시된다.

종류별 목록 (volume_view·sheets)
  목록이 있는 종류(items[].list)마다 그 종류 건을 쪽 순서(원질서)대로 모은다. 순서 칸(order_field)에 정수를 적은 건은
  그 자리로 옮긴다 — 정렬 키는 (적은 수 또는 쪽 순서 순위, 적은 건 먼저, 쪽 순서 순위). 예외 사유 칸(exclude_field)이 찬 건은
  목록에서 빠지고 '제외 목록'에 사유와 함께 남는다 (사유가 곧 제외 표시라 사유 없는 제외는 없다).
  번호(list.no)는 철마다 1부터. 목록 칸 원천: list.no 번호, kind.name 종류 이름, vol 철, const 고정값,
  doc.first_page·doc.last_page·doc.pages(쪽 수)·doc.page_count(면수 — pages_field 값, 없으면 쪽 수), field.<건 단위 칸>.

면수 대조 (reconcile)
  철 장수(올린 쪽 수)와 철 안 모든 건의 면수 합계(목록 + 제외 + 목록 없는 종류 + 미분류)를 맞대어 본다. 다르거나 면수 칸이
  정수가 아닌 건이 있으면 불일치 — 철 화면의 종류별 목록 탭과 출력 전 검증(problem kind_pages)·목록 엑셀의 '면수 대조' 시트에
  보인다. 어느 건에도 붙지 않은 쪽(첫 시작 쪽 앞)이 있거나 사람이 면수를 바꿔 적으면 어긋난다.
"""
import re

from app import export, fields

FLAG = "종류 확인"  # 확신도가 낮은 종류 제안의 검토 표시 사유
LINES = 40  # 규칙이 보는 첫 쪽 OCR 줄 수
LINE_MAX = 200  # 규칙 정규식에 넣는 한 줄 길이 상한 (fields가 거른 정규식 + 짧은 줄 → 검사 시간이 묶인다)
AMBIGUOUS = 0.5  # 여러 종류 규칙이 맞고 LLM이 가르지 못할 때의 확신도
ORDER_RX = re.compile(r"[0-9]{1,4}")  # 순서 칸 값 (app/fields.py ORDER_PATTERN과 같게)
EXCLUDED_TITLE = "제외 목록"
RECON_TITLE = "면수 대조"
EXCLUDED_HEAD = ["철", "종류", "문서", "첫 쪽", "면수", "예외 사유"]
RECON_HEAD = ["철", "철 장수", "목록 면수", "제외 면수", "목록 없는 종류 면수", "미분류 면수", "합계", "차이", "대조"]
SOURCES = {"list.no", "kind.name", "doc.first_page", "doc.last_page", "doc.pages", "doc.page_count"}


def enabled(schema):
    return bool(schema.get("kinds"))


def kind_field(schema):
    return fields.by_rule(schema, fields.KIND_RULE)


def names(schema):
    return [it["name"] for it in schema["kinds"]["items"]]


def classify(schema, lines, b):
    """건 하나의 종류 제안 → {value, confidence, source, matched}. 스키마에 kinds가 없으면 None (LLM 호출 없음 — b는 이미
    한 추출 결과). lines = 첫 쪽 OCR 줄"""
    if not enabled(schema):
        return None
    text = [str(x)[:LINE_MAX] for x in (lines or [])[:LINES]]
    hit = [it["name"] for it in schema["kinds"]["items"] if any(rx.search(t) for rx in it["match"] for t in text)]
    f = kind_field(schema)
    cell = (b or {}).get(f["name"]) or {}
    lv = str(cell.get("value") or "").strip()
    try:
        lc = max(0.0, min(1.0, float(cell.get("confidence") or 0)))
    except (TypeError, ValueError):
        lc = 0.0
    if lv not in names(schema):
        lv, lc = "", 0.0
    if len(hit) == 1:
        return {"value": hit[0], "confidence": 1.0, "source": "rule", "matched": hit}
    if hit:
        if lv in hit:
            return {"value": lv, "confidence": round(lc, 4), "source": "llm", "matched": hit}
        return {"value": hit[0], "confidence": AMBIGUOUS, "source": "rule", "matched": hit}
    if lv:
        return {"value": lv, "confidence": round(lc, 4), "source": "llm", "matched": []}
    return {"value": "", "confidence": 0.0, "source": "none", "matched": []}


def review_flags(d, schema):
    """확신도가 낮거나 LLM이 고른·가른 종류 제안 → {종류 칸 flag_key: [FLAG]}. kinds 없는 스키마·제안 없는 문서(예전 철)는 빈 dict"""
    k = schema.get("kinds")
    kind = (d.get("info") or {}).get("kind")
    if not k or not isinstance(kind, dict):
        return {}
    # LLM이 고르거나(규칙 없음) 가른(규칙 여럿) 종류는 확신도와 상관없이 사람이 본다 — 확신도는 LLM이 스스로 낸 값이라 문서에 심은 글로
    # 높일 수 있고, 종류 칸은 OCR 근거 확인 밖이다 (보안 리뷰 LLM01, https://github.com/reddol18/docflow/pull/197)
    if kind.get("source") == "llm" or float(kind.get("confidence") or 0) < k["confidence_min"]:
        return {fields.flag_key(kind_field(schema)): [FLAG]}
    return {}


def _source_checker(doc_fields):
    def check(src):
        kind, _, key = src.partition(".")
        if src in ("vol", "const") or src in SOURCES or (kind == "field" and key in doc_fields):
            return
        raise export.TemplateError(f"모르는 source {src!r}")
    return check


def load_lists(schema):
    """종류별 목록 양식 {종류 이름: 시트 양식(export.parse_sheet 모양)}. kinds 없는 스키마는 {}.
    틀린 원천·형식·시트 이름(겹침, '제외 목록'·'면수 대조'와 겹침)은 export.TemplateError — 앱 시작 때 멈춘다"""
    if not enabled(schema):
        return {}
    check = _source_checker({f["name"] for f in fields.doc_fields(schema)})
    out = {}
    for it in schema["kinds"]["items"]:
        if "list" in it:
            out[it["name"]] = export.parse_sheet(f"kinds.{it['name']}", it["list"], check)
    titles = [s["title"].casefold() for s in out.values()] + [EXCLUDED_TITLE.casefold(), RECON_TITLE.casefold()]
    if len(set(titles)) != len(titles):
        raise export.TemplateError(f"kinds 목록 시트 이름이 겹침 ('{EXCLUDED_TITLE}'·'{RECON_TITLE}' 포함)")
    return out


def _val(d, name):
    return str((d.get("fields") or {}).get(name) or "").strip() if name else ""


def page_value(schema, d):
    """건의 면수: pages_field 값(정수), 없으면 쪽 수. 정수가 아니면 None"""
    pf = schema["kinds"].get("pages_field")
    if not pf:
        return len(d["pages"])
    v = _val(d, pf)
    return int(v) if re.fullmatch(r"[0-9]{1,6}", v) else None


def volume_view(schema, lists, vol, pages, docs):
    """철 하나의 종류별 목록·제외·미분류·면수 대조. lists = load_lists 결과.
    → {vol, lists: [{kind, title, columns, rows: [{no, doc_id, first_page, pages, order, cells}]}], excluded, unclassified,
       kinds: [종류별 건수·면수], reconcile, problems(목록 열의 필수 빈칸·형식 위반)}"""
    k = schema["kinds"]
    kf = kind_field(schema)["name"]
    of, xf = k.get("order_field"), k.get("exclude_field")
    docs = export.ordered_docs(pages, docs)
    kind_names = names(schema)
    bad, problems = [], []

    def pv(d):
        v = page_value(schema, d)
        if v is None:
            bad.append(d["doc_id"])
        return v

    out_lists, excluded, per_kind = [], [], []
    listed_pages = excluded_pages = unlisted_pages = 0
    for it in k["items"]:
        members = [d for d in docs if _val(d, kf) == it["name"]]
        ex = [d for d in members if _val(d, xf)]
        inc = [d for d in members if not _val(d, xf)]
        keyed = []
        for rank, d in enumerate(inc, 1):
            o = _val(d, of)
            explicit = int(o) if ORDER_RX.fullmatch(o) else None
            keyed.append(((rank if explicit is None else explicit, 0 if explicit is not None else 1, rank), d, explicit))
        keyed.sort(key=lambda x: x[0])
        inc_pages = sum(pv(d) or 0 for _, d, _ in keyed)
        ex_rows = []
        for d in ex:
            n = pv(d)
            ex_rows.append({"kind": it["name"], "doc_id": d["doc_id"], "first_page": d["pages"][0], "pages": n,
                            "reason": _val(d, xf)})
        excluded += ex_rows
        ex_pages = sum(r["pages"] or 0 for r in ex_rows)
        excluded_pages += ex_pages
        sheet = lists.get(it["name"])
        if sheet:
            listed_pages += inc_pages
            rows = []
            for i, (_, d, explicit) in enumerate(keyed, 1):
                vals = {"vol": vol, "list.no": i, "kind.name": it["name"], "doc.first_page": d["pages"][0],
                        "doc.last_page": d["pages"][-1], "doc.pages": len(d["pages"]), "doc.page_count": page_value(schema, d),
                        **{f"field.{n}": v for n, v in (d.get("fields") or {}).items()}}
                where = {"sheet": sheet["title"], "vol": vol, "doc_id": d["doc_id"]}
                rows.append({"no": i, "doc_id": d["doc_id"], "first_page": d["pages"][0], "pages": page_value(schema, d),
                             "order": explicit, "cells": export.row(sheet["columns"], vals, where, problems)})
            out_lists.append({"kind": it["name"], "title": sheet["title"],
                              "columns": [c["name"] for c in sheet["columns"]], "rows": rows})
        else:
            unlisted_pages += inc_pages
        per_kind.append({"name": it["name"], "list": sheet["title"] if sheet else None, "docs": len(inc),
                         "pages": inc_pages, "excluded_docs": len(ex), "excluded_pages": ex_pages})
    unclassified = [{"doc_id": d["doc_id"], "first_page": d["pages"][0], "pages": pv(d), "value": _val(d, kf)}
                    for d in docs if _val(d, kf) not in kind_names]
    unclassified_pages = sum(r["pages"] or 0 for r in unclassified)
    total = listed_pages + excluded_pages + unlisted_pages + unclassified_pages
    covered = sum(len(d["pages"]) for d in docs)
    recon = {"volume_pages": len(pages), "listed_pages": listed_pages, "excluded_pages": excluded_pages,
             "unlisted_pages": unlisted_pages, "unclassified_pages": unclassified_pages, "total": total,
             "diff": total - len(pages), "orphan_pages": len(pages) - covered, "bad_pages": bad,
             "match": total == len(pages) and not bad}
    return {"vol": vol, "lists": out_lists, "excluded": excluded, "unclassified": unclassified, "kinds": per_kind,
            "reconcile": recon, "problems": problems}


def problems(schema, lists, volumes):
    """출력 전 검증에 더할 문제: 면수 대조가 어긋난 철마다 kind_pages 하나 (합계·철 장수·면수 칸이 틀린 건 수만 — 값 없음).
    kinds 없는 스키마는 [] (출력 전 검증은 지금과 같다)"""
    if not enabled(schema):
        return []
    out = []
    for vol, pages, docs in volumes:
        r = volume_view(schema, lists, vol, pages, docs)["reconcile"]
        if not r["match"]:
            out.append({"sheet": RECON_TITLE, "vol": vol, "doc_id": None, "column": None, "kind": "kind_pages",
                        "total": r["total"], "pages": r["volume_pages"], "bad_pages": len(r["bad_pages"])})
    return out


def sheets(schema, lists, volumes):
    """종류별 목록 엑셀 시트 {제목: [머리 행, 값 행…]}: 목록마다 한 시트(철 차례로, 번호는 철마다 1부터) + 제외 목록 + 면수 대조"""
    out = {s["title"]: [[c["name"] for c in s["columns"]]] for s in lists.values()}
    out[EXCLUDED_TITLE] = [list(EXCLUDED_HEAD)]
    out[RECON_TITLE] = [list(RECON_HEAD)]
    for vol, pages, docs in volumes:
        v = volume_view(schema, lists, vol, pages, docs)
        for lst in v["lists"]:
            out[lst["title"]] += [r["cells"] for r in lst["rows"]]
        conv = export.convert  # 사람이 적은 사유도 제어 문자를 떼고 넣는다 (xlsx에 못 쓰는 글자)
        out[EXCLUDED_TITLE] += [[vol, r["kind"], r["doc_id"], r["first_page"], r["pages"],
                                 conv(r["reason"], {"format": "text"})[0]] for r in v["excluded"]]
        r = v["reconcile"]
        out[RECON_TITLE].append([vol, r["volume_pages"], r["listed_pages"], r["excluded_pages"], r["unlisted_pages"],
                                 r["unclassified_pages"], r["total"], r["diff"], "일치" if r["match"] else "불일치"])
    return out
