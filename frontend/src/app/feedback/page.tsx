"use client";

import { useCallback, useEffect, useState } from "react";
import { api, can, feedbackExport, type FeedbackCandidate } from "@/lib/api";
import { useMe } from "@/lib/useMe";
import { Card, ErrorNote } from "@/components/ui";

const Q_MAX = 200; // 서버(`app/main.py`의 Q_MAX)와 같게
const STATE = { pending: "확인 전", confirmed: "확인함", rejected: "거절" } as const;

// 사전 평가 되먹임 (https://github.com/reddol18/docflow/issues/23 조건 6): 고친 검색 칸 값·👎 질문을 관리자가 하나씩 확인한다.
// 확인한 것만 사전 평가 질의 세트(https://github.com/reddol18/docflow/issues/20 형식)로 내보낸다 — 고객 환경 안에서만 쓴다
export default function FeedbackPage() {
  const me = useMe();
  const admin = can(me, "admin");
  const [rows, setRows] = useState<FeedbackCandidate[] | null>(null);
  const [labels, setLabels] = useState<Record<string, string>>({});
  const [err, setErr] = useState<string | null>(null);
  const fail = useCallback((e: unknown) => setErr(e instanceof Error ? e.message : String(e)), []);

  const load = useCallback(() => {
    api.feedbackCandidates().then((r) => {
      setErr(null);
      setRows(r.candidates);
      setLabels(r.labels);
    }, fail);
  }, [fail]);
  useEffect(() => {
    if (admin) load();
  }, [admin, load]);

  if (me && !admin) return <p className="text-sm text-slate-500">관리자만 볼 수 있습니다.</p>;
  return (
    <div className="space-y-6">
      <ErrorNote error={err} />
      <div className="flex flex-wrap items-end gap-3">
        <h1 className="text-lg font-semibold">사전 평가 후보 확인</h1>
        <a href={feedbackExport()} className="ml-auto rounded-md bg-slate-900 px-3 py-1.5 text-sm font-medium text-white">
          확인한 것 내려받기 (jsonl)
        </a>
      </div>
      <p className="text-xs text-slate-500">
        후보 = 사람이 고친 검색 칸 값(그 문서를 찾는 질의) + 👎 받은 질문. 질의에 이름 같은 개인정보가 있으면 지우고 확인하세요. 👎 질문은 정답
        문서(doc_id)를 넣으면 그 문서를 찾는 질의, 비우면 &apos;답 없음&apos; 질의가 됩니다. 내려받은 파일은 이 환경 안의 사전 평가에만 씁니다.
      </p>
      <Card title={`후보 ${rows?.length ?? ""}건`}>
        <div className="space-y-3">
          {(rows ?? []).map((c) => (
            <Row key={`${c.src}/${c.ref}`} c={c} label={c.field ? (labels[c.field] ?? c.field) : "👎 질문"} onDone={load} onError={fail} />
          ))}
          {rows && !rows.length && <p className="py-6 text-center text-sm text-slate-400">후보 없음</p>}
          {!rows && <p className="py-6 text-center text-sm text-slate-400">불러오는 중…</p>}
        </div>
      </Card>
    </div>
  );
}

function Row({ c, label, onDone, onError }: { c: FeedbackCandidate; label: string; onDone: () => void; onError: (e: unknown) => void }) {
  const [q, setQ] = useState(c.confirmed_q ?? c.q);
  const [rel, setRel] = useState((c.confirmed_relevant ?? c.relevant).join(", "));
  const [busy, setBusy] = useState(false);
  const decide = (action: "confirm" | "reject") => {
    setBusy(true);
    const relevant = rel
      .split(",")
      .map((x) => x.trim())
      .filter(Boolean);
    api
      .feedbackDecide({ src: c.src, ref: c.ref, action, ...(action === "confirm" ? { q, relevant } : {}) })
      .then(onDone, onError)
      .finally(() => setBusy(false));
  };
  return (
    <div className="rounded-md border border-slate-200 p-3 text-sm">
      <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
        <span className="rounded bg-slate-100 px-1.5 py-0.5">{label}</span>
        {c.vol && <span className="font-mono">{c.vol}</span>}
        <span>{c.ts.slice(0, 16).replace("T", " ")}</span>
        <span className={c.state === "confirmed" ? "text-emerald-700" : c.state === "rejected" ? "text-rose-600" : ""}>{STATE[c.state]}</span>
      </div>
      {c.reason && <p className="mt-1 text-xs text-slate-600">👎 이유: {c.reason}</p>}
      <div className="mt-2 flex flex-wrap gap-2">
        <input
          value={q}
          onChange={(e) => setQ(e.target.value)}
          maxLength={Q_MAX}
          aria-label="질의"
          className="min-w-[260px] flex-1 rounded-md border border-slate-300 px-2 py-1"
        />
        <input
          value={rel}
          onChange={(e) => setRel(e.target.value)}
          placeholder="정답 doc_id (쉼표로)"
          aria-label="정답 문서"
          className="w-56 rounded-md border border-slate-300 px-2 py-1 font-mono text-xs"
        />
        <button disabled={busy} onClick={() => decide("confirm")} className="rounded-md bg-emerald-600 px-3 py-1 text-white">
          확인
        </button>
        <button disabled={busy} onClick={() => decide("reject")} className="rounded-md border border-slate-300 px-3 py-1">
          거절
        </button>
      </div>
    </div>
  );
}
