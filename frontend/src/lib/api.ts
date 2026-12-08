// docflow API 타입과 호출. 모든 요청은 /api/* (next.config.ts rewrites → docflow).

// budget: 비용 한도로 멈춤 (https://github.com/reddol18/docflow/issues/7) — 오류가 아니다. stopped처럼 /resume으로 이어 간다
export type Stage = "new" | "queued" | "running" | "review" | "done" | "stopped" | "budget";

// 오늘 예산 (KST). index = 색인·수정, query = 검색·질문 — 따로 센다. used 정산액, held 부르는 중인 호출의 예약
export type Budget = { used: number; held: number; limit: number };

export type Usage = { kind: string; calls: number; tin: number; tout: number; usd: number };

export type VolumeSummary = {
  vol: string;
  stage: Stage;
  running: string | null;
  next: string[];
  waiting_review: boolean;
  pages: number;
  ocr_done: number;
  uploaded: number;
  documents: number;
  orphans: string[];
  flagged_documents: number;
  indexed: number | null;
  usage: Usage[];
  spent_today_usd: number;
  budget?: Partial<Record<"index" | "query", Budget>>;
};

// 색인 칸은 서버의 스키마(GET /schema, app/field_schemas/*.yaml)가 정한다 (https://github.com/reddol18/docflow/issues/9)
export type Fields = Record<string, string>;
export type FieldDef = {
  name: string;
  label: string;
  level: "volume" | "document";
  method: string;
  editable: boolean;
  flag_key: string; // 이 칸의 검토 표시가 붙는 키 (김해 문서번호 → serial)
  isad: string | null;
  rule: string | null; // 값을 만드는 코드 규칙 (app/graph.py RULES). 칸 이름 대신 이것으로 판단한다
  hw: string | null; // 보여 줄 잘라낸 손글씨 칸 (cropImage·Doc.hw 키). 없으면 손글씨 칸 아님
  // 보여 줄 잘라 둔 원본 줄 (cropImage 종류 — 수신·제목, https://github.com/reddol18/docflow/issues/35). 못 찾은 문서는 404
  crop?: string | null;
  // 칸 검증 규칙 (https://github.com/reddol18/docflow/issues/87). reasons = 이 칸에 붙을 수 있는 기계 검수 표시 사유 글자
  validate?: { rules: string[]; reasons: string[] } | null;
};
// 문건 종류 (https://github.com/reddol18/docflow/issues/90) — 스키마에 kinds가 있을 때만. field = 종류 칸 이름(rule kind)
export type KindDef = { name: string; description: string; list: { title: string; columns: string[] } | null };
export type KindsConfig = {
  field: string;
  confidence_min: number;
  order_field: string | null; // 목록 순서 칸 (정수)
  exclude_field: string | null; // 예외 사유 칸 — 사유가 적힌 건은 목록에서 빠진다
  pages_field: string | null;
  items: KindDef[];
};
// machine_flag_prefix: 기계 검수 표시 사유의 머리 (서버 상수, https://github.com/reddol18/docflow/issues/87)
export type Schema = {
  name: string;
  search_columns: string[];
  machine_flag_prefix?: string;
  kinds?: KindsConfig;
  fields: FieldDef[];
};
// 건의 종류 제안 (서버 app/kinds.py classify): 규칙(rule) 먼저, 없으면 LLM, 둘 다 없으면 none
export type KindGuess = { value: string; confidence: number; source: "rule" | "llm" | "none"; matched: string[] };
// GET /volumes/{vol}/kinds
export type KindRow = { no: number; doc_id: string; first_page: string; pages: number | null; order: number | null; cells: (string | number)[] };
export type KindsView = {
  vol: string;
  stage: Stage;
  lists: { kind: string; title: string; columns: string[]; rows: KindRow[] }[];
  excluded: { kind: string; doc_id: string; first_page: string; pages: number | null; reason: string }[];
  unclassified: { doc_id: string; first_page: string; pages: number | null; value: string }[];
  kinds: { name: string; list: string | null; docs: number; pages: number; excluded_docs: number; excluded_pages: number }[];
  reconcile: {
    volume_pages: number;
    listed_pages: number;
    excluded_pages: number;
    unlisted_pages: number;
    unclassified_pages: number;
    total: number;
    diff: number;
    orphan_pages: number;
    bad_pages: string[];
    match: boolean;
  };
  problems: { doc_id: string; column: string; kind: string }[];
};

export type Doc = {
  doc_id: string;
  vol: string;
  pages: string[];
  fields: Fields;
  b: Partial<Record<string, { value: string; confidence: number }>>; // LLM 추출 (스키마의 prompt 칸)
  hw: Partial<Record<string, { text: string; conf: number }>>; // 손글씨 칸 판독 (김해 규칙)
  info: {
    prefix: string;
    blank: boolean;
    conf_serial: number;
    conf_date: number;
    b_serial: string;
    b_date: string;
    recipient_fix: string;
    head_ratio: number;
    box_fail: Record<string, string>;
    kind?: KindGuess; // 스키마에 kinds가 있을 때만
  };
  flags: Partial<Record<string, string[]>>;
  reviewed?: boolean;
  edited?: boolean;
};

export type GraphEvent = {
  id: number;
  ts: string;
  node: string;
  phase: "start" | "end" | "error" | "waiting" | "budget"; // budget: 비용 한도로 멈춤 (오류 아님)
  doc_id: string | null;
  info: Record<string, unknown> | null;
};

// 검색 결과: 순위 정보 + fields(스키마의 보이는 칸 값). 칸 이름은 스키마마다 다르다 — 열은 Schema.search_columns
export type SearchHit = {
  doc_id: string;
  rrf: number;
  vector_rank: number | null;
  keyword_rank: number | null;
  vol: string;
  fields: Fields;
};

export type Timing = {
  doc_id: string;
  mode: "review" | "edit";
  active_ms: number;
  opened_at: string;
  fields_changed: number;
};

export type DailyRow = {
  day: string;
  pages_ocr: number;
  docs_extracted: number;
  docs_indexed: number;
  docs_flagged: number;
  flag_rate: number | null;
  docs_reviewed: number;
  cells_reviewed: number;
  cells_fixed: number;
  fix_rate: number | null;
  cells_edited: number;
  review_docs_timed: number;
  review_sec_median: number | null;
  review_min_total: number;
  usd: number;
};

export type Report = {
  day_from: string;
  day_to: string;
  volume: {
    total: {
      volumes: number;
      volumes_done: number;
      pages: number;
      pages_ocr: number;
      pages_left: number;
      docs: number;
      docs_flagged: number;
      docs_indexed: number;
      docs_left: number;
    };
    volumes: { vol: string; stage: Stage; pages: number; pages_ocr: number; docs: number; docs_flagged: number; docs_indexed: number }[];
  };
  daily: DailyRow[];
  review_time: Partial<Record<Timing["mode"], { docs: number; median_sec: number; mean_sec: number; total_min: number }>>;
  columns: Record<string, string>;
  // 운영 평가 (https://github.com/reddol18/docflow/issues/23). 예전 서버 응답에는 없을 수 있다
  quality?: FieldQuality;
  labels?: Record<string, string>;
  signals?: SignalCounts;
  judge?: JudgeSummary;
};

// 칸별 운영 오류율(고쳐진 문서/문서)·표시 없이 고쳐진 비율 — 기관·연도별. 칸 이름 "_any"는 칸 하나라도
export type FieldCell = { fixed: number; silent: number; error_rate: number | null; silent_rate: number | null };
export type FieldQuality = {
  fields: string[];
  rows: { agency: string; year: number | null; docs: number; fields: Record<string, FieldCell> }[];
  total: { docs: number; fields: Record<string, FieldCell> };
};
export type SignalCounts = { vote_up: number; vote_down: number; click: number; zero: number; requery: number };
export type JudgeWeek = {
  week: string;
  n: number;
  mean: number;
  status: "few" | "ok" | "alert";
  reasons: ("below_baseline" | "drop")[];
  prev_mean: number | null;
  partial?: boolean; // 아직 안 끝난 주 — 경보 행·감사는 끝난 주만
};
export type JudgeSummary = {
  on: boolean;
  rate: number;
  baseline: number;
  drop: number;
  min_samples: number;
  version: string;
  weeks: JudgeWeek[];
  alerts: { week: string; reason: string; mean: number; n: number; prev_mean: number | null }[];
};
export type FeedbackCandidate = {
  src: "edit" | "down";
  ref: string;
  ts: string;
  q: string;
  relevant: string[];
  field: string | null;
  vol: string | null;
  reason: string | null;
  state: "pending" | "confirmed" | "rejected";
  confirmed_q: string | null;
  confirmed_relevant: string[] | null;
};
export type SignalIn =
  | { kind: "vote"; answer_id: string; vote: 1 | -1; reason?: string; q?: string }
  | { kind: "click"; vol: string; doc_id: string; rank?: number; answer_id?: string }
  | { kind: "requery" };

export type Role = "viewer" | "reviewer" | "inspector" | "admin";
export type Me = { username: string; name: string; role: Role };
// oidc_origin: 등록한 콜백의 출처 — 로그인 화면은 자기 출처가 이것과 같을 때만 SSO 버튼을 보인다 (https://github.com/reddol18/docflow/issues/39)
export type AuthConfig = { modes: ("local" | "oidc")[]; off: boolean; oidc_label: string | null; oidc_origin: string | null };
export type EditRow = {
  // source·stage: 설정 흐름의 검수 단계에서 고친 칸은 source "stage:<단계>", stage "<단계>"
  ts: string; field: string; old: string | null; new: string; source: string; stage: string;
  username: string | null; name: string | null;
};

// 검토 흐름 설정 (GET /workflow, app/workflows/*.yaml — https://github.com/reddol18/docflow/issues/86)
export type WorkflowStage = {
  name: string;
  label: string;
  role: Role;
  kind: "entry" | "review";
  select: "all" | "sample";
  rate: number | null;
  reject: boolean;
  reject_to: string | null;
  submit: "manual" | "on_index" | null;
  actions: boolean; // /workflow 경로로 승인·반려하는 단계 (표본 검사 단계는 /inspection)
  // 반려하는 표본 단계만 (https://github.com/reddol18/docflow/issues/94): document 그 문서만 재작업 /
  // volume 표본 오류가 volume_at건 이상이고 반려자가 서로 다른 2명 이상이면 철 전체를 reject_to로
  sample_error?: "document" | "volume";
  volume_at?: number | null;
};
export type Workflow = {
  name: string;
  distinct_actors: boolean;
  count_unconfirmed: boolean;
  initial: string;
  stages: WorkflowStage[];
};
export type DocStage = {
  doc_id: string;
  stage: string; // 저장된 위치: 단계 이름, 확정이면 "_confirmed"
  // confirmed 확정 / excluded 표본 단계의 검사 목록 밖 — 검사 없이 넘어감(입력 경로로 고칠 수 있음) / pending 차례 기다림
  status: "pending" | "excluded" | "confirmed";
  label: string | null;
  editable: boolean; // 입력 경로(PATCH /documents)로 고칠 수 있는 위치
  round: number;
  recheck: boolean;
  confirmed: boolean;
  last_reason: string | null;
  rejected_from: string | null;
  can_approve: boolean;
  can_reject: boolean;
};
export type VolumeWorkflow = { workflow: Workflow; ready: boolean; counts: Record<string, number>; docs: DocStage[] };
// 단계 승인·반려를 이 화면에서 하는 흐름인가 (기본 흐름 — 입력은 색인으로 끝나고 검사는 표본 — 이면 화면은 지금 그대로).
// 표본 단계가 반려하면 돌아온 문서를 입력에서 다시 넘겨야 하므로 단계 화면을 쓴다 (https://github.com/reddol18/docflow/issues/94)
export const hasStageActions = (wf: Workflow | null | undefined) =>
  !!wf &&
  (wf.stages.some((s) => s.kind === "review" && (s.actions || (s.select === "sample" && s.reject))) ||
    wf.stages[0]?.submit === "manual");

// 표본 검사 (GET/POST /volumes/{vol}/inspection, POST /inspection/{vol}/{doc_id} — https://github.com/reddol18/docflow/issues/66)
export type InspectionReason = "flagged" | "sample" | "field100";
// 검사할 수 없는 까닭 (서버 main._inspect_block). null이면 검사 가능
export type InspectBlock =
  | "inspected"
  | "in_progress"
  | "role"
  | "user"
  | "submitted"
  | "entered"
  | "other_stage"
  | "stage"
  | "rejected"; // 표본 단계에서 반려돼 앞 단계에서 재작업 중 — 다시 올라오면 다시 검사
export type InspectionPlan = {
  vol: string;
  rate: number;
  fields100: string[];
  flagged: number;
  unflagged: number;
  sample: number;
  created_at: string;
};
export type InspectionDoc = {
  doc_id: string;
  reason: InspectionReason;
  inspected_at: string | null;
  inspected_by: string | null;
  fixed_fields: string[] | null; // null이면 아직 끝나지 않음 (inspected_at만 있으면 누가 차지해 검사 중)
  fields: Fields | null;
  flags: Partial<Record<string, string[]>> | null;
  check_fields: string[];
  can_inspect: boolean;
  can_reject: boolean; // 반려(사유 필수) — 흐름 설정에서 표본 단계가 reject: true이고 검사할 수 있을 때
  rejects: number; // 이 검사 목록에서 반려된 횟수
  block: InspectBlock | null;
  // 끝나지 않은 검사 차지('검사 중')를 내가 풀 수 있나 (서버 main._release_denied — https://github.com/reddol18/docflow/issues/100)
  can_release: boolean;
  // 풀 수 없는 까닭 (차지가 '검사 중'일 때만): role 역할 아님 / user 사용자 불명(관리자만) / recent 남의 차지가 아직 덜 됨
  release_denied: "role" | "user" | "recent" | null;
  releasable_at: string | null; // recent일 때 풀 수 있게 되는 시각 (서버 시계)
};
// claim_stale_min: 남의 차지를 검사자가 풀 수 있게 되는 시간(분, 서버 INSPECT_CLAIM_STALE_MIN). 관리자·본인은 바로
export type InspectionView = { plan: InspectionPlan; docs: InspectionDoc[]; claim_stale_min: number };
// 이 흐름의 표본 검사 단계 (없으면 검사 경로가 404)
export const sampleStage = (wf: Workflow | null | undefined) => wf?.stages.find((s) => s.select === "sample") ?? null;

const ROLE_ORDER: Role[] = ["viewer", "reviewer", "inspector", "admin"];
export const can = (me: Me | null | undefined, need: Role) => !!me && ROLE_ORDER.indexOf(me.role) >= ROLE_ORDER.indexOf(need);
export const ROLE_LABEL: Record<Role, string> = { viewer: "보기", reviewer: "검토", inspector: "검사", admin: "관리" };

export const loginUrl = () => {
  const here = window.location.pathname + window.location.search;
  return `/login?next=${encodeURIComponent(here)}`;
};

export class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
  ) {
    super(message);
  }
}

async function call<T>(path: string, init?: RequestInit & { noRedirect?: boolean }): Promise<T> {
  const { noRedirect, ...rest } = init ?? {};
  // X-Docflow-CSRF: 다른 사이트의 폼·스크립트는 이 헤더를 붙일 수 없다 → 서버가 쿠키 요청을 믿는 근거 (app/auth.py)
  const headers = new Headers(rest.headers);
  headers.set("X-Docflow-CSRF", "1");
  const r = await fetch(`/api${path}`, { cache: "no-store", ...rest, headers });
  if (r.status === 401 && !noRedirect && window.location.pathname !== "/login") {
    window.location.assign(loginUrl()); // 세션 만료·로그인 안 함 → 로그인 뒤 이 화면으로 돌아온다
    return new Promise<T>(() => {});
  }
  if (!r.ok) {
    let msg = `${r.status}`;
    try {
      const j = await r.json();
      // 한도·LLM 꺼짐(503)은 {code, message} 공개 문구로 온다 (app/errors.py)
      msg = typeof j.detail === "string" ? j.detail : typeof j.message === "string" ? j.message : JSON.stringify(j.detail ?? j);
    } catch {}
    throw new ApiError(msg, r.status);
  }
  return r.json() as Promise<T>;
}

const enc = encodeURIComponent;

export const api = {
  volumes: () => call<VolumeSummary[]>("/volumes"),
  volume: (vol: string) => call<VolumeSummary>(`/volumes/${enc(vol)}`),
  schema: () => call<Schema>("/schema"),
  documents: (vol: string) => call<Doc[]>(`/volumes/${enc(vol)}/documents`),
  kinds: (vol: string) => call<KindsView>(`/volumes/${enc(vol)}/kinds`),
  events: (vol: string, after: number) => call<GraphEvent[]>(`/volumes/${enc(vol)}/events?after=${after}`),
  upload: (vol: string, files: File[]) => {
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f, f.name));
    return call<{ saved: number; total: number }>(`/volumes/${enc(vol)}/pages`, { method: "POST", body: fd });
  },
  run: (vol: string, review: "human" | "auto") =>
    call<{ started: boolean }>(`/volumes/${enc(vol)}/run?review=${review}`, { method: "POST" }),
  resume: (vol: string) => call<{ resumed_at: string[] }>(`/volumes/${enc(vol)}/resume`, { method: "POST" }),
  submitReview: (vol: string, fixes: Record<string, Partial<Fields>>) =>
    call(`/review/${enc(vol)}/json`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(fixes),
    }),
  editDocument: (vol: string, docId: string, fields: Partial<Fields>) =>
    // reflagged: 기계 검수(철 안 중복)로 표시가 바뀐 다른 문서 id
    call<Doc & { reflagged?: string[] }>(`/documents/${enc(vol)}/${enc(docId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(fields),
    }),
  // 질의 글은 URL이 아니라 POST 본문으로 — 브라우저 기록·프록시·인그레스 접근 로그에 남지 않게
  // (https://github.com/reddol18/docflow/issues/131, ASVS V8.3.1). 연도는 입력 글자 그대로 — 서버가 정수로 읽고, 숫자가 아니면
  // 예전 GET처럼 422. 빈 칸이면 보내지 않는다
  search: (q: string, yearFrom?: string, yearTo?: string) =>
    call<SearchHit[]>("/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ q, year_from: yearFrom || undefined, year_to: yearTo || undefined }),
    }),
  // 질문은 대기열 워커가 답한다 (https://github.com/reddol18/docflow/issues/5): 몇 초 안에 끝나면 바로 답, 아니면 202 {id} →
  // 1초마다 GET /ask/{id} (최대 2분). 서버는 기다리는 동안 스레드를 쥐지 않게 처음 기다림을 짧게 둔다(ASK_WAIT_SECONDS)
  ask: async (q: string) => {
    // warnings: 답에서 지운 근거 없는 인용 등 (https://github.com/reddol18/docflow/issues/27). 예전 서버 응답에는 없을 수 있다
    // answer_id: 👍/👎·근거 클릭이 가리키는 답 (https://github.com/reddol18/docflow/issues/23)
    type Done = { answer: string; sources: SearchHit[]; warnings?: string[]; answer_id?: string };
    type Pending = { id: string; status: "queued" };
    let r = await call<Done | Pending>("/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ q }), // 질의는 본문으로 (https://github.com/reddol18/docflow/issues/131)
    });
    for (let i = 0; "status" in r && i < 120; i++) {
      await new Promise((ok) => setTimeout(ok, 1000));
      r = await call<Done | Pending>(`/ask/${enc(r.id)}`);
    }
    if ("status" in r) throw new ApiError("답변이 늦어지고 있습니다 — 잠시 뒤 다시 물어보세요", 504);
    return r;
  },
  timings: (vol: string, rows: Timing[]) =>
    call<{ saved: number; dropped: number }>(`/volumes/${enc(vol)}/timings`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(rows),
    }),
  report: (dayFrom?: string, dayTo?: string) => call<Report>(`/report?${reportQuery(dayFrom, dayTo)}`),
  // 검색·답변 신호 (https://github.com/reddol18/docflow/issues/23). keepalive: 근거 링크를 눌러 화면이 바뀌어도 보낸다
  signal: (body: SignalIn) =>
    call<{ id: number }>("/signals", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      keepalive: true,
    }),
  feedbackCandidates: () =>
    call<{ fields: string[]; labels: Record<string, string>; candidates: FeedbackCandidate[] }>("/feedback/candidates"),
  feedbackDecide: (body: { src: "edit" | "down"; ref: string; action: "confirm" | "reject"; q?: string; relevant?: string[] }) =>
    call<{ state: "confirmed" | "rejected"; q?: string; relevant?: string[] }>("/feedback/decide", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  edits: (vol: string, docId: string) => call<EditRow[]>(`/documents/${enc(vol)}/${enc(docId)}/edits`),
  workflow: () => call<Workflow>("/workflow"),
  volumeWorkflow: (vol: string) => call<VolumeWorkflow>(`/volumes/${enc(vol)}/workflow`),
  approveStage: (vol: string, docId: string, stage: string, fields: Partial<Fields>) =>
    call<{ to: string; round: number; fixed_fields: string[] }>(`/workflow/${enc(vol)}/${enc(docId)}/approve`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ stage, fields }),
    }),
  rejectStage: (vol: string, docId: string, stage: string, reason: string) =>
    call<{ to: string; round: number }>(`/workflow/${enc(vol)}/${enc(docId)}/reject`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ stage, reason }),
    }),
  inspection: (vol: string) => call<InspectionView>(`/volumes/${enc(vol)}/inspection`),
  // rate를 빼면 서버 기본 비율 (흐름 설정 rate 또는 INSPECT_RATE — 관리자 아니면 그 아래로 못 내린다)
  createInspection: (vol: string, body: { rate?: number; fields100: string[] }) =>
    call<{ plan: Omit<InspectionPlan, "vol" | "created_at">; docs: number }>(`/volumes/${enc(vol)}/inspection`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  // fields를 비우면 '이상 없음', 고친 칸만 보내면 '고쳐서 저장'
  inspect: (vol: string, docId: string, fields: Partial<Fields>) =>
    call<{ doc_id: string; fixed_fields: string[] }>(`/inspection/${enc(vol)}/${enc(docId)}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ fields }),
    }),
  // 표본 단계 반려 (사유 필수, https://github.com/reddol18/docflow/issues/94). 처리(그 문서만·철 전체)는 흐름 설정이 정한다
  rejectInspection: (vol: string, docId: string, stage: string, reason: string) =>
    call<{ to: string; round: number; errors: number; rejectors: number; volume: boolean; moved: number }>(
      `/inspection/${enc(vol)}/${enc(docId)}/reject`,
      { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ stage, reason }) },
    ),
  // 끝나지 않은 검사 차지 풀기 — 권한(관리자·본인·시간 지난 남의 차지)은 서버가 본다
  releaseInspection: (vol: string, docId: string) =>
    call<{ doc_id: string; released: boolean }>(`/inspection/${enc(vol)}/${enc(docId)}/release`, { method: "POST" }),
  authConfig: () => call<AuthConfig>("/auth/config", { noRedirect: true }),
  me: () => call<{ user: Me }>("/auth/me", { noRedirect: true }),
  login: (username: string, password: string) =>
    call<{ user: Me }>("/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
      noRedirect: true,
    }),
  logout: () => call<{ ok: boolean }>("/auth/logout", { method: "POST", noRedirect: true }),
};

export const oidcLoginUrl = (next: string) => `/api/auth/oidc/login?next=${encodeURIComponent(next)}`;

const reportQuery = (dayFrom?: string, dayTo?: string) => {
  const p = new URLSearchParams();
  if (dayFrom) p.set("day_from", dayFrom);
  if (dayTo) p.set("day_to", dayTo);
  return p.toString();
};
export const reportCsv = (dayFrom?: string, dayTo?: string) => `/api/report.csv?${reportQuery(dayFrom, dayTo)}`;

export const feedbackExport = () => "/api/feedback/export.jsonl";

export const kindsXlsx =(vol: string) => `/api/export/kinds.xlsx?vol=${enc(vol)}`;
export const headImage = (vol: string, page: string) => `/api/head/${enc(vol)}/${enc(page)}`;
// cell = FieldDef.hw (잘라낸 손글씨 칸 — 칸 이름이 아니다)
export const cropImage = (vol: string, docId: string, cell: string) =>
  `/api/crops/${enc(vol)}/${enc(docId)}_${cell}.png`;

export const STAGE_LABEL: Record<Stage, string> = {
  new: "대기",
  queued: "대기열",
  running: "처리 중",
  review: "검토 대기",
  done: "완료",
  stopped: "중단됨",
  budget: "한도 멈춤",
};
