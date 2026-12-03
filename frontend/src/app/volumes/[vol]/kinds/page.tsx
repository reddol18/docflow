"use client";

// 문건 종류별 목록 (https://github.com/reddol18/docflow/issues/90): 목록마다 번호·목록 칸, 순서 바꾸기(위·아래), 제외(예외 사유 필수),
// 미분류 건, 면수 대조. 순서·제외는 스키마의 순서 칸·예외 사유 칸을 보통 칸 고치기(PATCH /documents)로 적는다 —
// 수정 이력·감사 로그·단계 규칙이 그대로 걸린다. 종류 확정·변경은 결과·수정 탭의 종류 칸에서
import Link from "next/link";
import { use, useEffect, useState } from "react";
import { api, can, kindsXlsx, type KindsView } from "@/lib/api";
import { errMsg, useSchemaWorkflow } from "@/lib/docEditing";
import { useMe } from "@/lib/useMe";
import { usePoll } from "@/lib/usePoll";
import { Card, ErrorNote, StageBadge, VolumeTabs } from "@/components/ui";

export default function KindsPage({ params }: { params: Promise<{ vol: string }> }) {
  const vol = decodeURIComponent(use(params).vol);
  const { data: s } = usePoll(() => api.volume(vol), 5000, [vol]);
  const { schema, error: metaError } = useSchemaWorkflow();
  const me = useMe();
  const editor = can(me, "reviewer");
  const admin = can(me, "admin");
  const [view, setView] = useState<KindsView | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [reasons, setReasons] = useState<Record<string, string>>({});
  const k = schema?.kinds;

  useEffect(() => {
    if (!k) return;
    let alive = true;
    api
      .kinds(vol)
      .then((v) => {
        if (!alive) return;
        setView(v);
        setError(null);
      })
      .catch((e) => alive && setError(errMsg(e)));
    return () => {
      alive = false;
    };
  }, [vol, k, s?.stage, tick]);

  const done = s?.stage === "done";
  const canEdit = editor && done;

  const save = async (steps: { doc: string; field: string; value: string }[], msg: string) => {
    setBusy(true);
    setNote(null);
    try {
      for (const x of steps) await api.editDocument(vol, x.doc, { [x.field]: x.value });
      setNote(msg);
      return true;
    } catch (e) {
      setNote(`실패: ${errMsg(e)}`);
      return false;
    } finally {
      setBusy(false);
      setTick((n) => n + 1);
    }
  };

  // 위·아래: 이웃 건과 자리를 바꿔 두 건의 순서 칸에 새 번호를 적는다
  const move = (rows: KindsView["lists"][number]["rows"], i: number, by: -1 | 1) => {
    if (!k?.order_field) return;
    const a = rows[i];
    const b = rows[i + by];
    if (!b) return;
    void save(
      [
        { doc: a.doc_id, field: k.order_field, value: String(b.no) },
        { doc: b.doc_id, field: k.order_field, value: String(a.no) },
      ],
      `${a.doc_id} ↔ ${b.doc_id} 순서 바꿈`,
    );
  };

  const exclude = (docId: string) => {
    const r = (reasons[docId] ?? "").trim();
    if (!k?.exclude_field || !r) return;
    // 실패하면 적은 사유를 그대로 둔다 (다시 누를 수 있게)
    void save([{ doc: docId, field: k.exclude_field, value: r }], `${docId} 목록에서 제외`).then(
      (ok) => ok && setReasons((p) => ({ ...p, [docId]: "" })),
    );
  };

  const r = view?.reconcile;
  return (
    <div className="space-y-4">
      <ErrorNote error={error ?? metaError} />
      <div className="flex flex-wrap items-center gap-3">
        <Link href="/" className="text-sm text-slate-500 hover:text-slate-800">
          ← 대시보드
        </Link>
        <h1 className="font-mono text-lg font-semibold">{vol}</h1>
        {s && <StageBadge stage={s.stage} />}
        {admin && k && done && (
          <a href={kindsXlsx(vol)} className="ml-auto rounded-md bg-slate-900 px-4 py-2 text-sm font-medium text-white">
            종류별 목록 엑셀 받기
          </a>
        )}
      </div>
      <VolumeTabs vol={vol} active="kinds" />
      {schema && !k && <div className="text-sm text-slate-500">이 색인 스키마에는 문건 종류(kinds)가 없습니다.</div>}
      {k && !done && s && (
        <div className="rounded-lg border border-amber-200 bg-amber-50 px-4 py-2 text-sm text-amber-900">
          색인이 끝난 뒤에 순서·제외를 바꿀 수 있습니다. 종류 확정은 결과·수정 탭의 종류 칸에서 합니다.
        </div>
      )}
      {note && <div className="rounded-lg bg-slate-100 px-4 py-2 text-sm">{note}</div>}

      {r && (
        <Card title="면수 대조">
          <div className={`mb-2 text-sm font-semibold ${r.match ? "text-emerald-700" : "text-rose-700"}`}>
            {r.match ? "일치" : "불일치"} — 합계 {r.total}면 / 철 장수 {r.volume_pages}장
            {r.diff !== 0 && ` (차이 ${r.diff > 0 ? "+" : ""}${r.diff})`}
          </div>
          <div className="grid grid-cols-2 gap-x-6 gap-y-1 text-sm text-slate-600 sm:grid-cols-3">
            <span>목록 면수 {r.listed_pages}</span>
            <span>제외 면수 {r.excluded_pages}</span>
            <span>목록 없는 종류 {r.unlisted_pages}</span>
            <span>미분류 {r.unclassified_pages}</span>
            {r.orphan_pages > 0 && <span className="text-rose-700">어느 건에도 안 붙은 쪽 {r.orphan_pages}</span>}
            {r.bad_pages.length > 0 && <span className="text-rose-700">면수 칸이 정수가 아닌 건 {r.bad_pages.join(", ")}</span>}
          </div>
        </Card>
      )}

      {view?.lists.map((l) => (
        <Card key={l.kind} title={`${l.title} (${l.kind} ${l.rows.length}건)`}>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b text-left text-xs text-slate-500">
                  {l.columns.map((c) => (
                    <th key={c} className="px-2 py-1 font-medium">
                      {c}
                    </th>
                  ))}
                  <th className="px-2 py-1 font-medium">문서</th>
                  {canEdit && <th className="px-2 py-1 font-medium">순서 · 제외</th>}
                </tr>
              </thead>
              <tbody>
                {l.rows.map((row, i) => (
                  <tr key={row.doc_id} className="border-b last:border-0">
                    {row.cells.map((c, j) => (
                      <td key={j} className="px-2 py-1">
                        {c === "" ? <span className="text-slate-300">–</span> : String(c)}
                      </td>
                    ))}
                    <td className="px-2 py-1 font-mono text-xs">
                      <Link href={`/volumes/${encodeURIComponent(vol)}/documents`} className="hover:underline">
                        {row.doc_id}
                      </Link>
                    </td>
                    {canEdit && (
                      <td className="px-2 py-1">
                        <div className="flex flex-wrap items-center gap-1">
                          {k?.order_field && (
                            <>
                              <button
                                disabled={busy || i === 0}
                                onClick={() => move(l.rows, i, -1)}
                                className="rounded border px-1.5 disabled:opacity-30"
                                aria-label="위로"
                              >
                                ↑
                              </button>
                              <button
                                disabled={busy || i === l.rows.length - 1}
                                onClick={() => move(l.rows, i, 1)}
                                className="rounded border px-1.5 disabled:opacity-30"
                                aria-label="아래로"
                              >
                                ↓
                              </button>
                            </>
                          )}
                          {k?.exclude_field && (
                            <>
                              <input
                                value={reasons[row.doc_id] ?? ""}
                                onChange={(e) => setReasons((p) => ({ ...p, [row.doc_id]: e.target.value }))}
                                maxLength={500}
                                placeholder="예외 사유 (필수)"
                                className="w-36 rounded border border-slate-300 px-2 py-0.5 text-xs"
                              />
                              <button
                                disabled={busy || !(reasons[row.doc_id] ?? "").trim()}
                                onClick={() => exclude(row.doc_id)}
                                className="rounded bg-rose-600 px-2 py-0.5 text-xs text-white disabled:opacity-30"
                              >
                                제외
                              </button>
                            </>
                          )}
                        </div>
                      </td>
                    )}
                  </tr>
                ))}
                {!l.rows.length && (
                  <tr>
                    <td colSpan={l.columns.length + 2} className="py-4 text-center text-slate-400">
                      없음
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </Card>
      ))}

      {view && view.excluded.length > 0 && (
        <Card title={`제외 목록 (${view.excluded.length}건)`}>
          <ul className="space-y-1 text-sm">
            {view.excluded.map((x) => (
              <li key={x.doc_id} className="flex flex-wrap items-center gap-2">
                <span className="font-mono text-xs">{x.doc_id}</span>
                <span className="text-slate-500">
                  {x.kind} · {x.pages ?? "?"}면
                </span>
                <span>사유: {x.reason}</span>
                {canEdit && k?.exclude_field && (
                  <button
                    disabled={busy}
                    onClick={() => void save([{ doc: x.doc_id, field: k.exclude_field!, value: "" }], `${x.doc_id} 목록에 되돌림`)}
                    className="rounded border px-2 py-0.5 text-xs disabled:opacity-30"
                  >
                    목록에 되돌리기
                  </button>
                )}
              </li>
            ))}
          </ul>
        </Card>
      )}

      {view && view.unclassified.length > 0 && (
        <Card title={`종류 없는 건 (${view.unclassified.length}건)`}>
          <div className="text-sm text-slate-600">
            결과·수정 탭에서 종류를 고르면 목록에 들어갑니다:{" "}
            {view.unclassified.map((u) => (
              <span key={u.doc_id} className="mr-2 font-mono text-xs">
                {u.doc_id}
                {u.value && ` (${u.value})`}
              </span>
            ))}
          </div>
        </Card>
      )}
    </div>
  );
}
