"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { api, type FieldDef, type Schema, type SearchHit } from "@/lib/api";
import { Card } from "@/components/ui";

const Q_MAX = 200; // 검색어 길이 상한 — 서버(`app/main.py`의 Q_MAX)와 같게
const REASON_MAX = 200; // 👎 이유 길이 상한 — 서버(`app/opseval.py`의 REASON_MAX)와 같게
// 바로 다시 검색: 앞 결과가 나온 뒤 이 시간 안에, 결과를 하나도 누르지 않고 다른 질의로 다시 찾으면 신호 하나 (https://github.com/reddol18/docflow/issues/23)
const REQUERY_MS = 30_000;
// 신호는 보내고 잊는다 — 실패해도 검색·답변 화면은 그대로
const send = (body: Parameters<typeof api.signal>[0]) => void api.signal(body).catch(() => {});
// 예시 칩은 김해 450건에 답이 있는 주제만 — 예전 '1997년 도로 점용 허가'는 답 없는 질의였다 (https://github.com/reddol18/docflow/issues/61)
const EXAMPLES = ["공장설립 변경 신고", "한국전력공사 송전철탑", "1999년 행정심판청구서", "폐기물 처리 사업장"];

export default function SearchPage() {
  // 화면 주소에도 질의를 싣지 않는다 — 예전 '?q=… 로 열면 바로 검색'은 뺐다: 질의가 브라우저 기록·화면 서버·인그레스 접근 로그에
  // 남는다 (https://github.com/reddol18/docflow/issues/131, ASVS V8.3.1). 검색은 늘 입력란에서 시작하고 API는 POST 본문으로 받는다
  const [q, setQ] = useState("");
  const router = useRouter();
  // 예전 링크(/search?q=…)로 열렸으면 주소에서 질의를 지운다 — 기록의 이 항목을 /search로 바꿔 뒤로 가기·방문 기록에 남지 않게
  useEffect(() => {
    if (new URLSearchParams(window.location.search).has("q")) router.replace("/search");
  }, [router]);
  const [yf, setYf] = useState("");
  const [yt, setYt] = useState("");
  const [hits, setHits] = useState<SearchHit[] | null>(null);
  const [answer, setAnswer] = useState<{ text: string; sources: SearchHit[]; warnings: string[]; id?: string; q: string } | null>(null);
  // 👍/👎: 고른 표, 👎 이유 입력, 보냄 상태
  const [vote, setVote] = useState<1 | -1 | null>(null);
  const [reason, setReason] = useState("");
  const [voteMsg, setVoteMsg] = useState<string | null>(null);
  const [voting, setVoting] = useState(false); // 보내는 동안 버튼을 막는다 (두 번 누름)
  const sendVote = (id: string, v: 1 | -1, extra: { reason?: string; q?: string } = {}) => {
    setVoting(true);
    api
      .signal({ kind: "vote", answer_id: id, vote: v, ...extra })
      .then(
        () => setVoteMsg(v === 1 ? "고맙습니다" : "보냈습니다"),
        (e) => setVoteMsg(e instanceof Error ? e.message : String(e)),
      )
      .finally(() => setVoting(false));
  };
  // 바로 다시 검색 판단용: 마지막 결과가 나온 때·질의·그 뒤 결과를 눌렀는지
  const last = useRef<{ at: number; q: string; clicked: boolean; empty: boolean } | null>(null);
  const [busy, setBusy] = useState<"search" | "ask" | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [schema, setSchema] = useState<Schema | null>(null);
  // 스키마 오류는 검색 오류와 따로 둔다 — 검색할 때 err를 지워도 결과 표를 못 그리는 이유는 남아야 한다
  const [schemaErr, setSchemaErr] = useState<string | null>(null);

  // 결과 열은 서버 스키마의 search_columns (칸 이름은 스키마마다 다르다 — https://github.com/reddol18/docflow/issues/72)
  useEffect(() => {
    let alive = true;
    api.schema().then(
      (x) => alive && setSchema(x),
      (e) => alive && setSchemaErr(e instanceof Error ? e.message : String(e)),
    );
    return () => {
      alive = false;
    };
  }, []);
  const byName = new Map((schema?.fields ?? []).map((f) => [f.name, f]));
  const cols = (schema?.search_columns ?? []).map((n) => byName.get(n)).filter((f): f is FieldDef => !!f);
  // 문서 화면으로 가는 링크를 다는 열: ISAD(G) 제목에 이은 칸, 없으면 첫 열
  const linkCol = cols.find((f) => f.isad === "title")?.name ?? cols[0]?.name;
  const cellOf = (h: SearchHit, k: string) => h.fields?.[k] ?? "";

  const run = async (kind: "search" | "ask", query = q) => {
    if (!query.trim()) return;
    setQ(query);
    setBusy(kind);
    setErr(null);
    const prev = last.current;
    // 앞 검색이 0건이면 누를 것이 없었다 — 그 질의는 서버(/search)가 0건 신호로 이미 남겼다
    if (prev && !prev.clicked && !prev.empty && prev.q !== query.trim() && Date.now() - prev.at < REQUERY_MS) send({ kind: "requery" });
    try {
      let n: number;
      if (kind === "search") {
        const h = await api.search(query, yf, yt);
        setHits(h);
        setAnswer(null);
        n = h.length;
      } else {
        const r = await api.ask(query);
        setAnswer({ text: r.answer, sources: r.sources, warnings: r.warnings ?? [], id: r.answer_id, q: query.trim() });
        setHits(r.sources);
        n = r.sources.length;
      }
      setVote(null);
      setReason("");
      setVoteMsg(null);
      last.current = { at: Date.now(), q: query.trim(), clicked: false, empty: kind === "search" && n === 0 };
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-6">
      <Card title="문서 검색 — Qdrant 벡터 + Postgres 낱말 (RRF로 합침)">
        <div className="flex flex-wrap gap-2">
          <input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && run("search")}
            placeholder="예: 한국전력공사에 보낸 원상복구 통보"
            maxLength={Q_MAX}
            className="min-w-[320px] flex-1 rounded-md border border-slate-300 px-3 py-2"
          />
          <input value={yf} onChange={(e) => setYf(e.target.value)} placeholder="연도부터" className="w-24 rounded-md border border-slate-300 px-2" />
          <input value={yt} onChange={(e) => setYt(e.target.value)} placeholder="연도까지" className="w-24 rounded-md border border-slate-300 px-2" />
          <button onClick={() => run("search")} disabled={!!busy} className="rounded-md bg-slate-900 px-4 py-2 text-sm text-white">
            {busy === "search" ? "찾는 중…" : "검색"}
          </button>
          <button onClick={() => run("ask")} disabled={!!busy} className="rounded-md bg-blue-600 px-4 py-2 text-sm text-white">
            {busy === "ask" ? "답하는 중…" : "질문하기 (GPT)"}
          </button>
        </div>
        <div className="mt-2 flex flex-wrap gap-2 text-xs">
          {EXAMPLES.map((x) => (
            <button key={x} onClick={() => run("search", x)} className="rounded-full bg-slate-100 px-2.5 py-1 text-slate-600 hover:bg-slate-200">
              {x}
            </button>
          ))}
        </div>
        {err && <p className="mt-2 text-sm text-rose-600">{err}</p>}
        {schemaErr && <p className="mt-2 text-sm text-rose-600">색인 칸 목록(스키마)을 못 불러옴: {schemaErr}</p>}
      </Card>

      {answer && (
        <Card title="답변 (검색 상위 5건만 근거로)">
          <p className="whitespace-pre-wrap text-sm leading-relaxed">{answer.text}</p>
          {/* 서버가 답에서 지운 근거 없는 인용 등 (https://github.com/reddol18/docflow/issues/27) */}
          {answer.warnings.map((w) => (
            <p key={w} className="mt-2 text-xs text-amber-700">
              주의: {w}
            </p>
          ))}
          {/* 👍/👎 + 이유 (https://github.com/reddol18/docflow/issues/23) — 이유는 민감으로 다룬다: 서버 DB에만, 로그·추적·내보내기에 없음 */}
          {answer.id && (
            <div className="mt-3 border-t border-slate-100 pt-3 text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-xs text-slate-500">이 답이 도움이 됐나요?</span>
                {([1, -1] as const).map((v) => (
                  <button
                    key={v}
                    onClick={() => {
                      setVote(v);
                      setVoteMsg(null);
                      if (v === 1 && answer.id) {
                        setReason("");
                        sendVote(answer.id, 1);
                      }
                    }}
                    disabled={voting}
                    aria-pressed={vote === v}
                    className={`rounded-md border px-2.5 py-1 ${vote === v ? "border-slate-900 bg-slate-900 text-white" : "border-slate-300"}`}
                  >
                    {v === 1 ? "👍 도움됨" : "👎 아님"}
                  </button>
                ))}
                {voteMsg && <span className="text-xs text-slate-500">{voteMsg}</span>}
              </div>
              {vote === -1 && (
                <div className="mt-2 flex flex-wrap gap-2">
                  <input
                    value={reason}
                    onChange={(e) => setReason(e.target.value)}
                    maxLength={REASON_MAX}
                    placeholder="무엇이 틀렸나요? (선택, 200자 — 이름 등 개인정보는 쓰지 마세요)"
                    className="min-w-[280px] flex-1 rounded-md border border-slate-300 px-2 py-1"
                  />
                  <button
                    onClick={() => answer.id && sendVote(answer.id, -1, { reason: reason.trim() || undefined, q: answer.q })}
                    disabled={voting}
                    className="rounded-md bg-slate-900 px-3 py-1 text-white"
                  >
                    보내기
                  </button>
                </div>
              )}
            </div>
          )}
        </Card>
      )}

      {/* /search는 관련 문서가 없다고 보면 빈 목록을 준다 — 없는 문서번호, 질의 연도의 문서 없음, 유사도 하한 밑
          (https://github.com/reddol18/docflow/issues/61) */}
      {hits && hits.length === 0 && !answer && (
        <Card title="결과 0건">
          <p className="text-sm text-slate-600">관련 문서 없음 — 검색어와 맞는 문서를 찾지 못했습니다. 문서번호·연도·낱말을 바꿔 다시 찾아 보세요.</p>
        </Card>
      )}

      {hits && hits.length > 0 && !cols.length && (
        <Card title={`결과 ${hits.length}건`}>
          <p className="text-sm text-slate-500">
            {schemaErr
              ? "색인 칸 목록(스키마)을 못 불러와 결과 표를 그리지 않습니다. 새로 고쳐 다시 시도하세요."
              : schema
                ? "스키마에 검색 결과 열(search.columns)이 없어 결과 표를 그리지 않습니다."
                : "색인 칸 목록을 불러오는 중…"}
          </p>
        </Card>
      )}

      {hits && hits.length > 0 && cols.length > 0 && (
        <Card title={`결과 ${hits.length}건`}>
          <table className="w-full text-sm">
            <thead className="text-left text-xs text-slate-500">
              <tr>
                <th className="py-1.5 pr-3 font-medium">순위 (벡터/낱말)</th>
                {cols.map((c) => (
                  <th key={c.name} className="py-1.5 pr-3 font-medium">
                    {c.label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {hits.map((h, i) => (
                // 문서 키는 철 + 쪽 이름 — 다른 철에 같은 쪽 이름이 있을 수 있다 (https://github.com/reddol18/docflow/issues/50)
                <tr key={`${h.vol}/${h.doc_id}`} className="border-t border-slate-50 align-top">
                  <td className="py-2 pr-3 text-xs tabular-nums text-slate-500">
                    {i + 1} ({h.vector_rank ?? "–"}/{h.keyword_rank ?? "–"})
                  </td>
                  {cols.map((c) =>
                    c.name === linkCol ? (
                      <td key={c.name} className="py-2 pr-3">
                        <Link
                          href={`/volumes/${encodeURIComponent(h.vol)}/documents`}
                          onClick={() => {
                            // 근거·결과 문서 클릭 신호 (답에서 연 것이면 답 id도) — https://github.com/reddol18/docflow/issues/23
                            if (last.current) last.current.clicked = true;
                            send({ kind: "click", vol: h.vol, doc_id: h.doc_id, rank: i + 1, ...(answer?.id ? { answer_id: answer.id } : {}) });
                          }}
                          className="text-blue-700 hover:underline"
                        >
                          {cellOf(h, c.name) || "(빈 값)"}
                        </Link>
                        <div className="font-mono text-[11px] text-slate-400">
                          {h.vol} / {h.doc_id}
                        </div>
                      </td>
                    ) : (
                      <td key={c.name} className="py-2 pr-3 text-slate-700">
                        {cellOf(h, c.name)}
                      </td>
                    ),
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      )}
    </div>
  );
}
