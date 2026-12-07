"""scripts/merge_gate.py — 병합 전 절차 흔적 검사 (https://github.com/reddol18/docflow/issues/83).
PR 데이터는 지어낸 것이고 gh는 가짜로 바꾼다 (실제 GitHub 호출·병합 없음)."""
import importlib.util
import json
from pathlib import Path

import pytest

_p = Path(__file__).parent.parent / "scripts" / "merge_gate.py"
_spec = importlib.util.spec_from_file_location("merge_gate", _p)
mg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mg)

HEAD = "abc1234def5678900000000000000000000000000"
CHECK_OK = ("로컬 검사 `scripts/check.ps1` — 커밋 `abc1234`, 2026-11-07 12:00\n"
            "| 검사 | 결과 | 초 |\n|---|---|---|\n| frontend | 통과 | 10 |\n| ruff | 통과 | 0 |\n| pytest | 통과 | 18 |\n"
            "| gitleaks | 통과 | 1 |\n| osv | 통과 | 2 |\n| semgrep | 통과 | 12 |\n"
            "| trivy | 통과 | 9 |\n\n막는 검사 모두 통과")
QUICK = (CHECK_OK.replace("| osv | 통과 | 2 |", "| osv | 건너뜀 | 0 |")
         .replace("| semgrep | 통과 | 12 |", "| semgrep | 건너뜀 | 0 |")
         .replace("| trivy | 통과 | 9 |", "| trivy | 건너뜀 | 0 |"))
SPEC = "## 계약 리뷰 (spec-reviewer)\n| 지적 | 반영 |\n|---|---|\n| 조건 2 근거 없음 | 본문에 추가 |"
CODE = "## 코드 리뷰 (`/code-review high`)\n| 지적 | 반영 |\n|---|---|\n| 경계값 | 고침 |"
SEC = "## 보안 리뷰 (security-reviewer)\n| 지적 | 반영 |\n|---|---|\n| (낮) 로그 | 그대로 |"
ISSUE_SEC = "## 목표\nx\n\n## 보안 영향\n- [x] 새 엔드포인트\n- [ ] 로그\n"
ISSUE_PLAIN = "## 목표\nx\n\n## 보안 영향\n- [ ] 새 엔드포인트\n"
DOCS = ("docs/process/2026-W45.md", "README.md", "frontend/package-lock.json")


def make_pr(body=CHECK_OK, comments=(SPEC, CODE), files=("app/main.py",), title="기능 (#7)", head=HEAD,
            state="OPEN", closes=(), reviews=(), who="OWNER", body_who="OWNER", statuses=None):
    return {"number": 90, "title": title, "body": "Closes #7\n\n## 테스트\n" + body,
            "comments": [{"body": c, "authorAssociation": who} for c in comments],
            "reviews": [{"body": r, "authorAssociation": who} for r in reviews],
            "files": [{"path": f} for f in files], "headRefOid": head, "state": state, "isDraft": False,
            "closingIssuesReferences": [{"number": n} for n in closes], "bodyAuthorAssociation": body_who,
            "statuses": {mg.CONTEXT_CHECK: "success"} if statuses is None else statuses}


def owned(inline):
    """줄 댓글: 문자열은 주인이 쓴 것으로"""
    return [b if isinstance(b, dict) else {"body": b, "authorAssociation": "OWNER"} for b in inline]


class FakeGh:
    def __init__(self, pr, issues=None, inline=()):
        self.pr, self.issues, self.inline, self.calls = pr, issues or {}, owned(inline), []
        self.status_fails = False
        self.merge_fails = 0  # 앞에서부터 이만큼 병합 실패
        self.reread = None  # 병합 실패 뒤 다시 읽기: None 판정 때와 같음 / "fail" gh 오류 / dict 그 응답
        self.post_fails_after = None  # 이만큼 status를 올린 뒤부터 POST 실패

    def __call__(self, *args):
        self.calls.append(args)
        if args[:2] == ("pr", "view") and "mergeStateStatus" in args[-1] and self.reread is not None:
            if self.reread == "fail":
                raise SystemExit("gh pr view 실패: HTTP 502")
            return json.dumps(self.reread)
        if args[:2] == ("pr", "view"):
            return json.dumps(self.pr)
        if args[:2] == ("pr", "merge"):
            if len(self.merges) <= self.merge_fails:
                raise SystemExit("gh pr merge 실패: Required status check \"docflow/review-gate\" is expected.")
            return ""
        if args[:3] == ("api", "-X", "POST"):  # commit status
            if self.status_fails or (self.post_fails_after is not None and len(self.statuses) > self.post_fails_after):
                raise SystemExit("gh api 실패: HTTP 403")
            return "{}"
        if args[0] == "api" and "--paginate" in args:
            return "\n".join(json.dumps(b) for b in self.inline) + "\n"  # --jq '.[] | {body, authorAssociation} | @json'
        if args[0] == "api" and args[1].endswith("/status"):
            return json.dumps({"statuses": [{"context": k, "state": v} for k, v in self.pr["statuses"].items()]})
        if args[0] == "api" and "/pulls/" in args[1]:
            return (self.pr["bodyAuthorAssociation"] or "") + "\n"  # 모르면 빈 값
        if args[0] == "api":
            n = int(args[1].rsplit("/", 1)[1])
            if n not in self.issues:
                raise SystemExit(f"gh api {args[1]} 실패: gh: Not Found (HTTP 404)")
            return json.dumps(self.issues[n])
        raise AssertionError(args)

    @property
    def merges(self):
        return [c for c in self.calls if c[:2] == ("pr", "merge")]

    @property
    def statuses(self):
        return [c for c in self.calls if c[:3] == ("api", "-X", "POST")]


def iss(body, who="OWNER"):
    """gh api repos/../issues/N 응답 (글쓴이 포함)"""
    return {"body": body, "author_association": who}


PLAIN = {7: iss(ISSUE_PLAIN)}


def run(monkeypatch, pr, issues=PLAIN, *flags, inline=()):
    fake = FakeGh(pr, issues, inline)
    monkeypatch.setattr(mg, "gh", fake)
    return mg.main([str(pr["number"]), *flags]), fake


def missing(pr, issues=None, inline=()):
    return [k for k, v, _ in mg.judge(pr, owned(inline), issues or {}) if v is False]


def test_all_evidence_passes_and_merges_squash_at_judged_head(monkeypatch, capsys):
    code, fake = run(monkeypatch, make_pr(title="기능 추가"), PLAIN, "--merge")
    assert code == 0
    assert fake.merges == [("pr", "merge", "90", "--repo", mg.REPO, "--squash", "--subject", "기능 추가 (#90)",
                            "--match-head-commit", HEAD)]
    out = capsys.readouterr().out
    assert "판정: 통과" in out and f"head {HEAD}," in out  # merge.ps1이 이 줄에서 head를 읽는다
    assert len([c for c in fake.calls if c[:2] == ("pr", "view")]) == 1  # 판정 한 번


def test_dry_run_never_merges(monkeypatch):
    code, fake = run(monkeypatch, make_pr())
    assert code == 0 and not fake.merges


def test_expect_head_pins_approved_commit(monkeypatch, capsys):
    code, fake = run(monkeypatch, make_pr(), PLAIN, "--merge", "--expect-head", HEAD)
    assert code == 0 and fake.merges[0][-1] == HEAD
    code, fake = run(monkeypatch, make_pr(), PLAIN, "--merge", "--expect-head", "fff0000")
    assert code == 2 and not fake.merges
    assert "head가 바뀌었습니다" in capsys.readouterr().out


def test_subject_keeps_existing_suffix():
    assert mg.subject({"number": 90, "title": "기능 (#90)"}) == "기능 (#90)"
    assert mg.subject({"number": 90, "title": "기능 (#7)"}) == "기능 (#7) (#90)"


@pytest.mark.parametrize("body, why", [
    ("테스트 칸 비움", "요약 없음"),
    (CHECK_OK.replace("abc1234", "1111111"), "head 커밋"),
    (CHECK_OK.replace("`abc1234`,", "`abc1234` + 커밋 안 된 변경,"), "커밋 안 된 변경"),
    (CHECK_OK.replace("| pytest | 통과 | 18 |", "| pytest | **실패** | 18 |").replace("막는 검사 모두 통과", "실패: pytest"),
     "pytest"),
    ("로컬 검사 `scripts/check.ps1` — 커밋 `abc1234`, 막는 검사 모두 통과", "frontend 없음"),  # 표 없음
    (CHECK_OK.replace("| semgrep | 통과 | 12 |\n", ""), "semgrep 없음"),  # 막는 검사 행이 빠짐
    (CHECK_OK.replace("| pytest | 통과 | 18 |", "| pytest | 건너뜀 | 0 |"), "pytest 건너뜀"),
    (QUICK, "osv 건너뜀"),  # 코드 PR의 -Quick
    (CHECK_OK.replace("| trivy | 통과 | 9 |", "| trivy | **실패** | 9 |").replace("막는 검사 모두 통과", "실패: trivy"), "trivy"),
    # https://github.com/reddol18/docflow/issues/29 전 요약: trivy는 보고만이라 통과인지 알 수 없다 → 거부
    (CHECK_OK.replace("| trivy | 통과 | 9 |", "| trivy | 보고만 (출력 확인) | 9 |"), "trivy 보고만"),
    (CHECK_OK.replace("| trivy | 통과 | 9 |\n", ""), "trivy 없음"),
])
def test_local_check_rejected(monkeypatch, capsys, body, why):
    code, fake = run(monkeypatch, make_pr(body=body), PLAIN, "--merge")
    out = capsys.readouterr().out
    assert code == 1 and not fake.merges
    assert "X 로컬 검사" in out and why in out


def test_quick_allowed_only_for_no_code_pr():
    assert missing(make_pr(body=QUICK, comments=(), files=DOCS)) == []
    # 코드 없는 PR이어도 막는 검사 frontend 등은 건너뛰면 안 된다
    skipped = QUICK.replace("| ruff | 통과 | 0 |", "| ruff | 건너뜀 | 0 |")
    assert missing(make_pr(body=skipped, comments=(), files=DOCS)) == ["로컬 검사"]


def test_lock_row_added_later():
    # check.ps1 lock 단계(https://github.com/reddol18/docflow/issues/33) 전 요약: 줄이 없으면 통과
    assert missing(make_pr()) == []
    with_lock = CHECK_OK.replace("| ruff | 통과 | 0 |\n", "| ruff | 통과 | 0 |\n| lock | 통과 | 0 |\n")
    assert missing(make_pr(body=with_lock)) == []
    # 줄이 있으면 통과여야 한다 — 건너뜀은 코드 없는 PR이어도 거부
    skipped = with_lock.replace("| lock | 통과 | 0 |", "| lock | 건너뜀 | 0 |")
    assert missing(make_pr(body=skipped)) == ["로컬 검사"]
    assert missing(make_pr(body=skipped, comments=(), files=DOCS)) == ["로컬 검사"]
    failed = with_lock.replace("| lock | 통과 | 0 |", "| lock | **실패** | 0 |")
    assert missing(make_pr(body=failed)) == ["로컬 검사"]


def test_requirements_change_needs_reviews():
    # 이미지 입력이라 코드 없는 PR이 아니다: 리뷰 필요, -Quick 거부
    assert missing(make_pr(comments=(), files=("requirements.lock",))) == ["계약 리뷰", "버그 리뷰"]
    assert missing(make_pr(body=QUICK, files=("requirements.txt",))) == ["로컬 검사"]


def test_local_check_template_line_is_not_evidence():
    body = "- [x] 로컬 검사 `scripts/check.ps1` 통과 — 출력 끝의 요약 표를 붙인다"
    assert missing(make_pr(body=body)) == ["로컬 검사"]


def test_later_passing_run_on_head_counts():
    failed = CHECK_OK.replace("abc1234", "0000000").replace("| ruff | 통과 | 0 |", "| ruff | **실패** | 0 |")
    assert missing(make_pr(body=failed, comments=(SPEC, CODE, CHECK_OK))) == []


@pytest.mark.parametrize("comments, gone", [
    ((CODE,), ["계약 리뷰"]),
    ((SPEC,), ["버그 리뷰"]),
    ((), ["계약 리뷰", "버그 리뷰"]),
    (("계약 리뷰 spec-review 통과", "code-review 했음"), ["계약 리뷰", "버그 리뷰"]),  # 표 없는 언급
    (("spec-review", "| 지적 | 반영 |\n|---|---|\n| a | 고침 |", CODE), ["계약 리뷰"]),  # 이름과 표가 다른 글
])
def test_review_rejected(monkeypatch, comments, gone):
    pr = make_pr(comments=comments)
    assert missing(pr) == gone
    code, fake = run(monkeypatch, pr, PLAIN, "--merge")
    assert code == 1 and not fake.merges


def test_review_in_pr_body_is_not_evidence():
    # 본문은 템플릿을 채운 글과 구별할 수 없다 — 이름·표가 다 있어도 리뷰 흔적이 아니다
    body = CHECK_OK + "\n\n## 리뷰\n" + SPEC + "\n\n" + CODE
    assert missing(make_pr(body=body, comments=())) == ["계약 리뷰", "버그 리뷰"]


def test_reviews_from_comment_review_body_and_each_inline_comment(monkeypatch):
    assert missing(make_pr(comments=(SPEC + "\n\n" + CODE,))) == []
    assert missing(make_pr(comments=(), reviews=(SPEC, CODE))) == []
    assert missing(make_pr(comments=(SPEC,)), inline=[CODE]) == []
    # 줄 댓글은 합치지 않는다: 이름과 표가 다른 줄 댓글에 있으면 흔적 아님
    assert missing(make_pr(comments=(SPEC,)), inline=["code-review", "| 지적 | 반영 |\n|---|---|\n| a | b |"]) \
        == ["버그 리뷰"]
    # fetch가 줄 댓글을 글마다 따로 받는다 (여러 줄 글 포함)
    monkeypatch.setattr(mg, "gh", FakeGh(make_pr(), PLAIN, ["첫 줄\n둘째 줄", CODE]))
    _, inline, _ = mg.fetch(90)
    assert [i["body"] for i in inline] == ["첫 줄\n둘째 줄", CODE]


def test_security_review_needed_when_issue_box_checked(monkeypatch, capsys):
    code, fake = run(monkeypatch, make_pr(), {7: iss(ISSUE_SEC)}, "--merge")
    assert code == 1 and not fake.merges
    assert "X 보안 리뷰" in capsys.readouterr().out
    code, fake = run(monkeypatch, make_pr(comments=(SPEC, CODE, SEC)), {7: iss(ISSUE_SEC)}, "--merge")
    assert code == 0 and len(fake.merges) == 1


def test_security_from_title_refs_and_urls_but_not_pr_numbers(monkeypatch):
    pr = make_pr(title="PR #38 리뷰 반영 (#12)")
    pr["body"] = ("Refs #13, #14\nRefs: https://github.com/reddol18/docflow/issues/15\n"
                  "Refs https://github.com/other/repo/issues/16\n" + CHECK_OK)
    issues = {12: iss(ISSUE_PLAIN), 13: iss(ISSUE_PLAIN), 14: iss(ISSUE_PLAIN),
              15: iss(ISSUE_SEC), 38: {"number": 38, "pull_request": {}}}
    monkeypatch.setattr(mg, "gh", FakeGh(pr, issues))
    got, _, found = mg.fetch(90)
    assert sorted(found) == [12, 13, 14, 15]  # 38은 PR, 16은 다른 저장소
    assert missing(got, found) == ["보안 리뷰"]


def test_missing_issue_is_clear_error(monkeypatch, capsys):
    code, fake = run(monkeypatch, make_pr(title="기능 (#999)"), PLAIN, "--merge")
    assert code == 2 and not fake.merges
    assert "#999가 이 저장소에 없습니다" in capsys.readouterr().out


def test_no_code_pr_skips_reviews_but_not_local_check():
    assert missing(make_pr(comments=(), files=DOCS)) == []
    assert missing(make_pr(body="", comments=(), files=DOCS)) == ["로컬 검사"]
    # 절차를 바꾸는 .md(템플릿)는 코드로 본다
    assert missing(make_pr(comments=(), files=DOCS + (".github/pull_request_template.md",))) == ["계약 리뷰", "버그 리뷰"]
    # 코드 없는 PR이어도 보안 영향 체크가 있으면 보안 리뷰는 요구 (weekly_metrics와 같은 규칙)
    assert missing(make_pr(comments=(), files=DOCS), {7: iss(ISSUE_SEC)}) == ["보안 리뷰"]


def test_merged_or_draft_pr_is_not_merged(monkeypatch):
    code, fake = run(monkeypatch, make_pr(state="MERGED"), PLAIN, "--merge")
    assert code == 2 and not fake.merges
    pr = make_pr()
    pr["isDraft"] = True
    code, fake = run(monkeypatch, pr, PLAIN, "--merge")
    assert code == 2 and not fake.merges

# ---- commit status·글쓴이 거르기·병합 재시도 (https://github.com/reddol18/docflow/issues/85)

def test_review_gate_posted_only_by_merge_call_before_merge(monkeypatch, capsys):
    pr = make_pr()
    pr["url"] = "https://github.com/reddol18/docflow/pull/90"
    code, fake = run(monkeypatch, pr, PLAIN)  # 판정만 (merge.ps1 첫 호출·-DryRun)
    assert code == 0 and fake.statuses == [] and not fake.merges
    code, fake = run(monkeypatch, pr, PLAIN, "--merge")
    assert code == 0
    (s,) = fake.statuses
    assert s[3] == f"repos/{mg.REPO}/statuses/{HEAD}"
    assert "state=success" in s and "context=docflow/review-gate" in s and f"target_url={pr['url']}" in s
    order = [c[:2] for c in fake.calls if c[:3] == ("api", "-X", "POST") or c[:2] == ("pr", "merge")]
    assert order == [("api", "-X"), ("pr", "merge")]  # ruleset이 요구하므로 병합 전에


def test_rejected_verdict_posts_nothing_without_previous_success(monkeypatch):
    code, fake = run(monkeypatch, make_pr(comments=(SPEC,)), PLAIN, "--merge")
    assert code == 1 and fake.statuses == [] and not fake.merges


def test_rejected_verdict_overrides_previous_success_with_failure(monkeypatch, capsys):
    pr = make_pr(comments=(SPEC,), statuses={mg.CONTEXT_CHECK: "success", mg.CONTEXT_REVIEW: "success"})
    code, fake = run(monkeypatch, pr, PLAIN)
    assert code == 1 and not fake.merges
    (s,) = fake.statuses
    assert "state=failure" in s and "context=docflow/review-gate" in s
    assert any(x.startswith("description=merge_gate 거부: 버그 리뷰") for x in s)


def test_closed_pr_gets_no_status(monkeypatch):
    code, fake = run(monkeypatch, make_pr(state="CLOSED"), PLAIN, "--merge")
    assert code == 2 and fake.statuses == [] and not fake.merges


def test_status_post_failure_stops_merge(monkeypatch, capsys):
    fake = FakeGh(make_pr(), PLAIN)
    fake.status_fails = True
    monkeypatch.setattr(mg, "gh", fake)
    assert mg.main(["90", "--merge"]) == 2 and not fake.merges
    assert "올리지 못함" in capsys.readouterr().out


@pytest.mark.parametrize("st, shown", [({}, "없음"), ({mg.CONTEXT_CHECK: "failure"}, "failure"),
                                       ({mg.CONTEXT_CHECK: "pending"}, "pending")])
def test_local_check_status_required(monkeypatch, capsys, st, shown):
    assert missing(make_pr(statuses=st)) == ["local-check status"]
    # 코드 없는 PR도 같다
    assert missing(make_pr(body=QUICK, comments=(), files=DOCS, statuses=st)) == ["local-check status"]
    code, fake = run(monkeypatch, make_pr(statuses=st), PLAIN, "--merge")
    assert code == 1 and not fake.merges
    assert f"docflow/local-check = {shown}" in capsys.readouterr().out


@pytest.mark.parametrize("who", ["NONE", "CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR", None])
def test_outsider_evidence_is_ignored(who):
    """공개 저장소: 외부인이 붙인 가짜 검사 요약·리뷰 표는 흔적이 아니다"""
    pr = make_pr(body="", comments=(CHECK_OK, SPEC, CODE), who=who)
    assert missing(pr) == ["로컬 검사", "계약 리뷰", "버그 리뷰"]
    assert missing(make_pr(comments=(), reviews=(SPEC, CODE), who=who)) == ["계약 리뷰", "버그 리뷰"]
    assert missing(make_pr(comments=(SPEC,)), inline=[{"body": CODE, "authorAssociation": who}]) == ["버그 리뷰"]
    # 외부인이 연 PR 본문의 요약도 세지 않는다
    assert missing(make_pr(body_who=who)) == ["로컬 검사", "보안 리뷰"]  # 외부인 PR은 보안 리뷰도 (issues/106)


@pytest.mark.parametrize("who", ["OWNER", "MEMBER", "COLLABORATOR"])
def test_trusted_authors_count(who):
    assert missing(make_pr(body="", comments=(CHECK_OK, SPEC, CODE), who=who)) == []


def test_merge_retries_after_short_wait(monkeypatch, capsys):
    monkeypatch.setattr(mg, "sleep", lambda s: None)
    fake = FakeGh(make_pr(), PLAIN)
    fake.merge_fails = 1  # status 반영이 늦어 처음 한 번 실패
    monkeypatch.setattr(mg, "gh", fake)
    assert mg.main(["90", "--merge"]) == 0
    assert len(fake.merges) == 2
    assert "다시 시도 (2/3)" in capsys.readouterr().out


def test_merge_gives_up_as_stop(monkeypatch, capsys):
    monkeypatch.setattr(mg, "sleep", lambda s: None)
    fake = FakeGh(make_pr(), PLAIN)
    fake.merge_fails = 9
    monkeypatch.setattr(mg, "gh", fake)
    assert mg.main(["90", "--merge"]) == 2  # SystemExit이 아니라 종료 코드 2
    assert len(fake.merges) == mg.MERGE_TRIES
    assert "병합 실패 (3번 시도)" in capsys.readouterr().out


def test_merge_retry_stops_if_head_moved(monkeypatch, capsys):
    monkeypatch.setattr(mg, "sleep", lambda s: None)
    fake = FakeGh(make_pr(), PLAIN)
    fake.merge_fails = 1
    real = fake.__call__

    def moved(*args):
        if args[:2] == ("pr", "view") and "mergeStateStatus" in args[-1]:
            fake.calls.append(args)
            return json.dumps({"headRefOid": "f" * 40, "state": "OPEN"})
        return real(*args)
    monkeypatch.setattr(mg, "gh", moved)
    assert mg.main(["90", "--merge"]) == 2 and len(fake.merges) == 1
    assert "다시 시도하지 않음" in capsys.readouterr().out


# ---- 병합 게이트 보강 (https://github.com/reddol18/docflow/issues/106)

@pytest.mark.parametrize("who", ["NONE", "CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR", None])
def test_outsider_issue_requires_security_review_even_without_box(monkeypatch, capsys, who):
    """1: 외부인이 연 이슈는 본문을 고쳐 보안 영향 체크를 지울 수 있다 → 칸과 상관없이 보안 리뷰 요구"""
    issues = {7: iss(ISSUE_PLAIN, who)}
    assert missing(make_pr(), issues) == ["보안 리뷰"]
    assert missing(make_pr(comments=(SPEC, CODE, SEC)), issues) == []
    assert missing(make_pr(comments=(), files=DOCS), issues) == ["보안 리뷰"]  # 코드 없는 PR도
    code, fake = run(monkeypatch, make_pr(), issues, "--merge")
    assert code == 1 and not fake.merges and fake.statuses == []
    assert "X 보안 리뷰" in capsys.readouterr().out
    # fetch가 이슈 글쓴이를 넘긴다
    monkeypatch.setattr(mg, "gh", FakeGh(make_pr(), issues))
    _, _, found = mg.fetch(90)
    assert found[7]["author_association"] == who


@pytest.mark.parametrize("who", ["OWNER", "MEMBER", "COLLABORATOR"])
def test_trusted_issue_author_box_decides(who):
    assert missing(make_pr(), {7: iss(ISSUE_PLAIN, who)}) == []
    assert missing(make_pr(), {7: iss(ISSUE_SEC, who)}) == ["보안 리뷰"]


def test_issue_without_author_counts_as_outsider():
    """글쓴이를 모르면(응답에 없음) 믿지 않는다 (fail-closed)"""
    assert missing(make_pr(), {7: {"body": ISSUE_PLAIN}}) == ["보안 리뷰"]


def test_reread_failure_during_retry_is_exit_2(monkeypatch, capsys):
    """2: 병합 재시도 중 gh pr view 실패는 종료 코드 2 (1 = 빠진 흔적이 아니다)"""
    monkeypatch.setattr(mg, "sleep", lambda s: None)
    fake = FakeGh(make_pr(), PLAIN)
    fake.merge_fails, fake.reread = 1, "fail"
    monkeypatch.setattr(mg, "gh", fake)
    assert mg.main(["90", "--merge"]) == 2 and len(fake.merges) == 1
    assert "PR 상태를 읽지 못함" in capsys.readouterr().out


def test_merge_error_but_merged_on_server_is_success(monkeypatch, capsys):
    """3: gh pr merge가 오류를 돌려줬지만 서버에선 판정한 head로 병합됨 → 병합함(0), 다시 시도·status 덮기 없음"""
    monkeypatch.setattr(mg, "sleep", lambda s: None)
    fake = FakeGh(make_pr(), PLAIN)
    fake.merge_fails, fake.reread = 1, {"headRefOid": HEAD, "state": "MERGED", "mergeStateStatus": "UNKNOWN"}
    monkeypatch.setattr(mg, "gh", fake)
    assert mg.main(["90", "--merge"]) == 0 and len(fake.merges) == 1
    assert [s for s in fake.statuses if "state=failure" in s] == []
    out = capsys.readouterr().out
    assert "병합돼 있음" in out and "병합함:" in out


def test_merged_with_other_head_is_not_success(monkeypatch):
    monkeypatch.setattr(mg, "sleep", lambda s: None)
    fake = FakeGh(make_pr(), PLAIN)
    fake.merge_fails, fake.reread = 1, {"headRefOid": "f" * 40, "state": "MERGED"}
    monkeypatch.setattr(mg, "gh", fake)
    assert mg.main(["90", "--merge"]) == 2


def test_last_failed_try_also_checks_merged(monkeypatch):
    """마지막 시도가 오류여도 서버에서 병합됐으면 병합함"""
    monkeypatch.setattr(mg, "sleep", lambda s: None)
    fake = FakeGh(make_pr(), PLAIN)
    fake.merge_fails = 9
    real = fake.__call__

    def view(*args):
        if args[:2] == ("pr", "view") and "mergeStateStatus" in args[-1]:
            fake.calls.append(args)
            done = len(fake.merges) == mg.MERGE_TRIES
            return json.dumps({"headRefOid": HEAD, "state": "MERGED" if done else "OPEN"})
        return real(*args)
    monkeypatch.setattr(mg, "gh", view)
    assert mg.main(["90", "--merge"]) == 0 and len(fake.merges) == mg.MERGE_TRIES


@pytest.mark.parametrize("setup", ["gives_up", "reread_fails", "head_moved"])
def test_review_gate_success_covered_when_merge_fails(monkeypatch, capsys, setup):
    """4: success를 올린 뒤 병합하지 못하고 끝나면 같은 context에 failure를 올려 덮는다"""
    monkeypatch.setattr(mg, "sleep", lambda s: None)
    pr = make_pr()
    pr["url"] = "https://github.com/reddol18/docflow/pull/90"
    fake = FakeGh(pr, PLAIN)
    fake.merge_fails = 9
    fake.reread = {"gives_up": None, "reread_fails": "fail", "head_moved": {"headRefOid": "f" * 40, "state": "OPEN"}}[setup]
    monkeypatch.setattr(mg, "gh", fake)
    assert mg.main(["90", "--merge"]) == 2
    states = [next(x for x in s if x.startswith("state=")) for s in fake.statuses]
    assert states == ["state=success", "state=failure"]
    last = fake.statuses[-1]
    assert "context=docflow/review-gate" in last and last[3] == f"repos/{mg.REPO}/statuses/{HEAD}"
    assert "success를 failure로 덮음" in capsys.readouterr().out


def test_cover_failure_is_reported_and_still_exit_2(monkeypatch, capsys):
    monkeypatch.setattr(mg, "sleep", lambda s: None)
    fake = FakeGh(make_pr(), PLAIN)
    fake.merge_fails, fake.post_fails_after = 9, 1  # success는 올라가고 덮는 failure는 실패
    monkeypatch.setattr(mg, "gh", fake)
    assert mg.main(["90", "--merge"]) == 2
    assert "success가 남아 있음" in capsys.readouterr().out


# ---- PR #151 리뷰 반영 (https://github.com/reddol18/docflow/issues/106)

@pytest.mark.parametrize("who", ["NONE", "CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR", None])
def test_outsider_pr_requires_security_review_without_issue_refs(monkeypatch, capsys, who):
    """S1: 외부인 PR은 이슈 번호를 빼 보안 리뷰를 피할 수 있다 → 연결 이슈와 상관없이 보안 리뷰 요구"""
    assert "보안 리뷰" in missing(make_pr(body_who=who))  # 연결 이슈 없음
    assert "보안 리뷰" not in missing(make_pr(body_who=who, comments=(SPEC, CODE, SEC)))
    assert "보안 리뷰" in missing(make_pr(body_who=who, comments=(), files=DOCS))  # 코드 없는 PR도
    pr = make_pr(title="기능", body_who=who)
    pr["body"] = CHECK_OK  # 이슈 번호를 모두 뺌
    code, fake = run(monkeypatch, pr, {}, "--merge")
    out = capsys.readouterr().out
    assert code == 1 and not fake.merges
    assert "X 보안 리뷰" in out and "PR 글쓴이" in out


@pytest.mark.parametrize("who", ["OWNER", "MEMBER", "COLLABORATOR"])
def test_trusted_pr_without_refs_needs_no_security_review(who):
    pr = make_pr(title="기능", body_who=who)
    assert missing(pr) == []


REPORT_ROW = "| trivy | 통과 | 9 |\n| extra | {} | 1 |"


def test_report_only_failure_in_summary_does_not_block(monkeypatch):
    """C1: check.ps1이 '실패 (보고만)'으로 적은 REPORT_ONLY 검사 실패는 막지 않는다"""
    body = CHECK_OK.replace("| trivy | 통과 | 9 |", REPORT_ROW.format("실패 (보고만)"))
    monkeypatch.setattr(mg, "REPORT_ONLY", frozenset({"extra"}))
    assert missing(make_pr(body=body)) == []
    skipped = CHECK_OK.replace("| trivy | 통과 | 9 |", REPORT_ROW.format("건너뜀"))
    assert missing(make_pr(body=skipped)) == []


@pytest.mark.parametrize("v", ["실패 (보고만)", "**실패**"])
def test_unknown_check_failure_in_summary_blocks(v):
    """C1: CHECKS·REPORT_ONLY에 없는 검사가 실패면 표시가 어떻든 거부"""
    body = CHECK_OK.replace("| trivy | 통과 | 9 |", REPORT_ROW.format(v))
    assert missing(make_pr(body=body)) == ["로컬 검사"]


# ---- 병합 뒤 원본 클론 pull (https://github.com/reddol18/docflow/issues/205). 가짜 저장소: 임시 폴더의 bare 원격 + 클론

def g(cwd, *args):
    """시험용 git (사용자 설정·서명·훅에 흔들리지 않게)"""
    return mg.wm.sh("git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                    "-c", "commit.gpgsign=false", "-c", "core.hooksPath=", *args).strip()


@pytest.fixture(autouse=True)
def _no_git_env(monkeypatch):
    """hook 안이나 GIT_DIR가 걸린 셸에서 돌려도 git -C <임시 폴더>가 실제 저장소를 건드리지 않게"""
    for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        monkeypatch.delenv(k, raising=False)


@pytest.fixture
def fake_repo(tmp_path):
    """bare 원격 + 원본 클론(main, 원격 추적). 원격에는 클론보다 커밋 하나가 더 있다 → pull할 것이 있다"""
    remote, clone, other = tmp_path / "remote.git", tmp_path / "clone", tmp_path / "other"
    mg.wm.sh("git", "init", "-q", "--bare", "-b", "main", str(remote))
    mg.wm.sh("git", "clone", "-q", str(remote), str(clone))
    g(clone, "symbolic-ref", "HEAD", "refs/heads/main")  # 빈 저장소 클론: init.defaultBranch와 상관없이 main
    (clone / "a.txt").write_text("1\n", encoding="utf-8")
    g(clone, "add", "a.txt")
    g(clone, "commit", "-q", "-m", "처음")
    g(clone, "push", "-q", "-u", "origin", "main")
    mg.wm.sh("git", "clone", "-q", str(remote), str(other))
    (other / "b.txt").write_text("병합된 PR\n", encoding="utf-8")
    g(other, "add", "b.txt")
    g(other, "commit", "-q", "-m", "병합 (#1)")
    g(other, "push", "-q", "origin", "main")
    return clone, g(other, "rev-parse", "HEAD")


def test_non_git_error_after_merge_is_not_pulled(fake_repo, monkeypatch, capsys):
    """git이 아닌 예외(인코딩 오류·git 없음)도 3 — 병합은 끝났으니 1(거부)로 보이면 안 된다"""
    clone, _ = fake_repo
    def boom(*a):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "시험")
    monkeypatch.setattr(mg, "git", boom)
    assert mg.sync_clone(clone) == mg.NOT_PULLED
    assert "병합 자체는 이미 끝났습니다" in capsys.readouterr().out


def test_clean_clone_is_pulled(fake_repo, capsys):
    clone, merged = fake_repo
    assert mg.sync_clone(clone) == 0
    assert g(clone, "rev-parse", "HEAD") == merged
    assert "원본 클론 pull함" in capsys.readouterr().out


@pytest.mark.parametrize("dirty", ["untracked", "modified"])
def test_dirty_clone_is_not_pulled(fake_repo, capsys, dirty):
    clone, merged = fake_repo
    before = g(clone, "rev-parse", "HEAD")
    if dirty == "untracked":
        (clone / "sub").mkdir()
        (clone / "sub" / "낯선.txt").write_text("서브에이전트가 잘못 씀\n", encoding="utf-8")
        shown = "?? sub/낯선.txt"  # 폴더가 아니라 파일마다, 한글 이름 그대로
    else:
        (clone / "a.txt").write_text("고침\n", encoding="utf-8")
        shown = " M a.txt"
    assert mg.sync_clone(clone) == mg.NOT_PULLED
    assert g(clone, "rev-parse", "HEAD") == before != merged  # pull하지 않음
    out = capsys.readouterr().out
    assert shown in out and "병합 자체는 이미 끝났습니다" in out and "pull하지 않습니다" in out


def test_clone_not_on_main_is_not_pulled(fake_repo, capsys):
    clone, merged = fake_repo
    g(clone, "checkout", "-q", "-b", "feat")
    assert mg.sync_clone(clone) == mg.NOT_PULLED
    assert g(clone, "rev-parse", "main") != merged
    assert "브랜치가 main가 아님 (feat)" in capsys.readouterr().out


def test_origin_clone_from_worktree_is_main_worktree(fake_repo):
    clone, _ = fake_repo
    wt = clone.parent / "wt"
    g(clone, "worktree", "add", "-q", "-b", "fix", str(wt))
    assert mg.origin_clone(wt).resolve() == clone.resolve()
    assert mg.origin_clone(clone).resolve() == clone.resolve()
    # 워크트리에 쓴 파일은 원본 클론을 더럽히지 않는다 (워크트리 폴더가 원본 클론 밖에 있을 때)
    (wt / "c.txt").write_text("x\n", encoding="utf-8")
    assert mg.clone_state(clone) == ("main", [])


def test_merge_sync_clone_pulls_only_after_merge(monkeypatch, capsys, fake_repo):
    clone, merged = fake_repo
    monkeypatch.setattr(mg, "origin_clone", lambda start=None: clone)
    code, fake = run(monkeypatch, make_pr(), PLAIN, "--merge", "--sync-clone")
    assert code == 0 and len(fake.merges) == 1 and g(clone, "rev-parse", "HEAD") == merged
    # 판정 거부면 병합도 pull도 없다
    g(clone, "reset", "-q", "--hard", "HEAD~1")
    before = g(clone, "rev-parse", "HEAD")
    code, fake = run(monkeypatch, make_pr(comments=(SPEC,)), PLAIN, "--merge", "--sync-clone")
    assert code == 1 and not fake.merges and g(clone, "rev-parse", "HEAD") == before
    # 낯선 파일이 있으면 병합은 하고 pull은 하지 않는다 (종료 코드 3)
    (clone / "낯선.txt").write_text("x\n", encoding="utf-8")
    code, fake = run(monkeypatch, make_pr(), PLAIN, "--merge", "--sync-clone")
    assert code == mg.NOT_PULLED and len(fake.merges) == 1 and g(clone, "rev-parse", "HEAD") == before
    assert "병합함:" in capsys.readouterr().out


def test_merge_without_sync_clone_touches_no_clone(monkeypatch):
    called = []
    monkeypatch.setattr(mg, "git", lambda *a: called.append(a))
    code, fake = run(monkeypatch, make_pr(), PLAIN, "--merge")
    assert code == 0 and len(fake.merges) == 1 and called == []


@pytest.mark.parametrize("dirty", [False, True])
def test_dry_run_clone_status_is_informational(monkeypatch, capsys, fake_repo, dirty):
    clone, merged = fake_repo
    monkeypatch.setattr(mg, "origin_clone", lambda start=None: clone)
    if dirty:
        (clone / "낯선.txt").write_text("x\n", encoding="utf-8")
    for pr, want in ((make_pr(), 0), (make_pr(comments=(SPEC,)), 1)):  # 통과·거부 판정을 바꾸지 않는다
        code, fake = run(monkeypatch, pr, PLAIN, "--clone-status")
        out = capsys.readouterr().out
        assert code == want and not fake.merges
        assert ("원본 클론: 깨끗하지 않음" in out and "?? 낯선.txt" in out) if dirty else "원본 클론: 깨끗함" in out
    assert g(clone, "rev-parse", "HEAD") != merged  # 보이기만, pull하지 않음


def test_clone_status_error_is_reported_not_raised(monkeypatch, capsys):
    def boom(*a):
        raise SystemExit("git worktree 실패: not a git repository")
    monkeypatch.setattr(mg, "git", boom)
    code, _ = run(monkeypatch, make_pr(), PLAIN, "--clone-status")
    assert code == 0 and "원본 클론: 확인하지 못함" in capsys.readouterr().out
    code, fake = run(monkeypatch, make_pr(), PLAIN, "--merge", "--sync-clone")
    assert code == mg.NOT_PULLED and len(fake.merges) == 1
    assert "병합 자체는 이미 끝났습니다" in capsys.readouterr().out
