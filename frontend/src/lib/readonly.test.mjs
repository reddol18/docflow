// node --test src/lib/readonly.test.mjs — 읽기 전용 외부 공개에서 막는 요청 (https://github.com/reddol18/docflow/issues/131)
import assert from "node:assert/strict";
import { test } from "node:test";
import { readonlyBlocks } from "./readonly.ts";

test("검색·답변 POST는 연다 (질의는 본문으로)", () => {
  assert.equal(readonlyBlocks("/api/search", "POST"), false);
  assert.equal(readonlyBlocks("/api/ask", "POST"), false);
});

test("로그인·로그아웃 POST와 읽기는 연다", () => {
  assert.equal(readonlyBlocks("/api/auth/login", "POST"), false);
  assert.equal(readonlyBlocks("/api/auth/logout", "POST"), false);
  assert.equal(readonlyBlocks("/api/volumes", "GET"), false);
  assert.equal(readonlyBlocks("/api/ask/abc", "GET"), false);
  assert.equal(readonlyBlocks("/api/search", "HEAD"), false);
});

test("그 밖의 변경은 막는다 — 비슷한 경로·다른 메서드도", () => {
  assert.equal(readonlyBlocks("/api/volumes/v1/pages", "POST"), true);
  assert.equal(readonlyBlocks("/api/volumes/v1/run", "POST"), true);
  assert.equal(readonlyBlocks("/api/documents/v1/d1", "PATCH"), true);
  assert.equal(readonlyBlocks("/api/signals", "POST"), true);
  assert.equal(readonlyBlocks("/api/search/", "POST"), true);
  assert.equal(readonlyBlocks("/api/search", "PUT"), true);
  assert.equal(readonlyBlocks("/api/ask", "DELETE"), true);
});

test("대소문자를 바꾼 /api/ 접두어도 막는다 — rewrite가 대소문자를 가리지 않는다", () => {
  assert.equal(readonlyBlocks("/API/volumes/v1/run", "POST"), true);
  assert.equal(readonlyBlocks("/Api/signals", "POST"), true);
  assert.equal(readonlyBlocks("/API/search", "POST"), true);  // 열어 두는 것은 정확한 소문자 경로만
  assert.equal(readonlyBlocks("/API/volumes", "GET"), false);
});

test("/api/ 밖(화면)은 여기서 보지 않는다", () => {
  assert.equal(readonlyBlocks("/search", "POST"), false);
});
