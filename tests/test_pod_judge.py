"""#195 런파드 한 번 실행 (eval/answer/pod_judge.ps1·pod_setup.sh) — 파드·LLM 없이 (https://github.com/reddol18/docflow/issues/195).

1. pod_judge.ps1 단계 건너뛰기(Test-StepDone): 산출물이 모두 있고 입력보다 새것일 때만 건너뛴다.
   앞 단계를 다시 돌리면 뒤 단계 옛 산출물을 쓰지 않는다 (PR 231 리뷰 1차). 함수만 PowerShell AST로 떼어 돌린다.
2. pod_setup.sh 정적 확인: 열린 포트 확인(ss → netstat → /proc/net/tcp·tcp6, 재사용 때도), 모델 이름:태그 manifest,
   digest_of 실패 시 POD_FAIL, bash 전용 문법 없음. (이 PC에는 POSIX sh가 없어 실행 시험은 파드에서)
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
JUDGE = ROOT / "eval" / "answer" / "pod_judge.ps1"
SETUP = ROOT / "eval" / "answer" / "pod_setup.sh"
PS = shutil.which("powershell") or shutil.which("pwsh")


def run_step_done(tmp_path: Path, cases: list[dict]) -> list[bool]:
    drv = tmp_path / "drv.ps1"
    drv.write_text(
        "$ErrorActionPreference = 'Stop'\n"
        f"$ast = [Management.Automation.Language.Parser]::ParseFile('{JUDGE}', [ref]$null, [ref]$null)\n"
        "$want = @('Test-Complete', 'Test-StepDone')\n"
        "$fns = $ast.FindAll({ param($n)\n"
        "  $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $want -contains $n.Name }, $true)\n"
        "if (@($fns).Count -ne 2) { throw 'functions not found' }\n"
        "foreach ($f in $fns) { . ([scriptblock]::Create($f.Extent.Text)) }\n"
        f"$cases = [IO.File]::ReadAllText('{tmp_path / 'cases.json'}') | ConvertFrom-Json\n"
        "$res = @(foreach ($c in $cases) { [bool](Test-StepDone @($c.outputs) @($c.inputs) -JsonComplete:([bool]$c.json)) })\n"
        f"[IO.File]::WriteAllText('{tmp_path / 'res.json'}', (ConvertTo-Json @($res) -Compress))\n",
        encoding="ascii",
    )
    (tmp_path / "cases.json").write_text(json.dumps(cases), encoding="utf-8")
    r = subprocess.run([PS, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(drv)],
                       capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    return json.loads((tmp_path / "res.json").read_text(encoding="utf-8"))


@pytest.mark.skipif(PS is None, reason="PowerShell 없음")
def test_step_skipped_only_when_outputs_newer_than_inputs(tmp_path):
    def mk(name: str, t: int, complete: bool | None = None) -> str:
        p = tmp_path / name
        p.write_text(json.dumps({"complete": complete}) if complete is not None else "x", encoding="utf-8")
        os.utime(p, (t, t))
        return str(p)

    base = 1_700_000_000
    ans = mk("ans.json", base)
    judge = mk("judge.json", base + 100, complete=True)        # 1단계 산출물
    trace = mk("trace.json", base + 200)                         # 2단계 산출물 (1단계 산출물을 읽음)
    rejudged = mk("judge2.json", base + 300, complete=True)     # 1단계를 다시 돌린 산출물 (2단계보다 새것)
    partial = mk("partial.json", base + 100, complete=False)
    same = mk("same.json", base)                                 # 입력과 같은 시각
    missing = str(tmp_path / "nope.json")
    got = run_step_done(tmp_path, [
        {"outputs": [judge], "inputs": [ans], "json": True},      # 0 산출물이 입력보다 새것 → 건너뜀
        {"outputs": [trace], "inputs": [judge, ans]},             # 1 뒤 단계도 새것 → 건너뜀
        {"outputs": [trace], "inputs": [rejudged, ans]},          # 2 앞 단계를 다시 돌림 → 다시 돈다
        {"outputs": [partial], "inputs": [ans], "json": True},    # 3 complete 아님 → 다시 돈다
        {"outputs": [judge, missing], "inputs": [ans]},           # 4 산출물 하나 없음 → 다시 돈다
        {"outputs": [], "inputs": []},                            # 5 산출물 없는 단계(파드 준비) → 늘 돈다
        {"outputs": [trace], "inputs": [missing]},                # 6 입력이 없음 → 돈다 (그 단계가 오류를 낸다)
        {"outputs": [same], "inputs": [ans]},                     # 7 같은 시각 → 안전하게 다시 돈다
        {"outputs": [trace, judge], "inputs": [mk("mid.json", base + 150)]},  # 8 가장 오래된 산출물보다 새 입력 → 다시 돈다
    ])
    assert got == [True, True, False, False, False, False, False, False, False]


def test_steps_declare_previous_outputs_as_inputs():
    t = JUDGE.read_text(encoding="utf-8-sig")
    want = {
        "1_judge_sample": ["$F.SampleAns"],
        "1_judge_old42": ["$F.OldAns"],
        "2_trace_check": ["$J.Sample", "$J.Old"],
        "3_agreement": ["$J.Sample", "$J.Old", "$F.SampleHuman", "$F.OldHuman"],
        "4_pairwise_pw3": ["$F.PairA", "$F.PairB", "$F.RefA", "$F.RefB"],
        "5_pairwise_agreement": ["$J.Pw", "$F.PairHuman", "$F.PairKey"],
    }
    for step, ins in want.items():
        line = next(x for x in t.splitlines() if x.strip().startswith(f'Invoke-Step "{step}"'))
        m = re.search(r"-Inputs @\(([^)]*)\)", line)
        assert m, line
        got = [s.strip() for s in m.group(1).split(",")]
        assert all(i in got for i in ins), (step, got)
    assert "Test-StepDone $Outputs $Inputs" in t


# ---- pod_setup.sh (정적) ----

SH = SETUP.read_text(encoding="utf-8")


def test_setup_bind_check_runs_for_reused_and_new_server():
    lines = SH.splitlines()
    start = lines.index("if v=$(up); then")
    end = next(i for i in range(start, len(lines)) if lines[i] == "fi")
    calls = [i for i, x in enumerate(lines) if x.strip() == "check_bind"]
    assert calls == [i for i in calls if i > end] and len(calls) == 1  # if/else 밖 — 재사용·새로 띄움 둘 다
    assert lines.index("step startup $(( $(now) - t ))") > calls[0]
    body = SH[SH.index("listen_addrs() {"):SH.index("check_bind() {")]
    assert body.index("ss -ltn") < body.index("netstat -ltn") < body.index("/proc/net/tcp /proc/net/tcp6")
    assert '$4=="0A"' in body and "printf '%04X' \"$PORT\"" in body  # LISTEN 상태·16진 포트
    assert "0100007F" in body and "00000000000000000000000001000000" in body  # /proc의 127.0.0.1·::1
    assert '"127.0.0.1:$PORT"|"[::1]:$PORT"|"::1:$PORT"' in body
    chk = SH[SH.index("check_bind() {"):]
    assert 'listen_addrs || fail "' in chk  # 셋 다 못 보면 POD_FAIL
    assert "set -f" in chk and "set +f" in chk


def test_setup_model_manifest_and_digest():
    assert "registry.ollama.ai/library/$_n/$_t" in SH  # 이름:태그까지 (앞부분 grep 아님)
    assert '[ -f "$(manifest_path)" ] && have_model=1' in SH
    assert "sed 's/:.*//'" not in SH
    assert re.search(r'^dig=\$\(digest_of\) \|\| fail "', SH, re.M)


def test_setup_is_posix_sh():
    code = "\n".join(x for x in SH.splitlines() if not x.lstrip().startswith("#"))
    assert SH.startswith("#!/bin/sh\n")
    for bad in ("[[", "function ", "local ", "$'", "<<<", "source ", "pipefail", "declare ", "${!"):
        assert bad not in code, bad
    assert not re.search(r"\w+=\(", code)  # 배열
