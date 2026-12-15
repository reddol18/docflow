"""check 환경 막힘 풀기 (https://github.com/reddol18/docflow/issues/223, W50 회고 결정 A).

scripts/lib/check_env.ps1(scripts/check.ps1·scripts/new_worktree.ps1이 점 소싱)을 Windows PowerShell(없으면 pwsh)로 부른다
— 없으면 건너뛴다.
1. check 잠금(git 공통 폴더 check.lock): 기다림 한 줄·죽은 PID 정리·PID 재사용·시간 초과·예외에도 풀기
2. 불안정 시험 목록 tests/flaky.txt: 파싱(URL 없는 줄 오류)·재실행 판정(목록 안만 실패 → 한 번 재실행, 목록 밖 섞임 → 실패),
   가짜 pytest(lastfailed를 쓰는 scriptblock)로 Invoke-PytestWithFlakyRerun 전체 흐름, 진짜 pytest 캐시 lastfailed 형식
3. 디스크 여유 기준(DOCFLOW_MIN_FREE_GB)을 높이면 멈춤 — new_worktree.ps1은 실제로 돌려 git을 부르기 전에 멈추는지 본다
scripts/check.ps1 전체는 여기서 돌리지 않는다(검사 안에서 검사를 부르면 잠금을 기다린다) — 순서·finally는 정적으로 본다.
두 worktree 동시 실행 실측은 PR 본문에 붙인다.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts" / "lib" / "check_env.ps1"
CHECK = ROOT / "scripts" / "check.ps1"
NEW_WT = ROOT / "scripts" / "new_worktree.ps1"
FLAKY = ROOT / "tests" / "flaky.txt"
PS = shutil.which("powershell") or shutil.which("pwsh")
pytestmark = pytest.mark.skipif(PS is None, reason="PowerShell 없음")
URL216 = "https://github.com/reddol18/docflow/issues/216"
PRE = "[Console]::OutputEncoding = [Text.Encoding]::UTF8; $ErrorActionPreference = 'Stop'; "


def _env(extra=None):
    env = {k: v for k, v in os.environ.items() if k != "DOCFLOW_MIN_FREE_GB"}
    env.update(extra or {})
    return env


def _cmd(code):
    return [PS, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", f"{PRE}. '{HELPER}'; {code}"]


def ps(code, env=None, timeout=90):
    p = subprocess.run(_cmd(code), capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout, env=_env(env))
    return p.returncode, p.stdout.decode("utf-8", "replace") + p.stderr.decode("utf-8", "replace")


def result(out):
    line = next(ln for ln in out.splitlines() if ln.startswith("RESULT="))
    return json.loads(line[len("RESULT="):])


def as_list(v):
    """PS 5.1 ConvertTo-Json은 원소 하나짜리 배열을 그대로 두지만, 빈 값은 null로 줄 때가 있다"""
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


# ---------- 1. check 잠금 ----------

@pytest.fixture
def lock(tmp_path):
    return tmp_path / "check.lock"


def hold(lock, seconds, release_after=None):
    """다른 PowerShell이 잠금을 쥔다 (release_after초 뒤 풀고도 살아 있음). 잠금 파일이 생길 때까지 기다린다"""
    code = f"$l = Enter-CheckLock -LockPath '{lock}' -Worktree 'wtA'; "
    code += (f"Start-Sleep -Seconds {release_after}; Exit-CheckLock $l; " if release_after else "") + f"Start-Sleep -Seconds {seconds}"
    p = subprocess.Popen(_cmd(code), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, env=_env())
    for _ in range(300):
        if lock.exists():
            return p
        time.sleep(0.1)
    p.kill()
    raise AssertionError("잠금을 쥐는 쪽이 30초 안에 잠금을 만들지 못함")


def test_lock_acquire_writes_holder_and_release_removes(lock):
    code, out = ps(f"$l = Enter-CheckLock -LockPath '{lock}' -Worktree 'wtA'; $c = Get-Content -Raw '{lock}' | ConvertFrom-Json; "
                   f"\"PID=$($c.pid) SELF=$PID WT=$($c.worktree) START=$($c.startedAt) W=$($l.waitedSec)\"; Exit-CheckLock $l; "
                   f"\"EXISTS=$(Test-Path '{lock}')\"")
    assert code == 0, out
    pid = out.split("PID=")[1].split()[0]
    assert f"SELF={pid} " in out and "WT=wtA" in out and "W=0" in out and "EXISTS=False" in out
    assert "기다립니다" not in out


def test_waits_one_line_then_proceeds_when_holder_finishes(lock):
    holder = hold(lock, 60, release_after=3)
    try:
        t = time.monotonic()
        code, out = ps(f"$l = Enter-CheckLock -LockPath '{lock}' -Worktree 'wtB' -TimeoutSec 60 -PollMs 200; "
                       f"\"GOT waited=$($l.waitedSec)\"; Exit-CheckLock $l")
        took = time.monotonic() - t
    finally:
        holder.kill()
    assert code == 0, out
    assert out.count("다른 check가 돌고 있어 기다립니다") == 1, out  # 한 줄만
    assert f"다른 check가 돌고 있어 기다립니다 (PID {holder.pid}, 시작 " in out and ", worktree wtA)" in out
    assert "GOT waited=" in out and int(out.split("GOT waited=")[1].split()[0]) >= 1
    assert took < 50  # 쥔 쪽이 풀자 곧 진행 (쥔 프로세스는 아직 살아 있다)
    assert not lock.exists()


def test_timeout_fails_with_holder_pid_and_start(lock):
    holder = hold(lock, 60)
    try:
        code, out = ps(f"Enter-CheckLock -LockPath '{lock}' -Worktree 'wtB' -TimeoutSec 2 -PollMs 200 | Out-Null; 'GOT'")
        assert lock.exists()  # 남의 잠금은 그대로
    finally:
        holder.kill()
    assert code != 0 and "GOT" not in out
    assert "!! 다른 check가 2초 넘게 끝나지 않아 멈춥니다 — 잠금을 쥔 PID " in out
    assert f"PID {holder.pid}, 시작 " in out


def test_dead_pid_lock_is_cleared(lock):
    dead = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True).stdout.strip()
    lock.write_text(json.dumps({"pid": int(dead), "procStart": "", "startedAt": "2026-12-15 09:00:00", "worktree": "old"}))
    code, out = ps(f"$l = Enter-CheckLock -LockPath '{lock}' -TimeoutSec 5 -PollMs 200; "
                   f"$mine = (Get-Content -Raw '{lock}' | ConvertFrom-Json).pid -eq $PID; "
                   "\"GOT waited=$($l.waitedSec) MINE=$mine\"; Exit-CheckLock $l")
    assert code == 0, out
    assert f"check 잠금 정리: PID {dead}가 이미 끝남 — 잠금을 풀고 진행" in out
    assert "GOT waited=0 MINE=True" in out and "기다립니다" not in out


def test_reused_pid_is_treated_as_dead(lock):
    # 잠금의 PID를 지금 다른 프로그램(이 시험 프로세스)이 쓰고 있지만 시작 시각이 다르다
    lock.write_text(json.dumps({"pid": os.getpid(), "procStart": "2000-01-01T00:00:00.0000000Z", "startedAt": "2000-01-01 09:00:00",
                                "worktree": "old"}))
    code, out = ps(f"$l = Enter-CheckLock -LockPath '{lock}' -TimeoutSec 5 -PollMs 200; 'GOT'; Exit-CheckLock $l")
    assert code == 0, out
    assert f"PID {os.getpid()}는 다른 프로그램이 다시 씀(시작 시각이 다름)" in out and "GOT" in out


def test_released_on_exception_and_others_lock_untouched(lock):
    code, out = ps(f"try {{ try {{ $l = Enter-CheckLock -LockPath '{lock}'; throw 'boom' }} finally {{ Exit-CheckLock $l }} }} "
                   f"catch {{ 'CAUGHT' }}; \"EXISTS=$(Test-Path '{lock}')\"")
    assert code == 0 and "CAUGHT" in out and "EXISTS=False" in out, out
    # 내 잠금이 남의 것으로 바뀌어 있으면 지우지 않는다
    code, out = ps(f"$l = Enter-CheckLock -LockPath '{lock}'; Set-Content '{lock}' '{{\"pid\": 4, \"startedAt\": \"x\"}}'; "
                   f"Exit-CheckLock $l; \"EXISTS=$(Test-Path '{lock}')\"")
    assert code == 0 and "EXISTS=True" in out and "다른 실행의 것으로 바뀌어 있어 두고 끝냄" in out, out


def test_lock_path_is_in_git_common_dir():
    common = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--git-common-dir"], capture_output=True, text=True).stdout.strip()
    want = (Path(common) if Path(common).is_absolute() else ROOT / common).resolve() / "check.lock"
    code, out = ps(f"'RESULT=' + (ConvertTo-Json -InputObject (Get-CheckLockPath '{ROOT}'))")
    assert code == 0, out
    assert Path(result(out)).resolve() == want


def test_check_ps1_disk_then_lock_and_releases_in_finally():
    text = CHECK.read_text(encoding="utf-8-sig")
    disk = text.index('Test-DiskFree -Path $root -What "검사를"')
    enter = text.index("Enter-CheckLock -LockPath (Get-CheckLockPath $root) -Worktree $root")
    first_step = text.index('Step "frontend"')
    release = text.index("} finally { Exit-CheckLock $lock }")
    assert disk < enter < first_step < text.rindex('Step "trivy"') < text.index("gate_status.py local-check") < release
    assert release < text.rindex("if ($failed.Count) { exit 1 }")  # exit은 잠금을 푼 뒤
    body = text.index("try {  # 잠금", enter)  # 잠금을 쥔 뒤의 본문
    assert not re.search(r"(?<!-)\bexit\b(?!-)", text[body:release]), "잠금 안에서 바로 끝내지 않는다 (finally를 거치지만 흐름을 한 곳에)"
    deploy = (ROOT / "scripts" / "deploy.ps1").read_text(encoding="utf-8-sig")
    assert '& (Join-Path $PSScriptRoot "check.ps1")' in deploy  # deploy의 check도 같은 check.ps1 → 같은 잠금
    assert "Remove-Item Env:DOCFLOW_MIN_FREE_GB" in deploy  # 배포 검사는 기본 기준으로


def test_ps1_files_parse():
    files = [CHECK, NEW_WT, HELPER, ROOT / "scripts" / "deploy.ps1"]
    code, out = ps("$bad = 0; foreach ($f in @(" + ",".join(f"'{f}'" for f in files) + ")) { $t = $null; $e = $null; "
                   "[void][System.Management.Automation.Language.Parser]::ParseFile($f, [ref]$t, [ref]$e); "
                   "foreach ($x in $e) { $bad++; \"$f $($x.Extent.StartLineNumber): $($x.Message)\" } }; \"BAD=$bad\"")
    assert code == 0 and "BAD=0" in out, out
    for f in files:
        assert f.read_bytes()[:3] == b"\xef\xbb\xbf", f  # PS 5.1이 한글을 읽도록 BOM


# ---------- 2. 불안정 시험 목록 ----------

def read_flaky(path):
    code, out = ps(f"'RESULT=' + (ConvertTo-Json -Compress -Depth 4 -InputObject (Read-FlakyList '{path}'))")
    assert code == 0, out
    r = result(out)
    return as_list(r["entries"]), as_list(r["errors"])


def test_flaky_list_parse_requires_issue_url(tmp_path):
    f = tmp_path / "flaky.txt"
    f.write_text("\n".join([
        "# 설명",
        "",
        "test_a https://github.com/o/r/issues/1",
        "  tests/test_x.py::test_b[p-1]   https://github.com/o/r/issues/2  ",
        "test_c",
        "test_d #216",
        "test_e https://github.com/o/r/pull/3",
        "test_f https://github.com/o/r/issues/4 덧붙임",
        "-k https://github.com/o/r/issues/5",
    ]) + "\n", encoding="utf-8")
    entries, errors = read_flaky(f)
    assert [(e["test"], e["issue"], e["line"]) for e in entries] == [
        ("test_a", "https://github.com/o/r/issues/1", 3), ("tests/test_x.py::test_b[p-1]", "https://github.com/o/r/issues/2", 4)]
    assert len(errors) == 5
    for n, bad in ((5, "test_c"), (6, "test_d #216"), (7, "test_e https://github.com/o/r/pull/3"), (8, "test_f")):
        assert any(e.startswith(f"tests/flaky.txt {n}번째 줄: ") and "(이슈 URL 필수)" in e and bad in e for e in errors), (n, errors)
    assert any(e.startswith("tests/flaky.txt 9번째 줄: 시험 이름 형식이 틀림: -k") for e in errors)


def test_repo_flaky_list_is_valid_and_points_to_real_tests():
    entries, errors = read_flaky(FLAKY)
    assert errors == []
    assert ("test_failed_login_reasons", URL216) in [(e["test"], e["issue"]) for e in entries]
    sources = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "tests").glob("test_*.py"))
    for e in entries:  # 지워진 시험이 목록에 남지 않게
        name = e["test"].split("::")[-1].split("[")[0]
        assert f"def {name}(" in sources, e


ENTRIES = (f"@([pscustomobject]@{{test='test_failed_login_reasons'; issue='{URL216}'}}, "
           "[pscustomobject]@{test='tests/a.py::test_n'; issue='https://github.com/o/r/issues/9'})")


@pytest.mark.parametrize("failed, rerun, outside", [
    (["tests/test_auth_pg.py::test_failed_login_reasons"], True, []),
    (["tests/test_auth_pg.py::test_failed_login_reasons[pg-1]"], True, []),  # 매개변수 붙은 node id
    (["tests/a.py::test_n", "tests/test_auth_pg.py::test_failed_login_reasons"], True, []),
    (["tests/test_auth_pg.py::test_failed_login_reasons", "tests/test_x.py::test_other"], False, ["tests/test_x.py::test_other"]),
    (["tests/test_x.py::test_other"], False, ["tests/test_x.py::test_other"]),
    (["tests/b.py::test_n"], False, ["tests/b.py::test_n"]),  # node id 항목은 그 파일만
    (["tests/test_failed_login_reasons.py"], False, ["tests/test_failed_login_reasons.py"]),  # 모으기 오류
    (["tests/t.py::test_failed_login_reasons_more"], False, ["tests/t.py::test_failed_login_reasons_more"]),
    ([], False, []),
])
def test_flaky_decision(failed, rerun, outside):
    arr = "@(" + ",".join(f"'{x}'" for x in failed) + ")"
    code, out = ps(f"'RESULT=' + (ConvertTo-Json -Compress -Depth 4 -InputObject (Get-FlakyDecision -Failed {arr} -Entries {ENTRIES}))")
    assert code == 0, out
    r = result(out)
    assert r["rerun"] is rerun and as_list(r["outside"]) == outside


FAKE_RUN = r"""
$global:calls = @()
$r = Invoke-PytestWithFlakyRerun -FlakyPath '%FLAKY%' -CacheDir '%CACHE%' -Run {
    param($cache, $tests)
    $p = $plan[$global:calls.Count]
    $global:calls += , (@($tests) -join ',')
    $d = Join-Path $cache 'v\cache'; New-Item -ItemType Directory -Force $d | Out-Null
    $o = [ordered]@{}; foreach ($f in $p.failed) { $o[$f] = $true }
    Set-Content -Encoding UTF8 (Join-Path $d 'lastfailed') (ConvertTo-Json -InputObject $o)
    "pytest 출력 줄"
    $global:LASTEXITCODE = $p.code
}
$o = [ordered]@{ code = $r.code; reruns = @($r.reruns); errors = @($r.errors); calls = @($global:calls) }
'RESULT=' + (ConvertTo-Json -Compress -Depth 5 -InputObject $o)
"""
FL = "tests/test_auth_pg.py::test_failed_login_reasons"
OTHER = "tests/test_x.py::test_other"


def fake_pytest(tmp_path, plan, flaky_text=f"test_failed_login_reasons {URL216}\n"):
    """plan: 부를 때마다 (종료 코드, 실패 node id들) — 가짜 pytest가 그대로 lastfailed에 쓴다 (진짜 pytest처럼 통과한 것은 빠진다)"""
    flaky = tmp_path / "flaky.txt"
    flaky.write_text(flaky_text, encoding="utf-8")
    ps_plan = "$plan = @(" + ",".join("@{code=%d; failed=@(%s)}" % (c, ",".join(f"'{x}'" for x in f)) for c, f in plan) + "); "
    code, out = ps(ps_plan + FAKE_RUN.replace("%FLAKY%", str(flaky)).replace("%CACHE%", str(tmp_path / "cache")))
    assert code == 0, out
    r = result(out)
    return r, out


def test_only_flaky_failed_reruns_once_and_records(tmp_path):
    r, out = fake_pytest(tmp_path, [(1, [FL]), (0, [])])
    assert r["code"] == 0
    assert as_list(r["calls"]) == ["", FL]  # 처음엔 전부, 다시는 그 시험만
    assert as_list(r["reruns"]) == [{"test": FL, "issue": URL216, "ok": True}]
    assert "그 시험만 한 번 다시 돌린다: " + FL in out and f"다시 돌린 결과: {FL} 통과 ({URL216})" in out
    assert "RESULT=" in out and out.count("pytest 출력 줄") == 2  # pytest 출력은 화면으로 (돌려주는 값에 섞이지 않음)


def test_flaky_failing_again_fails(tmp_path):
    r, _ = fake_pytest(tmp_path, [(1, [FL]), (1, [FL])])
    assert r["code"] == 1 and len(as_list(r["calls"])) == 2  # 한 번만 다시
    assert as_list(r["reruns"]) == [{"test": FL, "issue": URL216, "ok": False}]


def test_rerun_collecting_nothing_is_not_a_pass(tmp_path):
    r, _ = fake_pytest(tmp_path, [(1, [FL]), (5, [FL])])  # 다시 돌릴 때 시험을 못 모음(5) — check.ps1의 '5 = 통과'로 새지 않게
    assert r["code"] == 1


@pytest.mark.parametrize("plan, code", [
    ([(1, [FL, OTHER])], 1),   # 목록 밖이 섞임 → 다시 돌리지 않고 실패
    ([(1, [OTHER])], 1),
    ([(0, [])], 0),
    ([(2, [FL])], 2),          # 중단(2) 등 실패(1)가 아닌 종료 → 다시 돌리지 않음
])
def test_no_rerun_cases(tmp_path, plan, code):
    r, out = fake_pytest(tmp_path, plan)
    assert r["code"] == code and len(as_list(r["calls"])) == 1 and as_list(r["reruns"]) == []
    if plan[0][1] == [FL, OTHER]:
        assert f"목록 밖 실패가 있어 다시 돌리지 않음: {OTHER}" in out


def test_list_error_fails_step(tmp_path):
    r, out = fake_pytest(tmp_path, [(0, [])], flaky_text=f"test_failed_login_reasons {URL216}\ntest_no_url\n")
    assert r["code"] == 1 and len(as_list(r["errors"])) == 1
    assert "!! tests/flaky.txt 2번째 줄: " in out


def test_real_pytest_lastfailed_shape(tmp_path):
    # 진짜 pytest가 새 캐시 폴더의 lastfailed에 이번 실패만 node id로 남기고, 다시 돌려 통과하면 지우는지
    proj = tmp_path / "p"
    proj.mkdir()
    (proj / "test_a.py").write_text("import pytest\n\ndef test_ok():\n    pass\n\n\ndef test_flaky():\n    assert False\n\n\n"
                                    "@pytest.mark.parametrize('x', [1, 2])\ndef test_p(x):\n    assert x == 1\n", encoding="utf-8")
    cache = tmp_path / "cache"

    def run(*args):
        return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:randomly", "-o", f"cache_dir={cache}", *args],
                              cwd=proj, capture_output=True, timeout=120).returncode

    def failed():
        code, out = ps(f"'RESULT=' + (ConvertTo-Json -Compress -InputObject @(Get-PytestFailed '{cache}'))")
        assert code == 0, out
        return sorted(as_list(result(out)))

    assert run("test_a.py") == 1
    assert failed() == ["test_a.py::test_flaky", "test_a.py::test_p[2]"]
    (proj / "test_a.py").write_text((proj / "test_a.py").read_text(encoding="utf-8").replace("assert False", "pass"), encoding="utf-8")
    assert run("test_a.py::test_flaky") == 0
    assert failed() == ["test_a.py::test_p[2]"]


def test_check_ps1_records_reruns_in_summary_and_log():
    text = CHECK.read_text(encoding="utf-8-sig")
    assert 'Invoke-PytestWithFlakyRerun -FlakyPath (Join-Path $root "tests\\flaky.txt")' in text
    assert '-o "cache_dir=$cache" @tests' in text
    assert "reruns  = @($reruns" in text  # logs/check_runs.jsonl
    assert '$(if ($r.name -eq "pytest") { $rerunNote }' in text  # 요약 표 pytest 칸 (앞머리 '통과'/'**실패**'는 그대로)


# ---------- 3. 디스크 여유 ----------

def test_disk_threshold_default_and_raise_stops(tmp_path):
    code, out = ps("'RESULT=' + (Get-MinFreeGB)")
    assert code == 0 and "RESULT=15" in out, out
    code, out = ps(f"Test-DiskFree -Path '{tmp_path}' -What '검사를' | Out-Null; 'PASSED'", env={"DOCFLOW_MIN_FREE_GB": "999999"})
    assert code != 0 and "PASSED" not in out
    assert "!! 디스크 여유 모자람: " in out
    assert "기준 999999GB보다 적어 검사를 멈춥니다 — 경고: 기본값이 아님 (DOCFLOW_MIN_FREE_GB=999999)" in out
    code, out = ps(f"Test-DiskFree -Path '{tmp_path}' | Out-Null; 'PASSED'", env={"DOCFLOW_MIN_FREE_GB": "0"})
    assert code == 0 and "PASSED" in out and "(기준 0GB) — 경고: 기본값이 아님" in out
    code, out = ps(f"Test-DiskFree -Path '{tmp_path}'", env={"DOCFLOW_MIN_FREE_GB": "15GB"})
    assert code != 0 and "DOCFLOW_MIN_FREE_GB 값이 0 이상의 정수가 아님(6자리까지): '15GB'" in out


def test_new_worktree_stops_before_git_when_disk_low(tmp_path):
    target = tmp_path / "wt" / "x223"
    branch = "test/223-never-created"
    code = f"{PRE}& '{NEW_WT}' x223 -Branch '{branch}' -Path '{target}' -NoFetch -NoNpm; exit $LASTEXITCODE"
    p = subprocess.run([PS, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", code],
                       capture_output=True, stdin=subprocess.DEVNULL, timeout=90, env=_env({"DOCFLOW_MIN_FREE_GB": "999999"}))
    out = p.stdout.decode("utf-8", "replace") + p.stderr.decode("utf-8", "replace")
    assert p.returncode == 1, out
    assert "!! 디스크 여유 모자람: " in out and "기준 999999GB보다 적어 worktree를 만들지 않고 멈춥니다" in out
    assert not target.exists()
    branches = subprocess.run(["git", "-C", str(ROOT), "branch", "--list", branch], capture_output=True, text=True).stdout
    assert branches.strip() == ""
    wts = subprocess.run(["git", "-C", str(ROOT), "worktree", "list", "--porcelain"], capture_output=True, text=True).stdout
    assert str(target).replace("\\", "/").lower() not in wts.replace("\\", "/").lower()


def test_new_worktree_defaults():
    text = NEW_WT.read_text(encoding="utf-8-sig")
    disk = text.index('Test-DiskFree -Path $Path -What "worktree를 만들지 않고"')
    assert disk < text.index("git -C $repo fetch origin") < text.index("git -C $repo worktree add --no-track -b $Branch $Path $Base")
    assert text.index("worktree add") < text.index("npm ci --no-audit --no-fund")
    assert '"wt\\$Name"' in text  # 본 저장소 옆 wt\<이름>
