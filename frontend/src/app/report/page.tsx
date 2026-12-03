"use client";

import Link from "next/link";
import { useState } from "react";
import { api, can, reportCsv, type DailyRow, type FieldCell, type FieldQuality, type JudgeSummary, type SignalCounts } from "@/lib/api";
import { useMe } from "@/lib/useMe";
import { usePoll } from "@/lib/usePoll";
import { Card, ErrorNote, Progress, StageBadge, Stat, usd } from "@/components/ui";

const pct = (n: number | null | undefined) => (n == null ? "–" : `${Math.round(n * 100)}%`);
const num = (n: number | null | undefined) => (n == null || n === 0 ? "–" : n.toLocaleString());

const DAILY: { key: keyof DailyRow; label: string; fmt?: (r: DailyRow) => string }[] = [
  { key: "pages_ocr", label: "OCR 면" },
  { key: "docs_extracted", label: "추출 건" },
  { key: "docs_indexed", label: "색인 건" },
  { key: "docs_flagged", label: "검토 표시 건" },
  { key: "flag_rate", label: "표시 비율", fmt: (r) => pct(r.flag_rate) },
  { key: "docs_reviewed", label: "검토 건" },
  { key: "cells_reviewed", label: "표시된 칸" },
  { key: "cells_fixed", label: "고친 칸" },
  { key: "fix_rate", label: "수정률", fmt: (r) => pct(r.fix_rate) },
  { key: "cells_edited", label: "완료 뒤 고침" },
  { key: "review_sec_median", label: "건당 검토(초)", fmt: (r) => (r.review_sec_median == null ? "–" : String(r.review_sec_median)) },
  { key: "review_min_total", label: "검토(분)" },
  { key: "usd", label: "비용", fmt: (r) => (r.usd ? usd(r.usd) : "–") },
];

const REASON: Record<string, string> = { below_baseline: "기준 아래", drop: "지난주보다 크게 떨어짐" };
const reasonText = (s: string) =>
  s
    .split(",")
    .map((x) => REASON[x] ?? x)
    .join(", ");
const cell = (c: FieldCell | undefined) => (c && c.fixed ? `${pct(c.error_rate)} (${c.fixed}) · ${pct(c.silent_rate)}` : "–");

// 칸별 운영 오류율·표시 없이 고쳐진 비율 — 기관·연도별 (https://github.com/reddol18/docflow/issues/23 조건 3)
function QualityCard({ q, labels }: { q: FieldQuality; labels: Record<string, string> }) {
  const cols = ["_any", ...q.fields];
  const name = (f: string) => (f === "_any" ? "칸 하나라도" : (labels[f] ?? f));
  return (
    <Card title="칸별 운영 오류율 (기관·연도)">
      <div className="overflow-x-auto">
        <table className="w-full text-sm tabular-nums">
          <thead className="text-left text-xs text-slate-500">
            <tr className="border-b border-slate-100">
              <th className="py-2 pr-4 font-medium">기관</th>
              <th className="py-2 pr-4 font-medium">연도</th>
              <th className="py-2 pr-4 text-right font-medium">문서</th>
              {cols.map((f) => (
                <th key={f} className="py-2 pr-3 text-right font-medium whitespace-nowrap">
                  {name(f)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {q.rows.map((x) => (
              <tr key={`${x.agency}/${x.year}`} className="border-b border-slate-50 last:border-0">
                <td className="py-2 pr-4 font-mono text-xs">{x.agency}</td>
                <td className="py-2 pr-4">{x.year ?? "–"}</td>
                <td className="py-2 pr-4 text-right">{num(x.docs)}</td>
                {cols.map((f) => (
                  <td key={f} className="py-2 pr-3 text-right whitespace-nowrap">
                    {cell(x.fields[f])}
                  </td>
                ))}
              </tr>
            ))}
            {q.rows.length > 0 && (
              <tr className="border-t border-slate-200 font-medium">
                <td className="py-2 pr-4" colSpan={2}>
                  전체
                </td>
                <td className="py-2 pr-4 text-right">{num(q.total.docs)}</td>
                {cols.map((f) => (
                  <td key={f} className="py-2 pr-3 text-right whitespace-nowrap">
                    {cell(q.total.fields[f])}
                  </td>
                ))}
              </tr>
            )}
            {!q.rows.length && (
              <tr>
                <td colSpan={cols.length + 3} className="py-8 text-center text-slate-400">
                  기간 안에 만든 문서 없음
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      <p className="mt-3 text-xs text-slate-400">
        칸마다 &quot;오류율 (고쳐진 문서 수) · 표시 없이 고쳐진 비율&quot;. 오류율 = 사람이 그 칸을 고친 문서 / 기간 안에 만든 문서 (검토·완료 뒤
        수정 모두, 같은 문서는 한 번). 표시 없이 고쳐진 비율 = 고칠 때 검토 표시가 없던 칸을 고친 문서 / 문서 — 표시가 놓친 오류.
        기관은 철 이름 규칙(납품 양식), 연도는 문서 날짜.
      </p>
    </Card>
  );
}

// 표본 심판 주간 지표·검색 신호 수 (https://github.com/reddol18/docflow/issues/23 조건 4·5)
function JudgeCard({ j, signals, admin }: { j: JudgeSummary; signals?: SignalCounts; admin: boolean }) {
  const STATUS = { few: "표본 부족", ok: "정상", alert: "경고" } as const;
  return (
    <Card title="운영 평가 — 답변 근거 충실도 표본 심판·검색 신호">
      <p className="text-xs text-slate-500">
        {j.on
          ? `답의 ${(j.rate * 100).toFixed(1)}%를 로컬 심판 모델로 채점 (워커 설정, 없으면 최근 14일 실제 뽑힌 몫) (지시문 ${j.version}). 경고: 주간 평균 < ${j.baseline} 또는 지난주보다 ${Math.round(j.drop * 100)}%p 넘게 하락. ${j.min_samples}건 미만 주는 판정하지 않음.`
          : "표본 심판 꺼짐 (JUDGE_BASE_URL·JUDGE_MODEL 없음) — 예전 점수만 보입니다."}
      </p>
      <div className="mt-2 overflow-x-auto">
        <table className="w-full text-sm tabular-nums">
          <thead className="text-left text-xs text-slate-500">
            <tr className="border-b border-slate-100">
              <th className="py-2 pr-4 font-medium">주 (월요일)</th>
              <th className="py-2 pr-4 text-right font-medium">표본</th>
              <th className="py-2 pr-4 text-right font-medium">평균</th>
              <th className="py-2 font-medium">판정</th>
            </tr>
          </thead>
          <tbody>
            {j.weeks.map((w) => (
              <tr key={w.week} className="border-b border-slate-50 last:border-0">
                <td className="py-2 pr-4 font-mono text-xs">
                  {w.week}
                  {w.partial && <span className="ml-1 font-sans text-slate-400">(진행 중)</span>}
                </td>
                <td className="py-2 pr-4 text-right">{w.n}</td>
                <td className="py-2 pr-4 text-right">{w.mean.toFixed(2)}</td>
                <td className={`py-2 ${w.status === "alert" ? "text-amber-700" : "text-slate-500"}`}>
                  {STATUS[w.status]}
                  {w.reasons.length > 0 && ` (${w.reasons.map((x) => REASON[x]).join(", ")})`}
                </td>
              </tr>
            ))}
            {!j.weeks.length && (
              <tr>
                <td colSpan={4} className="py-6 text-center text-slate-400">
                  채점 기록 없음
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      {signals && (
        <p className="mt-3 text-sm text-slate-600">
          기간 안 신호: 👍 {signals.vote_up} · 👎 {signals.vote_down} · 근거 클릭 {signals.click} · 결과 0건 {signals.zero} · 바로 다시 검색{" "}
          {signals.requery}
          {admin && (
            <Link href="/feedback" className="ml-3 text-blue-700 hover:underline">
              사전 평가 후보 확인 →
            </Link>
          )}
        </p>
      )}
    </Card>
  );
}

export default function ReportPage() {
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const { data: r, error } = usePoll(() => api.report(from || undefined, to || undefined), 15000, [from, to]);
  const t = r?.volume.total;
  const rt = r?.review_time.review;
  const days = r ? [...r.daily].reverse() : [];
  const sum = (k: keyof DailyRow) => days.reduce((s, d) => s + (Number(d[k]) || 0), 0);
  const cellsReviewed = sum("cells_reviewed");
  const me = useMe();
  const alerts = r?.judge?.alerts ?? [];

  return (
    <div className="space-y-6">
      <ErrorNote error={error} />
      {/* 표본 심판 주간 경보 (https://github.com/reddol18/docflow/issues/23) — 밖으로 알리지 않고 이 화면·감사 로그·앱 로그에만 */}
      {alerts.length > 0 && (
        <div role="alert" className="rounded-md border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          <b>답변 근거 충실도 경고</b> —{" "}
          {alerts.map((a) => `${a.week} 주 평균 ${a.mean.toFixed(2)} (${a.n}건, ${reasonText(a.reason)})`).join(" · ")}
        </div>
      )}
      <div className="flex flex-wrap items-end gap-3">
        <h1 className="text-lg font-semibold">공정·품질 리포트</h1>
        <label className="ml-auto text-xs text-slate-500">
          시작
          <input type="date" value={from} onChange={(e) => setFrom(e.target.value)} className="ml-1 rounded border px-2 py-1 text-sm" />
        </label>
        <label className="text-xs text-slate-500">
          끝
          <input type="date" value={to} onChange={(e) => setTo(e.target.value)} className="ml-1 rounded border px-2 py-1 text-sm" />
        </label>
        <a href={reportCsv(from || undefined, to || undefined)} className="rounded-md bg-slate-900 px-3 py-1.5 text-sm font-medium text-white">
          CSV 내려받기
        </a>
      </div>

      <div className="grid grid-cols-2 gap-4 md:grid-cols-5">
        <Stat label="철 (완료 / 전체)" value={t ? `${t.volumes_done} / ${t.volumes}` : "–"} />
        <Stat label="면 (OCR 끝 / 올림)" value={t ? `${t.pages_ocr} / ${t.pages}` : "–"} sub={t ? `남은 면 ${t.pages_left}` : undefined} />
        <Stat label="건 (색인 끝 / 추출)" value={t ? `${t.docs_indexed} / ${t.docs}` : "–"} sub={t ? `남은 건 ${t.docs_left}` : undefined} />
        <Stat
          label="검토 수정률 (기간)"
          value={cellsReviewed ? pct(sum("cells_fixed") / cellsReviewed) : "–"}
          sub={cellsReviewed ? `표시된 칸 ${cellsReviewed} 중 고친 칸 ${sum("cells_fixed")}` : "검토 제출 기록 없음"}
        />
        <Stat
          label="건당 검토 시간 (중앙값)"
          value={rt ? `${rt.median_sec}초` : "–"}
          sub={rt ? `${rt.docs}건 · 합계 ${rt.total_min}분 · 자리 비움 제외` : "검토 화면에서 잰 기록 없음"}
        />
      </div>

      <Card title={`날짜별 (${r?.day_from ?? ""} ~ ${r?.day_to ?? ""})`}>
        <div className="overflow-x-auto">
          <table className="w-full text-sm tabular-nums">
            <thead className="text-left text-xs text-slate-500">
              <tr className="border-b border-slate-100">
                <th className="py-2 pr-4 font-medium">날짜</th>
                {DAILY.map((c) => (
                  <th key={c.key} className="py-2 pr-3 text-right font-medium whitespace-nowrap">
                    {c.label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {days.map((d) => (
                <tr key={d.day} className="border-b border-slate-50 last:border-0">
                  <td className="py-2 pr-4 font-mono text-xs">{d.day}</td>
                  {DAILY.map((c) => (
                    <td key={c.key} className="py-2 pr-3 text-right">
                      {c.fmt ? c.fmt(d) : num(d[c.key] as number)}
                    </td>
                  ))}
                </tr>
              ))}
              {!days.length && (
                <tr>
                  <td colSpan={DAILY.length + 1} className="py-8 text-center text-slate-400">
                    {r ? "기록 없음" : "불러오는 중…"}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
        <p className="mt-3 text-xs text-slate-400">
          표시 비율 = 그날 색인된 문서 중 검토 표시된 문서. 수정률 = 검토 제출 때 고친 칸 / 검토 표시된 칸 (표시 안 된 칸의
          오류는 빠진다). 검사(2인 검증) 단계가 생기면 검사 오류율로 바꾼다. 검토 시간은 검토 제출·문서 저장으로 확정한 것만 센다.
          날짜는 KST.
        </p>
      </Card>

      {r?.quality && <QualityCard q={r.quality} labels={r.labels ?? {}} />}
      {r?.judge && <JudgeCard j={r.judge} signals={r.signals} admin={can(me, "admin")} />}

      <Card title="철별 물량">
        <div className="overflow-x-auto">
          <table className="w-full text-sm tabular-nums">
            <thead className="text-left text-xs text-slate-500">
              <tr className="border-b border-slate-100">
                <th className="py-2 pr-4 font-medium">철</th>
                <th className="py-2 pr-4 font-medium">상태</th>
                <th className="w-48 py-2 pr-4 font-medium">OCR 면</th>
                <th className="py-2 pr-4 text-right font-medium">건</th>
                <th className="py-2 pr-4 text-right font-medium">검토 표시</th>
                <th className="py-2 text-right font-medium">색인</th>
              </tr>
            </thead>
            <tbody>
              {(r?.volume.volumes ?? []).map((v) => (
                <tr key={v.vol} className="border-b border-slate-50 last:border-0">
                  <td className="py-2 pr-4 font-mono text-xs">{v.vol}</td>
                  <td className="py-2 pr-4">
                    <StageBadge stage={v.stage} />
                  </td>
                  <td className="py-2 pr-4">
                    <div className="flex items-center gap-2">
                      <Progress value={v.pages_ocr} max={v.pages} tone={v.pages_ocr === v.pages ? "emerald" : "blue"} />
                      <span className="text-xs whitespace-nowrap text-slate-500">
                        {v.pages_ocr}/{v.pages}
                      </span>
                    </div>
                  </td>
                  <td className="py-2 pr-4 text-right">{num(v.docs)}</td>
                  <td className="py-2 pr-4 text-right">
                    {v.docs ? `${v.docs_flagged} (${Math.round((v.docs_flagged / v.docs) * 100)}%)` : "–"}
                  </td>
                  <td className="py-2 text-right">{num(v.docs_indexed)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
}
