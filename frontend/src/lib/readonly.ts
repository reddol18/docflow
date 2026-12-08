// 읽기 전용 외부 공개(DOCFLOW_READONLY=1)에서 막을 /api/* 요청인가 — frontend/src/proxy.ts가 쓴다.
// 업로드·실행·검토 저장을 막는다 (OpenAI 비용·데이터 변경). 열어 두는 것:
//   - GET·HEAD 전부 (읽기)
//   - 로그인·로그아웃 POST
//   - 검색·답변 POST — 질의를 URL이 아니라 본문으로 보내므로 POST다 (https://github.com/reddol18/docflow/issues/131).
//     비용은 서버의 사용자별 호출 제한·검색·질문 예산이 막는다
const OPEN_POST = new Set(["/api/auth/login", "/api/auth/logout", "/api/search", "/api/ask"]);

export function readonlyBlocks(path: string, method: string): boolean {
  if (!path.startsWith("/api/")) return false;
  if (method === "GET" || method === "HEAD") return false;
  return !(method === "POST" && OPEN_POST.has(path));
}
