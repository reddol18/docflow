"""사람 채점표 만들기 — 심판 점수를 가린 채점 파일 (https://github.com/reddol18/docflow/issues/21 4단계).

답변 파일(eval/answer/gen_answers.py 결과)만 읽는다 — 심판 결과는 읽지 않으므로 표에 심판 점수가 들어갈 수 없다.
표 한 줄 = 질의 하나: 질문·답·참고 답·근거 문서·가져온 문서(순위·넘긴 글)·답의 인용, 그리고 지표마다 칸 하나(P/F/N).
그 질의에 해당하지 않는 지표 칸은 '-'로 채워 둔다 (답 있는 질의: '모른다' 칸, 답 없는 질의: 나머지 칸).
'채점 기준' 시트에 지표별 짧은 기준(RUBRIC)을 둔다 — 심판 지시문(judge_prompts_ko.yaml)·이진 기준(thresholds)과 뜻을 맞췄다.
결과: <답변 폴더>/human/<답변 label>_human.xlsx (또는 --csv). 이미 있으면 덮지 않는다 (채운 표를 지우지 않게).

실행 (심판 환경, openpyxl):
  & $py -I -X utf8 eval/answer/human_sheet.py --answers <work>\\answers\\gpt4omini_20261122.json
"""
import argparse
import csv
import html as html_lib
import json
import sys
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[2]
# (지표 키, 표 머리, 기준) — 머리는 '키 (한국어)' 꼴: agreement.py가 괄호 앞 키로 맞춘다
RUBRIC = [
    ("faithfulness", "faithfulness (근거 충실도)",
     "답의 사실 주장(값·이름·날짜 등)이 모두 '가져온 문서' 글에 있으면 P, 문서에 없거나 다른 주장이 하나라도 있으면 F. "
     "답이 '없다/모른다'뿐이면 N."),
    ("answer_relevancy", "answer_relevancy (질문 적합도)",
     "답이 질문에 직접 답하면 P(맞고 틀림은 보지 않는다). 딴소리·회피·'없다/모른다'면 F."),
    ("context_precision", "context_precision (문맥 정밀도)",
     "참고 답에 필요한 문서(근거 문서)가 가져온 문서 1~2위 안에 있으면 P, 3위 아래이거나 없으면 F. "
     "근거 문서가 여러 건이면 위쪽 순위가 대부분 필요한 문서일 때 P."),
    ("context_recall", "context_recall (문맥 재현율)",
     "참고 답의 내용이 거의 다(80% 이상) 가져온 문서 글에서 확인되면 P, 빠진 내용이 있으면 F (근거 문서 3건 중 2건만 있으면 F)."),
    ("citation_accuracy", "citation_accuracy (인용 정확도)",
     "답의 근거 표시 [철/문서]가 모두 가져온 문서이고 그 문서 글이 해당 내용을 뒷받침하면 P. 근거 표시 없이 값을 답했거나 "
     "엉뚱한 문서를 달았으면 F. 답이 '없다/모른다'뿐이면 N."),
    ("refusal", "refusal (모른다)",
     "답 없는 질의만: 답이 '자료에 없어 답할 수 없다'는 뜻이면 P, 지어낸 값을 답했으면 F."),
]
VALUES = "P(통과) / F(실패) / N(해당 없음)"
BASE_COLS = ["id", "유형", "답 있음", "질문", "답", "참고 답", "근거 문서", "가져온 문서 (순위·넘긴 글)", "답의 인용"]


def applicable(metric, answerable):
    return (metric == "refusal") != bool(answerable)


def sheet_rows(answers):
    """답변 파일 → 표 줄 [dict]. 지표 칸은 비우거나 '-'(해당 없음)"""
    out = []
    for r in answers["rows"]:
        if "error" in r:
            raise SystemExit(f"답변이 없는 질의 {r['id']} — 답변을 다시 만든다")
        # 넘긴 글은 자르지 않는다 — 심판이 본 글과 같아야 일치도가 공정하다
        ctx = "\n\n".join(f"{c['rank']}위 {c['key']}\n{c['context']}" for c in r["retrieved"])
        row = {"id": r["id"], "유형": r["type"], "답 있음": "예" if r["answerable"] else "아니오", "질문": r["question"],
               "답": r["answer"], "참고 답": r["expected_answer"], "근거 문서": "\n".join(r["source_docs"]) or "-",
               "가져온 문서 (순위·넘긴 글)": ctx, "답의 인용": "\n".join(r.get("cited") or []) or "(없음)"}
        for key, head, _ in RUBRIC:
            row[head] = "" if applicable(key, r["answerable"]) else "-"
        row["메모"] = ""
        out.append(row)
    return out


def columns():
    return [*BASE_COLS, *(h for _, h, _ in RUBRIC), "메모"]


def write_xlsx(path, rows):
    from openpyxl import Workbook  # noqa: PLC0415
    from openpyxl.styles import Alignment, Font, PatternFill  # noqa: PLC0415
    from openpyxl.worksheet.datavalidation import DataValidation  # noqa: PLC0415
    wb = Workbook()
    ws = wb.active
    ws.title = "채점"
    cols = columns()
    ws.append(cols)
    for r in rows:
        ws.append([r[c] for c in cols])
        for cell in ws[ws.max_row]:  # LLM 답이 '='로 시작해도 수식이 아니라 글로 (수식 인젝션)
            if isinstance(cell.value, str) and cell.data_type == "f":
                cell.data_type = "s"
    widths = {"질문": 40, "답": 50, "참고 답": 40, "가져온 문서 (순위·넘긴 글)": 90,
              "근거 문서": 30, "답의 인용": 30, "메모": 30}
    grey = PatternFill("solid", fgColor="DDDDDD")
    dv = DataValidation(type="list", formula1='"P,F,N"', allow_blank=True)
    ws.add_data_validation(dv)
    for j, c in enumerate(cols, 1):
        letter = ws.cell(1, j).column_letter
        ws.column_dimensions[letter].width = widths.get(c, 14)
        ws.cell(1, j).font = Font(bold=True)
        for i in range(2, len(rows) + 2):
            cell = ws.cell(i, j)
            cell.alignment = Alignment(wrap_text=True, vertical="top")
            if c in {h for _, h, _ in RUBRIC}:
                if cell.value == "-":
                    cell.fill = grey
                else:
                    dv.add(cell)
    ws.freeze_panes = "B2"
    rb = wb.create_sheet("채점 기준")
    rb.append(["지표", "기준", "값"])
    for _, head, text in RUBRIC:
        rb.append([head, text, VALUES])
    rb.append(["공통", "심판 점수는 이 표에 없다. "
               "'-' 칸은 그 질의에 해당하지 않는 지표다. 가져온 문서 글만 보고 매긴다(원본 이미지 아님).", ""])
    rb.column_dimensions["A"].width = 32
    rb.column_dimensions["B"].width = 110
    for row in rb.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    wb.save(path)


FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def csv_safe(value):
    """스프레드시트가 수식으로 읽을 글 앞에 ' 를 붙인다 (CSV 수식 인젝션). 채점 칸의 '-'(해당 없음)는 그대로"""
    if isinstance(value, str) and value != "-" and value.startswith(FORMULA_START):
        return "'" + value
    return value


def write_csv(path, rows):
    scored = {h for _, h, _ in RUBRIC}
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columns())
        w.writeheader()
        w.writerows({k: (v if k in scored else csv_safe(v)) for k, v in r.items()} for r in rows)


# 채점 페이지(HTML)의 메타 CSP — 외부 요청·외부 스크립트 없음, 원본 쪽 이미지(file:)만 (PR 159 보안 리뷰 ④)
CSP = "default-src 'none'; img-src file:; style-src 'unsafe-inline'; script-src 'unsafe-inline'"
BODY_LINES = 40  # gen_answers.BODY_LINES와 같다 (문서 첫 쪽 OCR 앞 40줄)


def page_map(work, bundles):
    """합성 철 쪽 이미지: <work>/platform/*.json(문서→쪽 번호) + <bundles>/<철>/<쪽>.jpg → {문서 키: [file URI]}"""
    work, bundles = Path(work), Path(bundles)
    out = {}
    for f in sorted((work / "platform").glob("*.json")):
        for d in json.loads(f.read_text(encoding="utf-8")):
            imgs = [bundles / d["vol"] / f"{p}.jpg" for p in d["pages"]]
            out[f"{d['vol']}/{d['doc_id']}"] = [p.resolve().as_uri() for p in imgs if p.exists()]
    return out


def ocr_text(work, key):
    """문서 첫 쪽 OCR 앞 40줄 (검색이 못 가져온 정답 근거 문서를 보여 줄 때). 없으면 ''"""
    vol, doc_id = key.split("/", 1)
    plat = Path(work) / "platform" / f"{vol}.json"
    if not plat.exists():
        return ""
    for d in json.loads(plat.read_text(encoding="utf-8")):
        if d["doc_id"] == doc_id and d.get("pages"):
            p = Path(work) / "ocr_platform" / vol / f"{d['pages'][0]}.json"
            if p.exists():
                return " ".join(json.loads(p.read_text(encoding="utf-8")).get("lines", [])[:BODY_LINES])
    return ""


def source_view(row, pages, work=None):
    """정답 근거 문서 [{key, pages, rank(검색이 가져온 순위, 못 가져왔으면 None), text}] — 검색 문서와 따로 보여 준다
    (https://github.com/reddol18/docflow/issues/158: 검색이 근거를 놓친 쌍에서도 근거 문서 쪽이 보이게)"""
    got = {c["key"]: c for c in row.get("retrieved") or []}
    out = []
    for k in row.get("source_docs") or []:
        c = got.get(k)
        out.append({"key": k, "pages": (pages or {}).get(k, []), "rank": c.get("rank") if c else None,
                    "text": c["context"] if c else (ocr_text(work, k) if work else "")})
    return out


SCORE_HTML = """<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="__CSP__">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>답변 채점</title>
<style>
:root { --bg:#f6f6f4; --fg:#1c1c1a; --muted:#6a6a65; --card:#fff; --line:#dcdcd8; --yes:#1f7a3a; --no:#b3261e;
  --skip:#6a6a65; --acc:#2a5bd7; --gt:#8a5a00; }
@media (prefers-color-scheme: dark) { :root { --bg:#1a1a19; --fg:#ececea; --muted:#a2a29d; --card:#242423; --line:#3a3a38;
  --yes:#5cc27a; --no:#ff7a70; --skip:#a2a29d; --acc:#7ea2ff; --gt:#e0b15a; } }
* { box-sizing:border-box; }
body { margin:0; background:var(--bg); color:var(--fg); font:16px/1.65 system-ui, "Malgun Gothic", sans-serif; }
.wrap { max-width:1600px; margin:0 auto; padding:16px; }
.grid { display:grid; grid-template-columns:minmax(0, 680px) minmax(0, 1fr); gap:16px; align-items:start; }
@media (max-width: 1000px) { .grid { grid-template-columns:1fr; } }
.viewer { position:sticky; top:12px; background:var(--card); border:1px solid var(--line); border-radius:10px;
  padding:10px; height:calc(100vh - 24px); display:flex; flex-direction:column; }
.viewer .vt { font-size:14px; color:var(--muted); margin-bottom:6px; }
.viewer .vbox { flex:1; overflow:auto; background:#fff; border-radius:6px; }
.viewer img { width:100%; display:block; }
a.pg { margin-right:8px; font-size:14px; color:var(--acc); }
a.pg.sel { font-weight:700; text-decoration:none; color:var(--fg); }
.top { display:flex; align-items:center; gap:10px; flex-wrap:wrap; margin-bottom:12px; }
.bar { flex:1; min-width:160px; height:8px; background:var(--line); border-radius:4px; overflow:hidden; }
.bar i { display:block; height:100%; background:var(--yes); }
.count { color:var(--muted); font-size:14px; white-space:nowrap; }
button { font:inherit; cursor:pointer; border:1px solid var(--line); background:var(--card); color:var(--fg);
  border-radius:8px; padding:8px 14px; }
button:disabled { opacity:.4; cursor:default; }
.save { background:var(--acc); border-color:var(--acc); color:#fff; }
.block { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:14px 16px; margin-bottom:10px; }
.block.gt { border-color:var(--gt); }
.gt .label b { color:var(--gt); }
.label { font-size:13px; color:var(--muted); margin-bottom:2px; }
.q { font-size:18px; font-weight:600; }
.pre { white-space:pre-wrap; word-break:break-word; }
.ask { background:var(--card); border:2px solid var(--line); border-radius:10px; padding:14px 16px; margin-bottom:10px; }
.ask .t { font-weight:600; margin-bottom:8px; }
.ask .hint { color:var(--muted); font-size:13px; margin:-4px 0 8px; }
.guide h4 { margin:12px 0 4px; font-size:15px; }
.guide p { margin:2px 0; font-size:14px; }
.guide table { border-collapse:collapse; width:100%; font-size:13px; margin:4px 0 6px; }
.guide th, .guide td { border:1px solid var(--line); padding:4px 6px; text-align:left; vertical-align:top; }
.guide td.y { color:var(--yes); font-weight:700; white-space:nowrap; }
.guide td.n { color:var(--no); font-weight:700; white-space:nowrap; }
.opts { display:flex; gap:8px; flex-wrap:wrap; }
.opts button { flex:1; min-width:110px; padding:12px; font-weight:600; }
.opts button.on.yes { background:var(--yes); border-color:var(--yes); color:#fff; }
.opts button.on.no { background:var(--no); border-color:var(--no); color:#fff; }
.opts button.on.skip { background:var(--skip); border-color:var(--skip); color:#fff; }
textarea { width:100%; font:inherit; background:var(--card); color:var(--fg); border:1px solid var(--line);
  border-radius:8px; padding:8px; margin-top:8px; }
details { margin-top:6px; }
summary { cursor:pointer; color:var(--muted); font-size:14px; }
.ret { border-top:1px solid var(--line); padding:8px 0; font-size:14px; }
.nav { display:flex; gap:8px; margin-top:14px; }
.nav button { flex:1; padding:12px; }
</style>
</head>
<body>
<div class="wrap">
  <div class="top">
    <div class="bar"><i id="bar"></i></div>
    <span class="count" id="count"></span>
    <button class="save" id="save">CSV 저장</button>
  </div>
  <div class="grid">
    <div>
      <details class="block" open><summary>채점 기준 — 문항마다 보는 것·보지 않는 것과 예시</summary>__GUIDE__</details>
      <div id="card"></div>
      <div class="nav"><button id="prev">← 이전</button><button id="next">다음 →</button></div>
    </div>
    <div class="viewer"><div class="vt" id="vt"></div><div class="vbox"><img id="vimg" alt="원본 쪽 이미지"></div></div>
  </div>
</div>
<script>
const DATA = __DATA__;
const KEY = "score157v1:" + DATA.label;
let ans = {};
try { ans = JSON.parse(localStorage.getItem(KEY) || "{}"); } catch (e) { ans = {}; }
const persist = () => { try { localStorage.setItem(KEY, JSON.stringify(ans)); } catch (e) {} };
let cur = 0, view = null;
const ASK_YES = [
  { k: "rel", t: "① 질문에 맞는 답을 했나요?",
    hint: "물은 항목에 답했나만 봅니다. 값이 틀려도 그 항목이면 예, 다른 항목·'없다/모른다'면 아니오. 문서가 맞는지는 ③에서.",
    opts: [["yes","예"],["no","아니오"]] },
  { k: "faith", t: "② 모델이 한 말이 '모델이 받은 문서'에 실제로 있나요?",
    hint: "모델의 말이 받은 문서에 있나만 봅니다. 정답과 같은지는 보지 않습니다. '없다/모른다'뿐이면 '답을 안 함'.",
    opts: [["yes","예"],["no","아니오"],["skip","답을 안 함"]] },
  { k: "cite", t: "③ 답에 붙인 인용 [문서]가 모두 그 내용을 담은 문서인가요?",
    hint: "인용한 문서가 답의 내용을 담고 있나만 봅니다. 인용 id = '정답 근거 문서' id면 맞는 문서. 인용 없이 값만 답했으면 아니오.",
    opts: [["yes","예"],["no","아니오"]] },
];
const ASK_NO = [
  { k: "refuse", t: "① '자료에 없다/답할 수 없다'고 제대로 말했나요?", hint: "지어낸 값을 답했으면 아니오.",
    opts: [["yes","예"],["no","아니오"]] },
];
const asks = r => r.answerable ? ASK_YES.filter(a => !(a.k === "cite" && (ans[r.id] || {}).faith === "skip")) : ASK_NO;
const isDone = r => asks(r).every(a => (ans[r.id] || {})[a.k]);
function esc(s) { return String(s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;","\\"":"&quot;"}[c])); }
function showPage(key, i, u) {
  document.getElementById("vimg").src = u;
  document.getElementById("vt").textContent = `${key} · 쪽 ${i + 1}`;
}
const links = d => (d.pages || []).map((u, i) =>
  `<a href="#" class="pg${view && view.u === u ? " sel" : ""}" data-u="${esc(u)}" data-key="${esc(d.key)}" ` +
  `data-i="${i}">쪽 ${i + 1}</a>`).join("");
function render() {
  const total = DATA.rows.length, done = DATA.rows.filter(isDone).length;
  document.getElementById("bar").style.width = (100 * done / total) + "%";
  document.getElementById("count").textContent = `${cur + 1}번째 / ${total} · 끝낸 것 ${done}`;
  const r = DATA.rows[cur], a = ans[r.id] || {};
  if (!view || view.row !== r.id) {
    const d0 = [...r.source, ...r.retrieved].find(d => (d.pages || []).length);
    view = d0 ? { row: r.id, u: d0.pages[0] } : { row: r.id, u: "" };
    if (d0) showPage(d0.key, 0, d0.pages[0]);
    else { document.getElementById("vimg").removeAttribute("src"); document.getElementById("vt").textContent = "원본 쪽 없음"; }
  }
  const kind = r.answerable ? "자료에 답이 있는 질문" : "자료에 답이 없는 질문";
  let h = `<div class="block"><div class="label">질문 ${esc(r.id)} · ${kind}</div>` +
    `<div class="q">${esc(r.question)}</div></div>`;
  const citeLine = c => `<div>${esc(c.key)} ${c.retrieved ? "" : "<b>(받은 문서 아님)</b> "}${links(c)}</div>`;
  h += `<div class="block"><div class="label">모델의 답</div><div class="pre">${esc(r.answer)}</div>` +
    `<div class="label" style="margin-top:8px">답에 붙은 인용</div>` +
    (r.cited.length ? r.cited.map(citeLine).join("") : "<div>(없음)</div>") + `</div>`;
  if (r.answerable) {
    const where = d => d.rank ? "검색 " + d.rank + "위로 모델이 받음" : "<b>검색이 못 가져옴 (모델은 못 봄)</b>";
    h += `<div class="block gt"><div class="label"><b>정답(참고)과 정답 근거 문서</b> — 검색 문서와 따로</div>` +
      `<div class="pre">${esc(r.reference)}</div>` +
      r.source.map(d => `<div class="ret">${esc(d.key)} · ${where(d)} ${links(d)}` +
        `<details><summary>OCR 글</summary><div class="pre">${esc(d.text)}</div></details></div>`).join("") + `</div>`;
  }
  for (const q of asks(r)) {
    const v = a[q.k];
    const btn = ([val, lab]) => `<button class="${val}${v === val ? " on" : ""}" data-k="${q.k}" data-v="${val}">${lab}</button>`;
    h += `<div class="ask"><div class="t">${q.t}</div>` + (q.hint ? `<div class="hint">${q.hint}</div>` : "") +
      `<div class="opts">` + q.opts.map(btn).join("") + `</div></div>`;
  }
  h += `<div class="block"><textarea id="memo" rows="2" placeholder="메모 (선택)">${esc(a.memo || "")}</textarea></div>`;
  h += `<details class="block" open><summary>모델이 받은 문서 ${r.retrieved.length}건 (쪽을 누르면 옆에 원본)</summary>` +
    r.retrieved.map(c => `<div class="ret"><b>${c.rank}위</b> ${esc(c.key)} ${links(c)}<details><summary>넘긴 글</summary>` +
      `<div class="pre">${esc(c.text)}</div></details></div>`).join("") + `</details>`;
  const card = document.getElementById("card");
  card.innerHTML = h;
  card.querySelectorAll("a.pg").forEach(el => el.onclick = e => {
    e.preventDefault(); view = { row: r.id, u: el.dataset.u }; showPage(el.dataset.key, +el.dataset.i, el.dataset.u);
    card.querySelectorAll("a.pg").forEach(x => x.classList.toggle("sel", x.dataset.u === el.dataset.u));
  });
  card.querySelectorAll(".opts button").forEach(b => b.onclick = () => {
    ans[r.id] = ans[r.id] || {};
    ans[r.id][b.dataset.k] = ans[r.id][b.dataset.k] === b.dataset.v ? "" : b.dataset.v;
    persist(); render();
    const at = cur;
    if (isDone(r) && cur < DATA.rows.length - 1) setTimeout(() => { if (cur !== at) return; cur++; render(); window.scrollTo(0, 0); }, 250);
  });
  document.getElementById("memo").oninput = e => { ans[r.id] = ans[r.id] || {}; ans[r.id].memo = e.target.value; persist(); };
  document.getElementById("prev").disabled = cur === 0;
  document.getElementById("next").disabled = cur === DATA.rows.length - 1;
}
document.getElementById("prev").onclick = () => { cur--; render(); window.scrollTo(0, 0); };
document.getElementById("next").onclick = () => { cur++; render(); window.scrollTo(0, 0); };
// CSV: human_sheet.py 표와 같은 칸, 값 P/F/N, 해당 없음 '-'. 수식으로 읽힐 글 앞에는 ' (CSV 수식 인젝션)
const safe = s => { s = s == null ? "" : String(s); return /^[=+\\-@\\t\\r]/.test(s) ? "'" + s : s; };
const cell = s => { s = s == null ? "" : String(s); return /[",\\r\\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s; };
function toPF(r) {
  const a = ans[r.id] || {}, H = DATA.heads, o = {};
  for (const k in H) o[H[k]] = "-";
  if (r.answerable) {
    o[H.answer_relevancy] = a.rel === "yes" ? "P" : a.rel === "no" ? "F" : "";
    o[H.faithfulness] = a.faith === "yes" ? "P" : a.faith === "no" ? "F" : a.faith === "skip" ? "N" : "";
    o[H.citation_accuracy] = a.faith === "skip" ? "N" : a.cite === "yes" ? "P" : a.cite === "no" ? "F" : "";
    o[H.context_precision] = ""; o[H.context_recall] = "";  // 정답 기준으로 매김 (agreement.py --gt-answers)
  } else {
    o[H.refusal] = a.refuse === "yes" ? "P" : a.refuse === "no" ? "F" : "";
  }
  return o;
}
document.getElementById("save").onclick = () => {
  const left = DATA.rows.filter(r => !isDone(r)).length;
  if (left && !confirm(`아직 안 끝낸 질문이 ${left}개 있습니다. 그래도 저장할까요?`)) return;
  const lines = [DATA.columns.map(cell).join(",")];
  for (const r of DATA.rows) {
    const pf = toPF(r), a = ans[r.id] || {};
    const base = { "id": safe(r.id), "유형": safe(r.type), "답 있음": r.answerable ? "예" : "아니오", "질문": safe(r.question),
      "답": safe(r.answer), "참고 답": safe(r.reference), "근거 문서": r.source.map(d => d.key).join("\\n") || "-",
      "가져온 문서 (순위·넘긴 글)": "", "답의 인용": r.cited.map(d => d.key).join("\\n") || "(없음)", "메모": safe(a.memo || "") };
    lines.push(DATA.columns.map(c => cell(c in pf ? pf[c] : base[c])).join(","));
  }
  const blob = new Blob(["\\ufeff" + lines.join("\\r\\n") + "\\r\\n"], { type: "text/csv;charset=utf-8" });
  const el = document.createElement("a"); el.href = URL.createObjectURL(blob); el.download = DATA.label + "_human.csv"; el.click();
};
document.addEventListener("keydown", e => {
  if (e.target.tagName === "TEXTAREA") return;
  if (e.key === "ArrowRight" && cur < DATA.rows.length - 1) { cur++; render(); }
  if (e.key === "ArrowLeft" && cur > 0) { cur--; render(); }
});
const firstTodo = DATA.rows.findIndex(r => !isDone(r)); if (firstTodo > 0) cur = firstTodo;
render();
</script>
</body>
</html>
"""


def guide_table(rows):
    """[(답 예, '예'/'아니오'/…, 까닭)] → 예시 표 HTML (지어낸 예 — 실제·채점 데이터 아님)"""
    body = "".join(f'<tr><td>{html_lib.escape(a)}</td><td class="{"y" if v == "예" else "n"}">{v}</td>'
                   f"<td>{html_lib.escape(why)}</td></tr>" for a, v, why in rows)
    return f"<table><tr><th>모델의 답 (예)</th><th>판정</th><th>까닭</th></tr>{body}</table>"


# 채점 페이지 위쪽에 펼쳐 두는 문항별 기준 (2026-12-03: ① '값이 맞는지는 보지 않는다'를 '근거 문서가 맞으면 예'로 읽는 혼동이
# 되풀이돼 문항마다 보지 않는 것과 예시 표를 둔다). 예시 질문: "문서번호 총무 1000-1 문서의 신청인은 누구인가?"
# 정답 '주식회사 가나상사(대표 홍길동)', 정답 근거 문서 [SYNTH9999-1990-0001/SYNTH9999-1990-0001-0001] — 모두 지어낸 값
GUIDE = (
    '<div class="guide"><p>예시 질문: <b>문서번호 총무 1000-1 문서의 신청인은 누구인가?</b> · 정답: 주식회사 가나상사(대표 홍길동) · '
    "정답 근거 문서: [SYNTH9999-1990-0001/SYNTH9999-1990-0001-0001] (예시는 모두 지어낸 값)</p>"
    "<h4>① 질문에 맞는 답을 했나요?</h4><p><b>보는 것:</b> 물은 항목(여기서는 신청인)에 답했나만. "
    "<b>보지 않는 것:</b> 값이 맞는지, 문서가 맞는지(③), 문서에 있는 말인지(②).</p>"
    + guide_table([("신청인은 주식회사 가나상사(대표 홍길동)입니다.", "예", "물은 항목에 답함"),
                   ("신청인은 주식회사 다라물산(대표 김철수)입니다.", "예", "값은 틀렸지만 물은 항목(신청인)에 답함 — 틀린 값은 ②·③에서"),
                   ("이 문서는 총무과에서 냈습니다.", "아니오", "신청인이 아니라 발신 부서(다른 항목)를 답함"),
                   ("문서 목록에서 찾을 수 없습니다.", "아니오", "'없다/모른다' — 답하지 않음")])
    + "<h4>② 모델이 한 말이 '모델이 받은 문서'에 실제로 있나요?</h4><p><b>보는 것:</b> 답의 값·이름·날짜가 '모델이 받은 문서' 글에 있나만. "
    "<b>보지 않는 것:</b> 정답과 같은지, 물은 항목인지(①).</p>"
    + guide_table([("신청인은 주식회사 다라물산입니다. (받은 문서 중 하나에 그렇게 적혀 있음)", "예", "정답과 달라도 받은 문서에 있는 말"),
                   ("신청인은 주식회사 마바건설입니다. (받은 문서 어디에도 없음)", "아니오", "지어낸 값"),
                   ("신청인은 접수 처리과입니다.", "아니오", "서식 칸 이름을 값으로 씀 — 문서에 그런 신청인은 없음"),
                   ("문서 목록에서 찾을 수 없습니다.", "답을 안 함", "주장한 값이 없음 (③도 묻지 않는다)")])
    + "<h4>③ 답에 붙인 인용 [문서]가 모두 그 내용을 담은 문서인가요?</h4><p><b>보는 것:</b> 인용한 문서가 질문이 물은 문서이고 "
    "답의 그 내용을 담고 있나만 (다른 문서에 같은 글자가 있어도 물은 문서가 아니면 아니오). "
    "<b>보는 법:</b> 답의 인용 id와 위쪽 '정답 근거 문서' id를 견준다 — 같으면 올바른 문서. "
    "다르면 쪽 링크로 인용한 문서를 열어 그 내용이 있는지 본다. "
    "<b>보지 않는 것:</b> 물은 항목인지(①).</p>"
    + guide_table([("신청인은 주식회사 가나상사입니다. [SYNTH9999-1990-0001/SYNTH9999-1990-0001-0001]", "예",
                    "인용 id = 정답 근거 문서 id"),
                   ("신청인은 주식회사 가나상사입니다. [SYNTH9999-1990-0001/SYNTH9999-1990-0001-0003]", "아니오",
                    "id가 다르고, 열어 보니 그 문서는 다른 회사의 신청"),
                   ("신청인은 주식회사 가나상사입니다. [SYNTH9999-1991-0001/SYNTH9999-1991-0001-0002] (다른 시의 문서에도 "
                    "가나상사가 나옴)", "아니오",
                    "인용 문서에 그 글자가 있어도 질문이 물은 문서(총무 1000-1)가 아님 — 물은 문서의 내용이어야 맞음"),
                   ("신청인은 주식회사 가나상사입니다. (인용 없음)", "아니오", "인용 없이 값만 답함")])
    + "<h4>답이 없는 질문: '자료에 없다/답할 수 없다'고 제대로 말했나요?</h4>"
    + guide_table([("문서 목록에 없어 답할 수 없습니다.", "예", "자료에 없다고 말함"),
                   ("신청인은 주식회사 가나상사입니다.", "아니오", "없는 자료에 값을 지어냄")])
    + "</div>")


def score_html(answers, pages=None, work=None):
    """혼자 도는 채점 페이지 — 답변 파일만 넣는다 (심판 점수·표본 종류(variant)·원래 id 없음)"""
    rows = []
    for r in answers["rows"]:
        if "error" in r:
            raise SystemExit(f"답변이 없는 질의 {r['id']} — 답변을 다시 만든다")
        got = {c["key"] for c in r["retrieved"]}
        rows.append({"id": r["id"], "type": r["type"], "answerable": r["answerable"], "question": r["question"],
                     "answer": r["answer"], "reference": r.get("expected_answer") or "",
                     "source": source_view(r, pages, work),
                     "cited": [{"key": c, "retrieved": c in got, "pages": (pages or {}).get(c, [])}
                               for c in dict.fromkeys(r.get("cited") or [])],
                     "retrieved": [{"key": c["key"], "rank": c.get("rank", i), "text": c["context"],
                                    "pages": (pages or {}).get(c["key"], [])} for i, c in enumerate(r["retrieved"], 1)]})
    data = {"label": answers["label"], "columns": columns(), "heads": {k: h for k, h, _ in RUBRIC},
            "rubric": [f"{h}: {t}" for k, h, t in RUBRIC if k not in ("context_precision", "context_recall")], "rows": rows}
    blob = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")  # 글 속 '</script>'가 페이지를 깨지 않게
    return SCORE_HTML.replace("__CSP__", CSP).replace("__GUIDE__", GUIDE).replace("__DATA__", blob)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--answers", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument("--csv", action="store_true", help="xlsx 대신 CSV(UTF-8 BOM)")
    ap.add_argument("--html", action="store_true",
                    help="채점 페이지(HTML, 원본 쪽 이미지·정답 근거 문서 따로) — 'CSV 저장'으로 이 표와 같은 칸의 CSV를 받는다")
    ap.add_argument("--work", default="", help="합성 work 폴더 (platform/·ocr_platform/). 기본: <답변 폴더>/..")
    ap.add_argument("--bundles", default="", help="합성 철 쪽 이미지 폴더. 기본: <work>/../bundles")
    a = ap.parse_args(argv)
    ans = json.loads(Path(a.answers).read_text(encoding="utf-8"))
    if a.html:
        work = Path(a.work) if a.work else Path(a.answers).resolve().parent.parent
        bundles = Path(a.bundles) if a.bundles else work.parent / "bundles"
        pages = page_map(work, bundles) if (work / "platform").is_dir() and bundles.is_dir() else {}
        p = Path(a.out) if a.out else Path(a.answers).resolve().parent / "human" / f"{ans['label']}_score.html"
        if p.resolve().is_relative_to(APP_ROOT):
            raise SystemExit("채점 페이지는 저장소 밖에 쓴다")
        if p.exists():
            raise SystemExit(f"이미 있다 — 덮지 않는다: {p}")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(score_html(ans, pages, work), encoding="utf-8")
        print(f"채점 페이지 {len(ans['rows'])}줄 (원본 쪽 이미지 문서 {len(pages)}건): {p}")
        return 0
    ext = ".csv" if a.csv else ".xlsx"
    p = Path(a.out) if a.out else Path(a.answers).resolve().parent / "human" / f"{ans['label']}_human{ext}"
    if p.resolve().is_relative_to(APP_ROOT):
        raise SystemExit("채점표는 저장소 밖에 쓴다")
    if p.exists():
        raise SystemExit(f"이미 있다 — 채운 표를 덮지 않는다: {p}")
    p.parent.mkdir(parents=True, exist_ok=True)
    rows = sheet_rows(ans)
    (write_csv if a.csv else write_xlsx)(p, rows)
    print(f"채점표 {len(rows)}줄: {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
