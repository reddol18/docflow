"""check 환경 막힘 풀기 (https://github.com/reddol18/docflow/issues/223, W50 회고 결정 A).

scripts/lib/check_env.ps1(scripts/check.ps1·scripts/new_worktree.ps1이 점 소싱)을 Windows PowerShell(없으면 pwsh)로 부른다
— 없으면 건너뛴다.
1. check 잠금(git 공통 폴더 check.lock): 기다림 한 줄·죽은 PID 정리·PID 재사용·시간 초과·예외에도 풀기
2. 불안정 시험 목록 tests/flaky.txt: 파싱(URL 없는 줄 오류)·재실행 판정(목록 안만 실패 → 한 번 재실행, 목록 밖 섞임 → 실패),
   가짜 pytest(lastfailed를 쓰는 scriptblock)로 Invoke-PytestWithFlakyRerun 전체 흐름, 진짜 pytest 캐시 lastfailed 형식
1b. check 대기열(check.queue 번호표, https://github.com/reddol18/docflow/issues/246): 세 프로세스 시차 대기 → 시작 순서 = 대기 순서,
   죽은 PID 번호표 치움, 맨 앞이 아니면 잡지 않음, 시간 초과·예외에도 자기 번호표 지움
3. 디스크 여유 기준(DOCFLOW_MIN_FREE_GB)을 높이면 멈춤 — new_worktree.ps1은 실제로 돌려 git을 부르기 전에 멈추는지 본다
5. frontend 의존성은 worktree 안만(issues/246): Test-FrontendDeps 판단, check.ps1 frontend Step 본문만 꺼내 가짜 npx·npm·node로 돌려
   node_modules 없으면 안내와 함께 실패·npx 호출 0, 있으면 .bin 경로로 next·tsc·eslint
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


# ---------- 1b. check 대기열 (https://github.com/reddol18/docflow/issues/246) ----------

def tickets(lock):
    q = lock.parent / "check.queue"
    return sorted(p.name for p in q.iterdir()) if q.exists() else []


def test_acquire_leaves_no_ticket(lock):
    q = lock.parent / "check.queue"
    code, out = ps(f"$l = Enter-CheckLock -LockPath '{lock}'; \"Q=$(@(Get-ChildItem '{q}').Count)\"; Exit-CheckLock $l")
    assert code == 0 and "Q=0" in out, out  # 쥐면 번호표를 지운다 — 다음 사람이 맨 앞
    assert tickets(lock) == []


def test_queue_order_equals_wait_order(lock, tmp_path):
    # 쥔 쪽(holder)이 잠금을 쥔 동안 세 프로세스를 시차를 두고 기다리게 한다. 늦게 온 쪽일수록 더 자주 들여다보게(PollMs를 짧게) 해서
    # 번호표가 없으면(예전 CreateNew 경쟁) 늦게 온 쪽이 앞지르기 쉽게 만든다 → 시작 순서 = 대기 순서여야 한다
    order = tmp_path / "order.txt"
    holder = hold(lock, 120)  # 잠금을 쥐고 놓지 않는다 — 아래에서 직접 끝낸다
    procs = []
    try:
        for i, (name, poll) in enumerate((("P1", 1500), ("P2", 400), ("P3", 100))):
            code = (f"$l = Enter-CheckLock -LockPath '{lock}' -Worktree '{name}' -TimeoutSec 120 -PollMs {poll}; "
                    f"Add-Content -Encoding ASCII '{order}' '{name}'; Start-Sleep -Milliseconds 700; Exit-CheckLock $l")
            procs.append(subprocess.Popen(_cmd(code), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                          env=_env()))
            for _ in range(300):  # 그 프로세스의 번호표가 생길 때까지 (= 기다리기 시작)
                if len(tickets(lock)) == i + 1:
                    break
                time.sleep(0.1)
            else:
                raise AssertionError(f"{name}의 번호표가 30초 안에 생기지 않음: {tickets(lock)}")
            time.sleep(0.3)
        assert [t.split("-")[1] for t in tickets(lock)] == [str(p.pid) for p in procs]  # 번호표 순서 = 시작 순서
        holder.kill()  # 쥔 쪽이 죽음 → 맨 앞(P1)이 낡은 잠금을 풀고 잡는다
        outs = [p.communicate(timeout=120)[0].decode("utf-8", "replace") for p in procs]
    finally:
        holder.kill()
        for p in procs:
            p.kill()
    assert all(p.returncode == 0 for p in procs), outs
    assert order.read_text(encoding="ascii").split() == ["P1", "P2", "P3"], outs
    assert "check 대기열에서 차례를 기다립니다 (앞에 2개, 맨 앞 PID " in outs[2]
    assert tickets(lock) == [] and not lock.exists()


def test_dead_pid_ticket_is_cleared(lock):
    q = lock.parent / "check.queue"
    q.mkdir()
    dead = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True).stdout.strip()
    stale = q / f"{1:020d}-{dead}"  # 아주 오래된 번호표 — 맨 앞
    stale.write_text(json.dumps({"pid": int(dead), "procStart": ""}))
    code, out = ps(f"$l = Enter-CheckLock -LockPath '{lock}' -TimeoutSec 5 -PollMs 200; \"GOT waited=$($l.waitedSec)\"; Exit-CheckLock $l")
    assert code == 0, out
    assert f"check 대기열 정리: PID {dead}가 이미 끝남 — 그 번호표({stale.name})를 치움" in out
    assert "GOT waited=0" in out and "차례를 기다립니다" not in out
    assert tickets(lock) == []


def test_live_ticket_ahead_blocks_then_times_out_and_removes_own_ticket(lock):
    q = lock.parent / "check.queue"
    q.mkdir()
    # 살아 있는 앞사람(이 시험 프로세스, 시작 시각 비움 = 시작 시각으로 구별 안 함)
    ahead = q / f"{1:020d}-{os.getpid()}"
    ahead.write_text(json.dumps({"pid": os.getpid(), "procStart": ""}))
    code, out = ps(f"Enter-CheckLock -LockPath '{lock}' -TimeoutSec 2 -PollMs 200 | Out-Null; 'GOT'")
    assert code != 0 and "GOT" not in out
    assert not lock.exists()  # 맨 앞이 아니면 잠금이 비어 있어도 잡지 않는다
    assert out.count("check 대기열에서 차례를 기다립니다 (앞에 1개, 맨 앞 PID " + str(os.getpid()) + ")") == 1, out
    assert "!! 다른 check가 2초 넘게 끝나지 않아 멈춥니다 — check 대기열 앞에 1개" in out
    assert tickets(lock) == [ahead.name]  # 시간 초과에도 자기 번호표는 지웠다 (앞사람 것은 그대로)


def test_ticket_removed_on_exception(lock):
    holder = hold(lock, 60)
    try:
        # 기다리는 중 예외(Ctrl+C도 같은 finally 경로) — 잠금을 읽는 함수를 던지게 바꾼다
        code, out = ps(f"function Read-CheckLock([string]$LockPath) {{ throw 'boom-wait' }}; "
                       f"try {{ Enter-CheckLock -LockPath '{lock}' -TimeoutSec 20 -PollMs 100 | Out-Null; 'NOTHROW' }} "
                       "catch { \"ERR=$_\" }")
    finally:
        holder.kill()
    assert code == 0 and "ERR=boom-wait" in out and "NOTHROW" not in out, out
    assert tickets(lock) == []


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


# ---------- 4. 시험용 PGlite를 빈 포트에 (https://github.com/reddol18/docflow/issues/185) ----------
# 진짜 PGlite 대신 가짜 서버(파이썬, 127.0.0.1 포트 LISTEN)로 Start-TestPg의 포트 고르기·경쟁 조건·정리를 본다. 외부 호출 없음.

FAKE_SERVER = """import socket, sys, time
mode, port = sys.argv[1], int(sys.argv[2])
if mode != "idle":  # serve/intrude: 그 포트를 잡고 기다린다 (못 잡으면 오류로 끝남). idle: 포트를 잡지 않고 기다리기만
    s = socket.socket()
    s.bind(("127.0.0.1", port))
    s.listen()
time.sleep(120)
"""


@pytest.fixture
def fake(tmp_path):
    f = tmp_path / "fake_server.py"
    f.write_text(FAKE_SERVER, encoding="utf-8")
    return f


def _start(fake, mode):
    return f"Start-Process -PassThru -WindowStyle Hidden '{sys.executable}' -ArgumentList @('{fake}', '{mode}', $port)"


# 첫 시도에만 다른 프로세스(intruder)가 고른 포트를 먼저 잡는다 → 내 프로세스는 $first 방식으로, 다음 시도는 정상(serve)
RACE = """
$global:mine = @(); $global:intruder = $null
$r = Start-TestPg -ReadyTimeoutSec 20 -PollMs 100 -Starter {
    param($port)
    if (-not $global:intruder) {
        $global:intruder = %INTRUDE%
        for ($i = 0; $i -lt 100 -and -not (Get-PortListeners $port).Count; $i++) { Start-Sleep -Milliseconds 100 }
        $p = %FIRST%
    } else { $p = %SERVE% }
    $global:mine += $p
    $p
}
$first = $global:mine[0]; $first.WaitForExit(10000) | Out-Null
$o = [ordered]@{ port = $r.port; attempts = $r.attempts; url = $r.url; skipped = @($r.skipped)
                 firstExited = $first.HasExited; intruderAlive = -not $global:intruder.HasExited
                 intruderPort = [int]$r.skipped[0].port; listeners = @(Get-PortListeners $r.port); pid = $r.process.Id }
Stop-TestPg $r.process; Stop-TestPg $global:intruder
'RESULT=' + (ConvertTo-Json -Compress -Depth 4 -InputObject $o)
"""


def race(fake, first):
    code = (RACE.replace("%INTRUDE%", _start(fake, "intrude"))
            .replace("%FIRST%", _start(fake, first)).replace("%SERVE%", _start(fake, "serve")))
    rc, out = ps(code, timeout=120)
    assert rc == 0, out
    return result(out), out


def test_free_port_is_bindable_and_excludes():
    code, out = ps("$a = Get-FreeTcpPort; $b = Get-FreeTcpPort -Exclude @($a); "
                   "$l = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, $a); $l.Start(); $l.Stop(); "
                   "'RESULT=' + (ConvertTo-Json -Compress -InputObject @($a, $b))")
    assert code == 0, out
    a, b = result(out)
    assert 1024 <= a <= 65535 and a != b and a != 55432


def test_start_test_pg_uses_free_port_and_stop_cleans_up(fake):
    code, out = ps("$r = Start-TestPg -ReadyTimeoutSec 20 -PollMs 100 -Starter { param($port) " + _start(fake, "serve") + " }; "
                   "$tree = Get-ProcessTreeIds $r.process.Id; $before = @(Get-PortListeners $r.port); "
                   "Stop-TestPg $r.process; $r.process.WaitForExit(10000) | Out-Null; Start-Sleep -Milliseconds 300; "
                   "$o = [ordered]@{ port = $r.port; url = $r.url; attempts = $r.attempts; "
                   "mine = @($before | Where-Object { $tree -contains $_ }).Count; exited = $r.process.HasExited; "
                   "after = @(Get-PortListeners $r.port).Count }; "
                   "'RESULT=' + (ConvertTo-Json -Compress -InputObject $o)", timeout=60)
    assert code == 0, out
    r = result(out)
    assert r["attempts"] == 1 and r["port"] != 55432
    assert r["url"] == f"postgresql://postgres@127.0.0.1:{r['port']}/postgres?sslmode=disable"
    assert r["mine"] >= 1  # LISTEN하는 것이 내가 띄운 프로세스
    assert r["exited"] is True and r["after"] == 0  # 정리 뒤 포트가 비었다


def test_race_port_taken_before_start_retries_other_port(fake):
    # 고른 포트를 띄우기 전에 남이 잡음 → 내 서버는 bind 실패로 끝남 → 다른 포트로 다시
    # (내 프로세스가 끝나기 전에 남의 LISTEN을 먼저 볼 수도 있어 이유는 둘 중 하나)
    r, out = race(fake, "serve")
    assert r["attempts"] == 2 and r["port"] != r["intruderPort"]
    why = as_list(r["skipped"])[0]["why"]
    assert "띄운 프로세스가 끝남" in why or "먼저 잡음" in why
    assert r["firstExited"] is True and r["intruderAlive"] is True  # 남의 프로세스는 건드리지 않는다
    assert f"PGlite 포트 {r['intruderPort']} 실패: " in out and "다른 포트로 다시" in out


def test_race_other_listener_while_mine_alive_is_not_used(fake):
    # 남이 그 포트를 LISTEN하는데 내 프로세스는 살아 있음(아직 받는 중 등) → 남의 서버에 붙지 않고 내 것을 끝낸 뒤 다른 포트로
    r, _ = race(fake, "idle")
    assert r["attempts"] == 2 and r["port"] != r["intruderPort"]
    assert "다른 프로세스(PID " in as_list(r["skipped"])[0]["why"] and "먼저 잡음" in as_list(r["skipped"])[0]["why"]
    assert r["firstExited"] is True and r["intruderAlive"] is True


def test_start_test_pg_gives_up_after_attempts(fake):
    code, out = ps("$global:ps = @(); try { Start-TestPg -Attempts 2 -ReadyTimeoutSec 1 -PollMs 100 -Starter { param($port) "
                   "$p = " + _start(fake, "idle") + "; $global:ps += $p; $p } | Out-Null; 'NOTHROW' } "
                   "catch { \"ERR=$_\" }; foreach ($p in $global:ps) { $p.WaitForExit(10000) | Out-Null }; "
                   "\"ALLEXITED=$(-not @($global:ps | Where-Object { -not $_.HasExited }).Count) N=$($global:ps.Count)\"", timeout=60)
    assert code == 0, out
    assert "NOTHROW" not in out and "ERR=PGlite가 뜨지 않음 (2번 시도 — " in out and "1초 안에 뜨지 않음" in out
    assert "ALLEXITED=True N=2" in out  # 실패한 시도의 프로세스도 모두 끝냈다


def test_start_test_pg_cleans_up_when_wait_is_interrupted(fake):
    # 기다리는 중 예외(Ctrl+C도 같은 finally 경로) → 띄운 프로세스를 끝내고 예외는 그대로 올린다.
    # Ctrl+C 자체는 비대화형 자식 PowerShell에 보낼 수 없어, 기다림 루프 안 함수(Get-PortListeners)를 던지게 바꿔 같은 경로를 탄다
    code, out = ps("$global:ps = @(); function Get-PortListeners([int]$Port) { throw 'boom-wait' }; "
                   "try { Start-TestPg -ReadyTimeoutSec 20 -PollMs 100 -Starter { param($port) $p = " + _start(fake, "serve")
                   + "; $global:ps += $p; $p } | Out-Null; 'NOTHROW' } catch { \"ERR=$_\" }; "
                   "$global:ps[0].WaitForExit(10000) | Out-Null; \"EXITED=$($global:ps[0].HasExited) N=$($global:ps.Count)\"", timeout=60)
    assert code == 0, out
    assert "NOTHROW" not in out and "ERR=boom-wait" in out
    assert "EXITED=True N=1" in out


def test_check_ps1_pglite_free_port_and_cleanup():
    text = CHECK.read_text(encoding="utf-8-sig")
    assert "55432" not in text
    step = text[text.index('Step "pytest"'):text.index('Step "gitleaks"')]
    assert "$started = Start-TestPg -Starter {" in step and '"--port=$port"' in step
    assert "$env:TEST_PG_URL = $started.url" in step
    fin = step.index("} finally {")
    assert step.index("$started = Start-TestPg") < step.index("try {") < fin < step.index("Stop-TestPg $pg")  # 실패해도 정리
    for f in (ROOT / "scripts").rglob("*"):  # PGlite를 띄우는 다른 곳에도 고정 포트가 없다
        if f.suffix in (".ps1", ".py", ".sh"):
            assert "55432" not in f.read_text(encoding="utf-8-sig", errors="replace"), f


def test_new_worktree_defaults():
    text = NEW_WT.read_text(encoding="utf-8-sig")
    disk = text.index('Test-DiskFree -Path $Path -What "worktree를 만들지 않고"')
    assert disk < text.index("git -C $repo fetch origin") < text.index("git -C $repo worktree add --no-track -b $Branch $Path $Base")
    assert text.index("worktree add") < text.index("npm ci --no-audit --no-fund")
    assert '"wt\\$Name"' in text  # 본 저장소 옆 wt\<이름>


# ---------- 5. frontend 의존성은 worktree 안만 (https://github.com/reddol18/docflow/issues/246) ----------

NPM_VER = re.search(r"(?m)^ARG NPM_VERSION=(\d+\.\d+\.\d+)\s*$", (ROOT / "frontend" / "Dockerfile").read_text(encoding="utf-8")).group(1)


def frontend_deps(d, ver=NPM_VER):
    code, out = ps(f"$r = Test-FrontendDeps -FrontendDir '{d}' -NpmVersion '{ver}'; "
                   "'RESULT=' + (ConvertTo-Json -Compress -Depth 3 -InputObject ([ordered]@{ ok = $r.ok; missing = @($r.missing); "
                   "bin = $r.bin; message = $r.message }))")
    assert code == 0, out
    return result(out)


def test_frontend_deps_missing_incomplete_complete(tmp_path):
    fe = tmp_path / "frontend"
    fe.mkdir()
    r = frontend_deps(fe)
    assert r["ok"] is False and as_list(r["missing"]) == ["next", "tsc", "eslint"]
    assert r["message"].startswith("!! frontend/node_modules 없음 — 공용 npx 캐시로 넘어가지 않고 멈춥니다. 컨트롤러가 frontend 폴더에서 ")
    assert f"`npx -y npm@{NPM_VER} ci`" in r["message"] and "issues/246" in r["message"]
    b = fe / "node_modules" / ".bin"
    b.mkdir(parents=True)
    (b / "next.cmd").write_text("@exit /b 0\n")
    (b / "tsc").write_text("#!/bin/sh\n")  # .cmd가 아닌 것(sh 스크립트)은 세지 않는다
    r = frontend_deps(fe)
    assert r["ok"] is False and as_list(r["missing"]) == ["tsc", "eslint"]
    assert "frontend/node_modules 불완전 (.bin에 tsc, eslint 없음)" in r["message"]
    (b / "tsc.cmd").write_text("@exit /b 0\n")
    (b / "eslint.cmd").write_text("@exit /b 0\n")
    r = frontend_deps(fe)
    assert r["ok"] is True and as_list(r["missing"]) == [] and r["message"] is None
    assert {k: Path(v) for k, v in r["bin"].items()} == {n: b / f"{n}.cmd" for n in ("next", "tsc", "eslint")}


def test_frontend_npm_version_and_hint():
    code, out = ps(f"'RESULT=' + (ConvertTo-Json -Compress -InputObject @((Get-FrontendNpmVersion '{ROOT / 'frontend'}'), "
                   f"(Get-FrontendDepsHint '{NPM_VER}'), (Get-FrontendDepsHint ''), (Get-FrontendNpmVersion '{ROOT}')))")
    assert code == 0, out
    ver, hint, hint_unknown, none = result(out)
    assert ver == NPM_VER
    assert hint == f"frontend node_modules 없음 — check 전에 컨트롤러가 frontend에서 `npx -y npm@{NPM_VER} ci`"
    assert hint_unknown.endswith("`npx -y npm@<판> ci`") and none == ""


FAKE_CMD = '@>>"{log}" echo %~n0 %*\r\n@exit /b 0\r\n'  # 맞붙은 숫자 인자가 리디렉션으로 읽히지 않게 >>를 앞에


def run_frontend_step(tmp_path, with_deps):
    """check.ps1의 frontend Step 본문만 꺼내 가짜 작업 폴더에서 돌린다 (check.ps1 전체·진짜 npm/npx/node는 부르지 않는다).
    PATH 앞에 가짜 npx·npm·node(.cmd)를 두어 무엇이 불렸는지 기록한다"""
    work = tmp_path / "work"
    fe = work / "frontend"
    fe.mkdir(parents=True)
    shutil.copy(ROOT / "frontend" / "Dockerfile", fe / "Dockerfile")
    shutil.copy(ROOT / "frontend" / "package.json", fe / "package.json")
    fakes = tmp_path / "fakebin"
    fakes.mkdir()
    log = tmp_path / "calls.log"
    for n in ("npx", "npm", "node"):
        (fakes / f"{n}.cmd").write_text(FAKE_CMD.format(log=log), encoding="ascii")
    if with_deps:
        b = fe / "node_modules" / ".bin"
        b.mkdir(parents=True)
        for n in ("next", "tsc", "eslint"):
            (b / f"{n}.cmd").write_text(FAKE_CMD.format(log=log), encoding="ascii")
    code = (f"$t = $null; $e = $null; $ast = [System.Management.Automation.Language.Parser]::ParseFile('{CHECK}', [ref]$t, [ref]$e); "
            "$step = $ast.Find({ param($a) $a -is [System.Management.Automation.Language.CommandAst] -and "
            "$a.CommandElements.Count -ge 4 -and $a.CommandElements[0].Extent.Text -eq 'Step' -and "
            "$a.CommandElements[1].Extent.Text -eq '\"frontend\"' }, $true); "
            "$body = [scriptblock]::Create($step.CommandElements[3].ScriptBlock.EndBlock.Extent.Text); "
            f"$env:PATH = '{fakes};' + $env:PATH; Set-Location '{work}'; $global:LASTEXITCODE = 0; "
            "try { & $body } catch { \"THROW=$_\" }; \"CODE=$LASTEXITCODE\"")
    rc, out = ps(code)
    assert rc == 0, out
    calls = log.read_text(encoding="ascii", errors="replace").splitlines() if log.exists() else []
    return out, [c.strip() for c in calls]


def test_check_frontend_step_without_deps_fails_with_fix_and_no_npx(tmp_path):
    out, calls = run_frontend_step(tmp_path, with_deps=False)
    assert "CODE=1" in out and "THROW=" not in out, out
    assert "!! frontend/node_modules 없음 — 공용 npx 캐시로 넘어가지 않고 멈춥니다" in out and f"`npx -y npm@{NPM_VER} ci`" in out
    assert calls == []  # npx·npm·node 한 번도 안 부름 (npx 캐시 접근 0, 자동 npm ci 없음)


def test_check_frontend_step_with_deps_uses_worktree_bins(tmp_path):
    out, calls = run_frontend_step(tmp_path, with_deps=True)
    assert "CODE=0" in out and "THROW=" not in out, out
    npx = [c for c in calls if c.startswith("npx ")]
    assert len(npx) == 1 and npx[0].startswith(f"npx -y npm@{NPM_VER} ci --dry-run")  # lock 확인(이번 범위 밖)만 npx
    assert "next typegen" in calls and "tsc --noEmit" in calls and "eslint src" in calls  # worktree .bin으로
    assert not [c for c in calls if c.startswith("npm ")]  # 자동 npm ci 없음
    assert [c for c in calls if c.startswith("node --test")]


def test_check_ps1_frontend_no_npx_fallback_static():
    text = CHECK.read_text(encoding="utf-8-sig")
    step = text[text.index('Step "frontend"'):text.index('Step "ruff"')]
    for bad in ("npx next", "npx tsc", "npx eslint", "npm ci;", "Test-Path node_modules"):
        assert bad not in step, bad
    assert step.index("Test-FrontendDeps") < step.index("npx -y npm@$npmVer ci --dry-run")  # 네트워크 전에
    assert "& $fe.bin.next typegen" in step and "& $fe.bin.tsc --noEmit" in step and "& $fe.bin.eslint src" in step


def test_new_worktree_nonpm_prints_hint_static():
    text = NEW_WT.read_text(encoding="utf-8-sig")
    hint = text.index('Get-FrontendDepsHint (Get-FrontendNpmVersion (Join-Path $Path "frontend"))')
    assert text.index("if ($NoNpm) {") < hint and text.index("worktree add") < hint < text.rindex("exit 0")
