<#
런파드 파드 한 번으로 #195 측정 다섯 단계를 끝까지 돌린다 (https://github.com/reddol18/docflow/issues/195 F).
파드는 사용자가 켜고 끈다 (/moni-pod:gpu-start · /moni-pod:gpu-stop). 이 스크립트는 파드를 만들거나 끄지 않는다.

  # 파드 (A40, 사용자가 켠 것):
  powershell -NoProfile -ExecutionPolicy Bypass -File eval/answer/pod_judge.ps1
  # 리허설 (이 PC Ollama — 수치는 결과로 쓰지 않는다, 끝까지 도는지만):
  powershell -NoProfile -ExecutionPolicy Bypass -File eval/answer/pod_judge.ps1 -BaseUrl http://127.0.0.1:11434/v1 `
      -Model qwen3:4b -SampleIds c05,c13,c16 -OldIds a02,a21,a25 -PairIds a11,a12,a17 -OutDir <임시 폴더>

하는 일:
  0. 파드 모드: moni-pod status --json(읽기 전용)에서 파드 SSH 주소 → eval/answer/pod_setup.sh를 보내 실행(Ollama 판 고정·
     127.0.0.1에만·모델 다이제스트 확인·예열) → ssh -L 터널(127.0.0.1:<LocalPort> → 파드 127.0.0.1:11434).
     ssh는 scripts/lib/remote.ps1(Invoke-Pod·Start-PodTunnel)로만 띄운다. 이번 실행용 known_hosts는 OutDir 안.
     -BaseUrl을 주면 파드·터널 없이 그 주소(이 PC Ollama 등)로 돈다(리허설).
  1. ko-4 충실도·적합도 채점, --trace: 표본 46건(w49_157_sample) + 지난 42건(gpt4omini_20261122)
  2. 금지 진술 0건 검사 (judge_trace_check.py) — 금지 진술이 있으면 기록하고 계속 간다(측정값). 입력 문제(종료 코드 2)면 멈춘다
  3. 일치도 (agreement.py --revision 1): 표본은 Claude 채점, 지난 42건은 사람 채점 (아래 기준 채점 파일, 새 채점 없음)
  4. pw-3 두 순서 (pairwise.py, 둘 다 '모른다'인 쌍은 W49 refusal 판정으로 규칙 비김)
  5. 쌍별 일치도 (pairwise_agreement.py --rejudge --revision 1): category(주 결과)·exclude(참고)
  단계마다 OutDir\logs\<단계>.log. 오류(종료 코드)가 나면 멈춘다. 산출물이 이미 있고(심판·쌍별은 complete) 그 단계가 읽는
  입력(앞 단계 산출물·기준 파일)보다 모두 새것인 단계만 건너뛴다 — 앞 단계를 다시 돌리면 뒤 단계도 다시 돈다.
  끝나면(오류여도) 터널을 닫고 단계별 초를 요약하고, 파드 모드면 "파드를 끄세요(/moni-pod:gpu-stop)"를 보인다.
심판 env: F:\dev\venvs\docflow-judge (eval/answer/requirements.lock). 임베딩용 OpenAI 키는 judge.py가 기존 방식대로
  사용자 환경변수 OPENAI_API_KEY에서 직접 읽는다 — 이 스크립트는 키를 읽지도 찍지도 않는다.
파드에 가는 것: 합성 답·합성 문서 글(심판 HTTP, 터널 안). AI Hub 원본은 쓰지 않는다 (judge.py·pairwise.py가 SYNTH 키만 받는다).
#>
param(
    [string]$BaseUrl = "",
    [string]$PodId = "",
    [string]$Model = "qwen3:30b-a3b-instruct-2507-q4_K_M",
    [string]$ExpectDigest = "19e422b0231392335cfc49cfd172de7034bb1aeabb08aa307cce745c60b272fe",
    [string]$Work = "E:\claude-dev\base\records_poc\work_synth\w48_21\work\answers",
    [string]$OutDir = "",
    [string]$Metrics = "faithfulness,answer_relevancy",
    [string]$SampleIds = "",
    [string]$OldIds = "",
    [string]$PairIds = "",
    [string]$Py = "F:\dev\venvs\docflow-judge\Scripts\python.exe",
    [int]$LocalPort = 18434,
    [string]$DeadlineUtc = "",
    [string]$MoniPod = "E:/claude-dev/base/moni_pod",
    [string]$StatusJsonFile = ""   # 시험용: moni-pod status --json 대신 이 파일을 읽는다
)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "../../scripts/lib/remote.ps1")
$Here = $PSScriptRoot
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "../..")).ProviderPath
$PodMode = -not $BaseUrl
if (-not $OutDir) { $OutDir = Join-Path $Work "w51_195" }

# ---- 기준 채점 파일 (2026-12-15 결정 5 — 이미 있는 파일, 새 채점 없음) ----
$F = @{
    SampleAns   = Join-Path $Work "w49_157_sample.json"                         # #157 표본 46건 (make_sample.py seed 157)
    SampleHuman = Join-Path $Work "human\w49_157_sample_claude.csv"             # 표본 Claude 채점 (2026-12-03)
    OldAns      = Join-Path $Work "gpt4omini_20261122.json"                     # 지난 42건 (#21)
    OldHuman    = Join-Path $Work "human\gpt4omini_20261122_human_fixed.csv"    # 지난 42건 사람 채점
    PairA       = Join-Path $Work "w49_4omini_src.json"                         # #158 쌍 a
    PairB       = Join-Path $Work "w49_41mini_src.json"                         # #158 쌍 b
    RefA        = Join-Path $Work "judge\w49_ko3_ref_4omini.json"               # a의 '모른다' 판정 (W49 ko-3 — refusal 지시문은 ko-4와 같다)
    RefB        = Join-Path $Work "judge\w49_ko3_ref_41mini.json"
    PairKey     = Join-Path $Work "human\_key\w49_pw2_4omini_vs_41mini_pw_key.json"  # 자리 열쇠
    PairHuman   = Join-Path $Work "human\w49_pw2_4omini_vs_41mini_pw_claude.csv"     # 쌍 Claude 채점 20쌍
}

function Assert-Inputs {
    if (-not (Test-Path -LiteralPath $Py)) { throw "심판 env 파이썬이 없다: $Py" }
    foreach ($k in $F.Keys) { if (-not (Test-Path -LiteralPath $F[$k])) { throw "기준 파일이 없다 ($k): $($F[$k])" } }
    $full = [IO.Path]::GetFullPath($OutDir)
    if ($full.StartsWith($RepoRoot, [StringComparison]::OrdinalIgnoreCase)) { throw "OutDir는 저장소 밖이어야 한다: $full" }
    foreach ($v in @($Model, $ExpectDigest)) { if ($v -and $v -notmatch '^[A-Za-z0-9._:/-]+$') { throw "값이 이상하다: $v" } }
    foreach ($ids in @($SampleIds, $OldIds, $PairIds)) { if ($ids -and $ids -notmatch '^[A-Za-z0-9_,-]+$') { throw "id 목록이 이상하다: $ids" } }
}

# ---- 실행·기록 ----
$Utf8 = [Text.UTF8Encoding]::new($false)
$Results = [Collections.Generic.List[object]]::new()

function Write-Log([string]$Log, [string]$Line) { [IO.File]::AppendAllText($Log, $Line + "`n", $Utf8) }

function Invoke-Py([string]$Name, [string[]]$PyArgs) {
    # 심판 env 파이썬을 돌려 화면과 logs\<Name>.log에 같이 남긴다 → 종료 코드
    $log = Join-Path $OutDir "logs\$Name.log"
    Write-Log $log ("== " + (Get-Date).ToUniversalTime().ToString("o") + " " + ($PyArgs -join " "))
    $prevEap = $ErrorActionPreference; $prevEnc = [Console]::OutputEncoding
    $ErrorActionPreference = "Continue"   # 표준 오류 줄(ErrorRecord)로 멈추지 않게 — 성공 여부는 종료 코드로
    $env:PYTHONIOENCODING = "utf-8"
    try {
        try { [Console]::OutputEncoding = $Utf8 } catch { }
        & $Py -I -X utf8 @PyArgs 2>&1 | ForEach-Object { $l = "$_"; Write-Host $l; Write-Log $log $l }
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
        try { [Console]::OutputEncoding = $prevEnc } catch { }
    }
    Write-Log $log "== 종료 코드 $code"
    return $code
}

function Test-Complete([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return $false }
    try { return [bool]((Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json).complete) } catch { return $false }
}

function Test-StepDone([string[]]$Outputs, [string[]]$Inputs, [switch]$JsonComplete) {
    # 건너뛰어도 되나: 산출물이 모두 있고(심판·쌍별은 complete) 각각이 그 단계가 읽는 입력 파일 모두보다 새것일 때만.
    # 앞 단계를 다시 돌리면 그 산출물(=뒤 단계 입력)이 새것이 되어 뒤 단계도 다시 돈다 (리뷰 1차, 옛 산출물 재사용 막기)
    if (-not $Outputs.Count) { return $false }
    foreach ($o in $Outputs) {
        if ($JsonComplete) { if (-not (Test-Complete $o)) { return $false } }
        elseif (-not (Test-Path -LiteralPath $o)) { return $false }
    }
    $oldestOut = $Outputs | ForEach-Object { (Get-Item -LiteralPath $_).LastWriteTimeUtc } | Sort-Object | Select-Object -First 1
    foreach ($i in @($Inputs | Where-Object { $_ })) {
        if (-not (Test-Path -LiteralPath $i)) { return $false }
        if ((Get-Item -LiteralPath $i).LastWriteTimeUtc -ge $oldestOut) { return $false }
    }
    return $true
}

function Invoke-Step([string]$Name, [string[]]$Outputs, [scriptblock]$Body, [switch]$JsonComplete, [string[]]$Inputs = @()) {
    if (Test-StepDone $Outputs $Inputs -JsonComplete:$JsonComplete) {
        Write-Host "[$Name] 건너뜀 — 산출물이 이미 있고 입력보다 새것: $($Outputs -join ', ')"
        $Results.Add([pscustomobject]@{ step = $Name; status = "건너뜀"; seconds = 0 }); return
    }
    Write-Host "`n[$Name] 시작 $((Get-Date).ToUniversalTime().ToString('HH:mm:ss'))Z"
    $sw = [Diagnostics.Stopwatch]::StartNew()
    try { & $Body }
    catch {
        $Results.Add([pscustomobject]@{ step = $Name; status = "실패"; seconds = [math]::Round($sw.Elapsed.TotalSeconds, 1) })
        throw "[$Name] $($_.Exception.Message)"
    }
    $Results.Add([pscustomobject]@{ step = $Name; status = "끝"; seconds = [math]::Round($sw.Elapsed.TotalSeconds, 1) })
}

function Assert-Code([int]$Code, [int[]]$Ok, [string]$What) {
    if ($Ok -notcontains $Code) { throw "$What 실패 (종료 코드 $Code) — 로그: $(Join-Path $OutDir 'logs')" }
}

function Get-IdArgs([string]$Ids) { if ($Ids) { return @("--ids", $Ids) } return @() }
function Get-DeadlineArgs { if ($DeadlineUtc) { return @("--deadline-utc", $DeadlineUtc) } return @() }

function Get-HumanSubset([string]$Csv, [string]$Ids, [string]$Name) {
    # 리허설(--ids로 일부만 채점)이면 기준 채점표도 그 id만 남긴 사본으로 (agreement가 심판 결과에 없는 id에서 멈추지 않게)
    if (-not $Ids) { return $Csv }
    $want = $Ids.Split(",") | ForEach-Object { $_.Trim() } | Where-Object { $_ }
    $out = Join-Path $OutDir "rehearsal_$Name.csv"
    Import-Csv -LiteralPath $Csv -Encoding UTF8 | Where-Object { $want -contains $_.id } |
        Export-Csv -LiteralPath $out -NoTypeInformation -Encoding UTF8
    return $out
}

# ---- 파드 준비 ----
function Get-PodSsh {
    if ($StatusJsonFile) { $raw = Get-Content -LiteralPath $StatusJsonFile -Raw -Encoding UTF8 }
    else {
        $prevEap = $ErrorActionPreference; $ErrorActionPreference = "Continue"
        try { $raw = (& uv run --quiet --project $MoniPod moni-pod status --json 2>$null) -join "`n" } finally { $ErrorActionPreference = $prevEap }
        if ($LASTEXITCODE) { throw "moni-pod status 실패 (종료 코드 $LASTEXITCODE)" }
    }
    $st = $raw | ConvertFrom-Json
    $rows = @($st.rows | Where-Object { $_.ssh_host -and $_.ssh_port })
    if ($PodId) { $rows = @($rows | Where-Object { $_.pod_id -eq $PodId }) }
    elseif ($rows.Count -gt 1) {
        $mine = @($rows | Where-Object { $_.this_session })
        if ($mine.Count -eq 1) { $rows = $mine }
    }
    if ($rows.Count -ne 1) {
        $names = ($st.rows | ForEach-Object { "$($_.pod_id)($($_.status))" }) -join ", "
        throw "SSH로 닿는 파드가 $($rows.Count)개다 — 파드를 켜고(RUNNING) 하나만 있게 하거나 -PodId로 고른다. 파드: $names"
    }
    $r = $rows[0]
    $user = if ($r.ssh_user) { $r.ssh_user } else { "root" }
    return [pscustomobject]@{ Id = $r.pod_id; Target = "$user@$($r.ssh_host)"; Port = [int]$r.ssh_port; Hardware = $r.hardware; Rate = $r.rate_per_hr }
}

function Test-LocalPort([int]$Port) {
    $c = New-Object Net.Sockets.TcpClient
    try { $iar = $c.BeginConnect("127.0.0.1", $Port, $null, $null); return ($iar.AsyncWaitHandle.WaitOne(500) -and $c.Connected) }
    catch { return $false } finally { $c.Close() }
}

function Get-OllamaDigest([string]$Root, [string]$Name) {
    $tags = Invoke-RestMethod -Uri "$Root/api/tags" -TimeoutSec 10 -MaximumRedirection 0
    $m = @($tags.models | Where-Object { $_.name -eq $Name -or $_.model -eq $Name }) | Select-Object -First 1
    if ($m) { return $m.digest } return $null
}

$Tunnel = $null
$PodSteps = @()
$t0 = Get-Date
$failed = $null
try {
    Assert-Inputs
    New-Item -ItemType Directory -Force (Join-Path $OutDir "logs") | Out-Null
    Write-Host "#195 측정 — 출력 $OutDir, 심판 $Model, 지표 $Metrics (+refusal)$(if ($PodMode) { ', 파드 모드' } else { ", 리허설 $BaseUrl" })"

    if ($PodMode) {
        $pod = $null
        Invoke-Step "0_pod_setup" @() {
            $script:pod = Get-PodSsh
            Write-Host "파드 $($script:pod.Id) $($script:pod.Hardware) (시간당 $($script:pod.Rate) USD): $($script:pod.Target) -p $($script:pod.Port)"
            $kh = Join-Path $OutDir "pod_known_hosts"
            $body = [IO.File]::ReadAllText((Join-Path $Here "pod_setup.sh"))
            Invoke-Pod -Target $script:pod.Target -Port $script:pod.Port -KnownHosts $kh -Command "cat > /tmp/docflow_pod_setup.sh" `
                -Stdin $body -TimeoutSec 60 -FailMessage "pod_setup.sh 보내기 실패 ({code})" | Out-Null
            Invoke-Pod -Target $script:pod.Target -Port $script:pod.Port -KnownHosts $kh -TimeoutSec 3600 -Stream `
                -Command "env MODEL=$Model EXPECT_DIGEST=$ExpectDigest sh /tmp/docflow_pod_setup.sh" -FailMessage "pod_setup.sh 실패 ({code}) — 위 POD_FAIL 줄"
            $script:PodSteps = @(Invoke-Pod -Target $script:pod.Target -Port $script:pod.Port -KnownHosts $kh -Command "cat /tmp/pod_setup/steps.txt" -AllowFail)
            $script:PodSteps | ForEach-Object { Write-Log (Join-Path $OutDir "logs\0_pod_setup.log") $_ }
            if (-not ($script:PodSteps | Where-Object { $_ -like "POD_READY *" })) { throw "파드 준비 완료 줄(POD_READY)이 없다" }
            if (Test-LocalPort $LocalPort) { throw "이 PC 127.0.0.1:$LocalPort를 이미 누가 쓰고 있다 — -LocalPort로 바꾼다" }
            $script:Tunnel = Start-PodTunnel -Target $script:pod.Target -Port $script:pod.Port -LocalPort $LocalPort -RemotePort 11434 -KnownHosts $kh
            $ok = $false
            for ($i = 0; $i -lt 40 -and -not $ok; $i++) {
                Start-Sleep -Milliseconds 500
                if ($script:Tunnel.HasExited) { throw "터널 ssh가 끝났다 (종료 코드 $($script:Tunnel.ExitCode))" }
                try { Invoke-RestMethod -Uri "http://127.0.0.1:$LocalPort/api/version" -TimeoutSec 3 -MaximumRedirection 0 | Out-Null; $ok = $true } catch { }
            }
            if (-not $ok) { throw "터널 너머 Ollama가 20초 안에 답하지 않는다" }
            Write-Host "터널 열림: 127.0.0.1:$LocalPort → 파드 127.0.0.1:11434"
        }
        $script:Base = "http://127.0.0.1:$LocalPort/v1"
    } else {
        $script:Base = $BaseUrl.TrimEnd("/")
    }
    $root = $script:Base -replace '/v1$', ''
    $dig = Get-OllamaDigest $root $Model
    Write-Host "심판 모델 다이제스트: $dig"
    $wantDigest = $PodMode -or $PSBoundParameters.ContainsKey("ExpectDigest")
    if ($wantDigest -and $ExpectDigest -and -not ($dig -and $dig.StartsWith($ExpectDigest))) {
        throw "심판 모델 다이제스트 $dig ≠ 기대값 $ExpectDigest (W49 기록)"
    }

    $J = @{ Sample = Join-Path $OutDir "judge_ko4_sample.json"; Old = Join-Path $OutDir "judge_ko4_old42.json";
            Pw = Join-Path $OutDir "pw3_4omini_vs_41mini.json" }
    $common = @("--base-url", $script:Base, "--model", $Model, "--metrics", $Metrics, "--trace", "--issue", "195") + (Get-DeadlineArgs)

    # -Inputs: 그 단계가 읽는 파일. 산출물이 이것들보다 새것일 때만 건너뛴다 (Test-StepDone)
    Invoke-Step "1_judge_sample" @($J.Sample) -JsonComplete -Inputs @($F.SampleAns) {
        $c = Invoke-Py "1_judge_sample" (@("$Here\judge.py", "--answers", $F.SampleAns, "--label", "w51_ko4_sample", "--out", $J.Sample) + $common + (Get-IdArgs $SampleIds))
        Assert-Code $c @(0) "표본 채점"
        if (-not (Test-Complete $J.Sample)) { throw "표본 채점이 끝까지 돌지 않았다 (마감 시각?)" }
    }
    Invoke-Step "1_judge_old42" @($J.Old) -JsonComplete -Inputs @($F.OldAns) {
        $c = Invoke-Py "1_judge_old42" (@("$Here\judge.py", "--answers", $F.OldAns, "--label", "w51_ko4_old42", "--out", $J.Old) + $common + (Get-IdArgs $OldIds))
        Assert-Code $c @(0) "지난 42건 채점"
        if (-not (Test-Complete $J.Old)) { throw "지난 42건 채점이 끝까지 돌지 않았다 (마감 시각?)" }
    }
    $TC = @{ Sample = Join-Path $OutDir "trace_check_sample.json"; Old = Join-Path $OutDir "trace_check_old42.json" }
    Invoke-Step "2_trace_check" @($TC.Sample, $TC.Old) -Inputs @($J.Sample, $J.Old, $F.SampleAns, $F.OldAns) {
        $a = Invoke-Py "2_trace_check" @("$Here\judge_trace_check.py", "--judge", $J.Sample, "--answers", $F.SampleAns, "--out", $TC.Sample)
        $b = Invoke-Py "2_trace_check" @("$Here\judge_trace_check.py", "--judge", $J.Old, "--answers", $F.OldAns, "--out", $TC.Old)
        Assert-Code $a @(0, 1) "금지 진술 검사(표본)"; Assert-Code $b @(0, 1) "금지 진술 검사(지난 42건)"
        if ($a -or $b) { Write-Warning "금지 진술이 있다 — 완료 조건 1 미달 (측정값으로 기록하고 계속)" }
    }
    $AG = @{ Sample = Join-Path $OutDir "agreement_ko4_sample_claude.json"; Old = Join-Path $OutDir "agreement_ko4_old42_human.json" }
    Invoke-Step "3_agreement" @($AG.Sample, $AG.Old) -Inputs @($J.Sample, $J.Old, $F.SampleHuman, $F.OldHuman, $F.OldAns) {
        $hs = Get-HumanSubset $F.SampleHuman $SampleIds "sample_claude"
        $ho = Get-HumanSubset $F.OldHuman $OldIds "old42_human"
        Assert-Code (Invoke-Py "3_agreement" @("$Here\agreement.py", "--human", $hs, "--judge", $J.Sample, "--revision", "1", "--out", $AG.Sample)) @(0) "일치도(표본)"
        Assert-Code (Invoke-Py "3_agreement" @("$Here\agreement.py", "--human", $ho, "--judge", $J.Old, "--revision", "1",
                                               "--gt-answers", $F.OldAns, "--out", $AG.Old)) @(0) "일치도(지난 42건)"
    }
    Invoke-Step "4_pairwise_pw3" @($J.Pw) -JsonComplete -Inputs @($F.PairA, $F.PairB, $F.RefA, $F.RefB) {
        $c = Invoke-Py "4_pairwise_pw3" (@("$Here\pairwise.py", "--a", $F.PairA, "--b", $F.PairB, "--refusal-a", $F.RefA, "--refusal-b", $F.RefB,
                                            "--base-url", $script:Base, "--model", $Model, "--label", "w51_pw3_4omini_vs_41mini",
                                            "--out", $J.Pw, "--issue", "195") + (Get-DeadlineArgs) + (Get-IdArgs $PairIds))
        Assert-Code $c @(0) "pw-3 쌍별 판정"
        if (-not (Test-Complete $J.Pw)) { throw "pw-3이 끝까지 돌지 않았다" }
        $errs = (Get-Content -LiteralPath $J.Pw -Raw -Encoding UTF8 | ConvertFrom-Json).summary.errors
        if ($errs) { Write-Warning "pw-3 심판 응답을 못 읽은 쌍 $errs개 — 채점표에 든 쌍이면 5단계가 멈춘다. 다시 돌리려면 $($J.Pw)를 지우고 다시 실행" }
    }
    $PA = @{ Cat = Join-Path $OutDir "pw3_agreement_claude_category.json"; Exc = Join-Path $OutDir "pw3_agreement_claude_exclude.json" }
    Invoke-Step "5_pairwise_agreement" @($PA.Cat, $PA.Exc) -Inputs @($J.Pw, $F.PairHuman, $F.PairKey) {
        $hp = Get-HumanSubset $F.PairHuman $PairIds "pw_claude"
        foreach ($rule in @(@("category", $PA.Cat), @("exclude", $PA.Exc))) {
            Assert-Code (Invoke-Py "5_pairwise_agreement" @("$Here\pairwise_agreement.py", "--human", $hp, "--key", $F.PairKey, "--pairwise", $J.Pw,
                                                            "--human-ties", $rule[0], "--rejudge", "--revision", "1", "--out", $rule[1])) @(0) "쌍별 일치도 $($rule[0])"
        }
    }
} catch {
    $failed = $_.Exception.Message
} finally {
    if ($Tunnel) { Stop-PodTunnel $Tunnel; Write-Host "터널 닫음" }
    $wall = [math]::Round(((Get-Date) - $t0).TotalSeconds, 1)
    Write-Host "`n== 단계별 초 (전체 ${wall}s) =="
    foreach ($r in $Results) { Write-Host ("  {0,-22} {1,-6} {2,8}s" -f $r.step, $r.status, $r.seconds) }
    foreach ($l in $PodSteps) { if ($l -like "POD_STEP *" -or $l -like "POD_READY *" -or $l -like "POD_GPU *") { Write-Host "  파드 $l" } }
    if (Test-Path -LiteralPath $OutDir) {
        $sum = [ordered]@{ issue = "https://github.com/reddol18/docflow/issues/195"; mode = $(if ($PodMode) { "pod" } else { "rehearsal" });
                           base_url = $script:Base; model = $Model; metrics = $Metrics; wall_s = $wall; failed = $failed;
                           steps = @($Results); pod_steps = @($PodSteps) }
        [IO.File]::WriteAllText((Join-Path $OutDir "pod_judge_summary.json"), ($sum | ConvertTo-Json -Depth 5), $Utf8)
    }
    if ($PodMode) { Write-Host "`n파드를 끄세요(/moni-pod:gpu-stop) — 결과는 이 PC $OutDir 에 있다 (파드에는 결과 파일이 없다)" -ForegroundColor Yellow }
}
if ($failed) { Write-Host "실패: $failed" -ForegroundColor Red; exit 1 }
Write-Host "끝 — 결과: $OutDir"
exit 0
