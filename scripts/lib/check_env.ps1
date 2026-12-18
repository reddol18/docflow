# check 환경 도우미 (https://github.com/reddol18/docflow/issues/223, W50 회고 결정 A) — scripts/check.ps1·scripts/new_worktree.ps1이 점 소싱한다.
# 배포 전 검사가 코드와 무관한 환경 문제로 막히지 않게:
#   1. 디스크 여유: 작업 폴더가 있는 드라이브 여유가 기준(기본 15GB, DOCFLOW_MIN_FREE_GB로 바꿈 — 기준값은 Get-MinFreeGB 한 곳) 미만이면 멈춘다
#   2. check 잠금: git 공통 폴더(git rev-parse --git-common-dir) 안 check.lock 하나를 모든 worktree가 함께 본다 — 한 번에 check 하나.
#      기다리는 쪽은 옆 check.queue 폴더에 번호표를 두고 먼저 온 차례대로 잡는다 (https://github.com/reddol18/docflow/issues/246)
#   3. 불안정 시험 목록 tests/flaky.txt: 실패가 목록 안 시험뿐일 때만 그 시험만 한 번 다시 돌린다
#   4. 시험용 PGlite를 빈 포트에 띄우기 (https://github.com/reddol18/docflow/issues/185) — 예전 고정 포트를 쓰지 않는다
#   5. frontend 의존성은 worktree 안 node_modules만 (https://github.com/reddol18/docflow/issues/246, W51 회고 규칙 A) —
#      없거나 불완전하면 공용 npx 캐시로 넘어가지 않고 멈춘다. npm ci는 컨트롤러가 돌린다(check는 깔지 않는다)

# ---------- 1. 디스크 여유 ----------

function Get-MinFreeGB {
    # 기준값은 여기 한 곳. 시험·특수한 경우에만 DOCFLOW_MIN_FREE_GB로 바꾼다 (바꿨으면 Test-DiskFree가 늘 보인다)
    $v = $env:DOCFLOW_MIN_FREE_GB
    if (-not $v) { return 15 }
    if ($v -notmatch '^\d{1,6}$') { throw "DOCFLOW_MIN_FREE_GB 값이 0 이상의 정수가 아님(6자리까지): '$v'" }
    return [int]$v
}

function Test-DiskFree {
    # $Path가 있는 드라이브(없는 경로면 만들 자리의 드라이브) 여유가 기준 미만이면 throw. 넉넉하면 한 줄 보이고 여유(GB)를 돌려준다
    param([Parameter(Mandatory)][string]$Path, [string]$What = "작업을")
    $min = Get-MinFreeGB
    $drive = [IO.Path]::GetPathRoot([IO.Path]::GetFullPath($Path))
    $free = [math]::Round(([IO.DriveInfo]::new($drive)).AvailableFreeSpace / 1GB, 1)
    $src = if ($env:DOCFLOW_MIN_FREE_GB) { " — 경고: 기본값이 아님 (DOCFLOW_MIN_FREE_GB=$min)" } else { "" }
    if ($free -lt $min) {
        throw ("!! 디스크 여유 모자람: $drive 여유 $($free)GB가 기준 $($min)GB보다 적어 $What 멈춥니다$src. " +
               "안 쓰는 worktree(git worktree list → git worktree remove <경로>)나 node_modules를 지운 뒤 다시 하세요 " +
               "(https://github.com/reddol18/docflow/issues/223)")
    }
    Write-Host "디스크 여유: $drive $($free)GB (기준 $($min)GB)$src"
    return $free
}

# ---------- 2. check 잠금 ----------

function Get-CheckLockPath {
    # 모든 worktree가 같은 파일을 보도록 git 공통 폴더 안에 둔다 (본 저장소에서는 상대 경로 .git, worktree에서는 절대 경로가 온다)
    param([Parameter(Mandatory)][string]$Root)
    $common = "$(git -C $Root rev-parse --git-common-dir)".Trim()
    if ($LASTEXITCODE -or -not $common) { throw "git rev-parse --git-common-dir 실패 — check 잠금 파일 위치를 정하지 못함" }
    $abs = if ([IO.Path]::IsPathRooted($common)) { $common } else { Join-Path $Root $common }
    return (Join-Path ([IO.Path]::GetFullPath($abs)) "check.lock")
}

function Get-ProcStart([int]$Id) {
    # $null = 그 PID 프로세스 없음, "" = 있지만 시작 시각을 못 읽음(권한), 아니면 UTC 시작 시각 (PID 재사용 구별용)
    try { $p = Get-Process -Id $Id -ErrorAction Stop } catch { return $null }
    try { return $p.StartTime.ToUniversalTime().ToString("o") } catch { return "" }
}

function Read-CheckLock([string]$LockPath) {
    # $null = 잠금 없음. 읽기 실패·깨진 내용은 bad (쓰는 중일 수 있다)
    # 읽는 동안에도 주인이 지울 수 있게 Delete 공유로 연다 (ReadAllText는 Delete를 막아 번호표·잠금 삭제가 조용히 실패할 수 있다, PR 248 리뷰)
    try {
        $fs = [IO.FileStream]::new($LockPath, [IO.FileMode]::Open, [IO.FileAccess]::Read,
                                   ([IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete))
        try { $raw = [IO.StreamReader]::new($fs).ReadToEnd() } finally { $fs.Dispose() }
    } catch {
        if (-not (Test-Path -LiteralPath $LockPath)) { return $null }
        return [pscustomobject]@{ bad = $true; raw = $null }
    }
    try { $j = $raw | ConvertFrom-Json } catch { $j = $null }
    if (-not $j -or -not ($j.pid -as [int])) { return [pscustomobject]@{ bad = $true; raw = $raw } }
    return [pscustomobject]@{ bad = $false; raw = $raw; pid = [int]$j.pid; procStart = "$($j.procStart)"
                              startedAt = "$($j.startedAt)"; worktree = "$($j.worktree)" }
}

function Get-StaleReason($Lock, [string]$LockPath) {
    # 잠금이 낡았으면 이유, 살아 있으면 $null
    if ($Lock.bad) {
        $item = Get-Item -LiteralPath $LockPath -ErrorAction SilentlyContinue
        if ($item -and ((Get-Date) - $item.LastWriteTime).TotalSeconds -gt 60) { return "내용을 읽을 수 없는 잠금(60초 넘게 그대로)" }
        return $null  # 막 쓰는 중일 수 있다 — 다음 차례에 다시 본다
    }
    if ($Lock.pid -eq $PID) { return "이 프로세스(PID $PID)가 남긴 잠금" }  # check는 다시 들어가지 않는다 — 전에 끊긴 실행의 흔적
    $now = Get-ProcStart $Lock.pid
    if ($null -eq $now) { return "PID $($Lock.pid)가 이미 끝남" }
    if ($now -and $Lock.procStart -and $now -ne $Lock.procStart) { return "PID $($Lock.pid)는 다른 프로그램이 다시 씀(시작 시각이 다름)" }
    return $null
}

# 대기열 (https://github.com/reddol18/docflow/issues/246): 잠금 파일만 CreateNew로 다투면 먼저 기다린 쪽이 차례를 받는다는 보장이
# 없다(W51 #185 측정 check가 25분 기다림). 그래서 기다리는 쪽은 잠금 옆 check.queue 폴더에 '<UTC ticks 20자리>-<PID>' 번호표를 두고,
# 자기보다 앞선 살아 있는 번호표가 없을 때만(맨 앞일 때만) 잠금을 잡으려 한다. 잠금을 쥐면 번호표를 지운다 — 다음 사람이 맨 앞이 된다.
# 죽은 PID의 번호표는 잠금과 같은 판단(Get-StaleReason: PID 끝남·PID 재사용·60초 넘게 깨진 내용)으로 치운다.
# 시간 초과·예외·Ctrl+C로 끝나도 finally에서 자기 번호표를 지운다. 잠금 파일 형식·낡은 잠금 처리·Exit-CheckLock은 그대로다.

function Get-CheckQueuePath([string]$LockPath) {
    return [IO.Path]::ChangeExtension($LockPath, ".queue")  # ...\check.lock → ...\check.queue
}

function New-CheckTicket([string]$QueueDir) {
    # 번호표를 만들어 경로를 돌려준다. 내용은 PID 재사용 구별용 {pid, procStart} — Read-CheckLock으로 읽힌다
    New-Item -ItemType Directory -Force $QueueDir | Out-Null
    $b = [Text.UTF8Encoding]::new($false).GetBytes((ConvertTo-Json -Compress -InputObject ([ordered]@{ pid = $PID; procStart = (Get-ProcStart $PID) })))
    for ($i = 1; ; $i++) {
        $path = Join-Path $QueueDir ("{0:D20}-{1}" -f [DateTime]::UtcNow.Ticks, $PID)
        try {
            $fs = [IO.File]::Open($path, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::Read)
            try { $fs.Write($b, 0, $b.Length) } finally { $fs.Dispose() }
            return $path
        } catch {
            if ($i -ge 5) { throw "check 대기열 번호표를 만들지 못함 ($QueueDir): $_" }
            Start-Sleep -Milliseconds 20
        }
    }
}

function Get-CheckTicketsAhead([string]$QueueDir, [string]$Ticket) {
    # 내 번호표보다 앞선 살아 있는 번호표들(앞에서부터). 죽은 PID의 번호표는 여기서 치운다
    $me = Split-Path -Leaf $Ticket
    $ahead = [System.Collections.Generic.List[object]]::new()
    $names = @(Get-ChildItem -LiteralPath $QueueDir -File -ErrorAction SilentlyContinue |
               Where-Object { $_.Name -cmatch '^\d{20}-\d+$' } | ForEach-Object { $_.Name })
    [Array]::Sort($names, [StringComparer]::Ordinal)
    foreach ($n in $names) {
        if ([string]::CompareOrdinal($n, $me) -ge 0) { break }
        $path = Join-Path $QueueDir $n
        $t = Read-CheckLock $path
        if ($null -eq $t) { continue }  # 그 사이 사라짐
        $why = Get-StaleReason $t $path
        if ($why) {
            $again = Read-CheckLock $path
            if ($again -and $again.raw -eq $t.raw) {
                Remove-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
                Write-Host "check 대기열 정리: $why — 그 번호표($n)를 치움"
            }
            continue
        }
        $ahead.Add([pscustomobject]@{ name = $n; pid = $(if ($t.bad) { [int]($n -split '-')[1] } else { $t.pid }) })
    }
    return $ahead.ToArray()
}

function Format-WaitLimit([int]$Sec) {
    if ($Sec % 60) { return "$($Sec)초" }
    return "$($Sec / 60)분"
}

function Enter-CheckLock {
    # 차례(대기열 맨 앞)가 오고 잠금을 쥘 때까지 기다린다. 쥐면 Exit-CheckLock에 넘길 객체, $TimeoutSec이 지나면 throw
    param([Parameter(Mandatory)][string]$LockPath, [string]$Worktree = (Get-Location).Path,
          [int]$TimeoutSec = 1800, [int]$PollMs = 2000)
    $content = ConvertTo-Json -Compress -InputObject ([ordered]@{
            pid = $PID; procStart = (Get-ProcStart $PID); startedAt = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss"); worktree = $Worktree })
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $told = $null; $toldQueue = $null; $vanished = 0
    $queueDir = Get-CheckQueuePath $LockPath
    $ticket = $null
    try {  # 번호표 — 쥐었을 때·시간 초과·예외·Ctrl+C 모두 finally에서 지운다
        $ticket = New-CheckTicket $queueDir
        while ($true) {
            $ahead = @(Get-CheckTicketsAhead -QueueDir $queueDir -Ticket $ticket)
            if ($ahead.Count) {
                $front = "앞에 $($ahead.Count)개, 맨 앞 PID $($ahead[0].pid)"
                if ($sw.Elapsed.TotalSeconds -ge $TimeoutSec) {
                    throw ("!! 다른 check가 $(Format-WaitLimit $TimeoutSec) 넘게 끝나지 않아 멈춥니다 — check 대기열 $front. " +
                           "멈춘 check가 확실하면 그 프로세스를 끝내거나 그 번호표 $(Join-Path $queueDir $ahead[0].name) 를 지우세요 (https://github.com/reddol18/docflow/issues/246)")
                }
                $key = ($ahead | ForEach-Object { $_.name }) -join ","
                if ($toldQueue -ne $key) {  # 앞줄이 바뀌면 다시 한 줄
                    Write-Host "check 대기열에서 차례를 기다립니다 ($front)" -ForegroundColor Yellow
                    $toldQueue = $key
                }
                Start-Sleep -Milliseconds $PollMs
                continue
            }
            try {
                # 없을 때만 만든다(CreateNew) — 두 check가 동시에 와도 하나만 성공
                $fs = [IO.File]::Open($LockPath, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::Read)
                try { $b = [Text.UTF8Encoding]::new($false).GetBytes($content); $fs.Write($b, 0, $b.Length) } finally { $fs.Dispose() }
                return [pscustomobject]@{ path = $LockPath; content = $content; waitedSec = [int]$sw.Elapsed.TotalSeconds }
            } catch {
                if (-not (Test-Path -LiteralPath $LockPath)) {  # 이미 있어서가 아닌 실패(폴더 없음·권한) — 몇 번 겪으면 그대로 실패
                    if (++$vanished -gt 5) { throw "check 잠금 파일을 만들지 못함 ($LockPath): $_" }
                    continue
                }
            }
            $cur = Read-CheckLock $LockPath
            if ($null -eq $cur) { continue }
            $why = Get-StaleReason $cur $LockPath
            if ($why) {
                # 낡은 잠금을 푼다. 지우기 직전에 다시 읽어 그 사이 남이 새로 쥔 잠금은 지우지 않는다
                $again = Read-CheckLock $LockPath
                if ($again -and $again.raw -eq $cur.raw) {
                    Remove-Item -LiteralPath $LockPath -Force -ErrorAction SilentlyContinue
                    Write-Host "check 잠금 정리: $why — 잠금을 풀고 진행"
                }
                continue
            }
            $holder = "PID $($cur.pid), 시작 $($cur.startedAt), worktree $($cur.worktree)"
            if ($cur.bad) { $holder = "잠금 내용을 읽는 중" }
            if ($sw.Elapsed.TotalSeconds -ge $TimeoutSec) {
                throw ("!! 다른 check가 $(Format-WaitLimit $TimeoutSec) 넘게 끝나지 않아 멈춥니다 — 잠금을 쥔 $holder. " +
                       "그 check가 멈춘 것이 확실하면 그 프로세스를 끝내거나 $LockPath 를 지우세요 (https://github.com/reddol18/docflow/issues/223)")
            }
            if (-not $cur.bad -and $told -ne $cur.raw) {  # 쥔 쪽이 바뀌면 다시 한 줄
                Write-Host "다른 check가 돌고 있어 기다립니다 ($holder)" -ForegroundColor Yellow
                $told = $cur.raw
            }
            Start-Sleep -Milliseconds $PollMs
        }
    } finally {
        if ($ticket) {  # 남이 막 읽는 중이면 지우기가 실패할 수 있어 몇 번 다시 — 살아 있는 PID의 번호표가 남으면 뒷사람이 시간 초과까지 기다린다
            for ($i = 0; $i -lt 10 -and (Test-Path -LiteralPath $ticket); $i++) {
                Remove-Item -LiteralPath $ticket -Force -ErrorAction SilentlyContinue
                if (Test-Path -LiteralPath $ticket) { Start-Sleep -Milliseconds 50 }
            }
        }
    }
}

function Exit-CheckLock($Lock) {
    # 내가 쥔 잠금만 푼다 (내용이 다르면 남의 잠금 — 건드리지 않는다)
    if (-not $Lock) { return }
    $cur = Read-CheckLock $Lock.path
    if ($cur -and $cur.raw -eq $Lock.content) { Remove-Item -LiteralPath $Lock.path -Force -ErrorAction SilentlyContinue }
    elseif ($cur) { Write-Host "경고: check 잠금이 다른 실행의 것으로 바뀌어 있어 두고 끝냄 ($($Lock.path))" -ForegroundColor Yellow }
}

# ---------- 3. 불안정 시험 목록 ----------

function Read-FlakyList([string]$Path) {
    # 한 줄에 '<시험> <이슈 URL>' (시험 = pytest node id 또는 함수 이름). '#'로 시작하는 줄·빈 줄은 무시.
    # URL이 없거나 형식이 틀린 줄은 errors로 (그 줄은 쓰지 않는다)
    $issueRe = '^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/issues/\d+$'
    $entries = [System.Collections.Generic.List[object]]::new()
    $errors = [System.Collections.Generic.List[string]]::new()
    if (Test-Path -LiteralPath $Path) {
        $n = 0
        foreach ($line in [IO.File]::ReadAllLines($Path, [Text.Encoding]::UTF8)) {
            $n++
            $t = $line.Trim()
            if (-not $t -or $t.StartsWith("#")) { continue }
            $f = @($t -split '\s+')
            if ($f.Count -ne 2 -or $f[1] -cnotmatch $issueRe) {
                $errors.Add("tests/flaky.txt $($n)번째 줄: '<시험> <이슈 URL(https://github.com/.../issues/번호)>' 형식이 아님 (이슈 URL 필수): $t"); continue
            }
            if ($f[0] -cnotmatch '^[A-Za-z0-9_][A-Za-z0-9_./:\[\]-]*$') { $errors.Add("tests/flaky.txt $($n)번째 줄: 시험 이름 형식이 틀림: $($f[0])"); continue }
            $entries.Add([pscustomobject]@{ test = $f[0]; issue = $f[1]; line = $n })
        }
    }
    return [pscustomobject]@{ entries = $entries.ToArray(); errors = $errors.ToArray() }
}

function Test-FlakyMatch([string]$NodeId, [string]$Entry) {
    # node id 항목(::가 있음)은 그 node id(매개변수 [..] 붙은 것 포함), 이름 항목은 마지막 이름이 같은 시험
    $base = $NodeId -replace '\[.*\]$', ''
    if ($Entry.Contains("::")) { return ($NodeId -ceq $Entry -or $base -ceq $Entry) }
    if (-not $base.Contains("::")) { return $false }  # 모으기 오류(파일 node id)는 어떤 이름과도 맞지 않는다
    return (($base -split '::')[-1] -ceq $Entry)
}

function Get-FlakyDecision {
    # 실패한 node id들 → 다시 돌릴지. 목록 밖 실패가 하나라도 있으면 다시 돌리지 않는다
    param([string[]]$Failed = @(), [object[]]$Entries = @())
    $flaky = [System.Collections.Generic.List[object]]::new()
    $outside = [System.Collections.Generic.List[string]]::new()
    foreach ($id in @($Failed | Where-Object { $_ })) {
        $m = @($Entries | Where-Object { Test-FlakyMatch $id $_.test }) | Select-Object -First 1
        if ($m) { $flaky.Add([pscustomobject]@{ test = $id; issue = $m.issue }) } else { $outside.Add($id) }
    }
    return [pscustomobject]@{ rerun = ($flaky.Count -gt 0 -and $outside.Count -eq 0); flaky = $flaky.ToArray(); outside = $outside.ToArray() }
}

function Get-PytestFailed([string]$CacheDir) {
    # pytest 캐시(v/cache/lastfailed)의 실패 node id들. 실행마다 새 캐시 폴더를 쓰므로 이번 실행 것만 있다
    $f = Join-Path $CacheDir "v\cache\lastfailed"
    if (-not (Test-Path -LiteralPath $f)) { return @() }
    $j = [IO.File]::ReadAllText($f, [Text.Encoding]::UTF8) | ConvertFrom-Json
    if (-not $j) { return @() }
    return @($j.PSObject.Properties | Where-Object { $_.Value } | ForEach-Object { $_.Name })
}

function Invoke-PytestWithFlakyRerun {
    # & $Run <캐시 폴더> <node id 배열> 로 pytest를 부른다($LASTEXITCODE = pytest 종료 코드). 실패(1)가 목록 안 시험뿐이면
    # 그 시험만 한 번 다시 돌린다. 돌려주는 값: code(최종 종료 코드), reruns({test, issue, ok}), errors(목록 형식 오류 — 있으면 code 1)
    param([Parameter(Mandatory)][scriptblock]$Run, [Parameter(Mandatory)][string]$FlakyPath, [string]$CacheDir)
    $own = -not $CacheDir
    if ($own) { $CacheDir = Join-Path ([IO.Path]::GetTempPath()) ("docflow-pytest-" + [IO.Path]::GetRandomFileName()) }
    $list = Read-FlakyList $FlakyPath
    $reruns = @()
    try {
        $global:LASTEXITCODE = 0
        & $Run $CacheDir @() | Out-Host
        $code = $LASTEXITCODE
        if ($code -eq 1) {
            $d = Get-FlakyDecision -Failed (Get-PytestFailed $CacheDir) -Entries $list.entries
            if ($d.rerun) {
                $ids = @($d.flaky | ForEach-Object { $_.test })
                Write-Host "실패가 불안정 시험 목록(tests/flaky.txt) 안 시험뿐 — 그 시험만 한 번 다시 돌린다: $($ids -join ', ')" -ForegroundColor Yellow
                $global:LASTEXITCODE = 0
                & $Run $CacheDir $ids | Out-Host
                $code2 = $LASTEXITCODE
                $still = @(Get-PytestFailed $CacheDir)  # 다시 돌려 통과한 시험은 pytest가 lastfailed에서 지운다
                $reruns = @($d.flaky | ForEach-Object { [pscustomobject]@{ test = $_.test; issue = $_.issue; ok = ($still -notcontains $_.test) } })
                $code = if ($code2 -eq 0 -and -not @($reruns | Where-Object { -not $_.ok }).Count) { 0 } else { 1 }
                Write-Host ("다시 돌린 결과: " + (($reruns | ForEach-Object { "$($_.test) $(if ($_.ok) { '통과' } else { '실패' }) ($($_.issue))" }) -join '; '))
            } elseif (@($d.flaky).Count) {
                Write-Host "목록 밖 실패가 있어 다시 돌리지 않음: $($d.outside -join ', ')" -ForegroundColor Red
            }
        }
        foreach ($e in $list.errors) { Write-Host "!! $e" -ForegroundColor Red }
        if ($list.errors.Count -and ($code -eq 0 -or $code -eq 5)) { $code = 1 }
    } finally {
        if ($own) { Remove-Item -Recurse -Force -LiteralPath $CacheDir -ErrorAction SilentlyContinue }
    }
    return [pscustomobject]@{ code = $code; reruns = $reruns; errors = $list.errors }
}

# ---------- 4. 시험용 PGlite를 빈 포트에 ----------
# check 잠금(2)은 같은 저장소의 worktree끼리만 순서를 세운다. 그래도 고정 포트면 부딪히는 경우가 남는다:
# 끊긴 check가 남긴 PGlite, 손으로 띄운 PGlite(scripts/measure_api_memory.py 등), 다른 클론의 check.
# 남의 서버에 붙으면 연결 한도(4)·표 지우기가 섞여 시험이 줄줄이 오류·시간 초과가 된다 (2026-12-03, 26분에 13%).
#
# 경쟁 조건: 빈 포트를 고른 뒤 띄우기 전에 다른 프로세스가 그 포트를 잡을 수 있다. 그래서 '뜸'은 그 포트에 연결되는지가
# 아니라 그 포트를 LISTEN하는 프로세스가 내가 띄운 프로세스(또는 그 자식)인지로 본다.
#  - 내 프로세스가 먼저 끝남(포트를 못 잡아 종료) → 그 시도를 버리고 다른 포트로
#  - 남의 프로세스가 그 포트를 LISTEN → 내 프로세스(트리)를 끝내고 다른 포트로
#  - 시간 안에 안 뜸 → 끝내고 다른 포트로. $Attempts번 모두 실패하면 throw

function Get-FreeTcpPort {
    # OS에게 127.0.0.1의 빈 포트 하나를 받아 바로 닫는다 (닫은 뒤 남이 잡을 수 있다 — 위 경쟁 조건은 Start-TestPg가 다룬다)
    param([int[]]$Exclude = @())
    for ($i = 0; $i -lt 20; $i++) {
        $l = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
        $l.Start()
        try { $port = ([Net.IPEndPoint]$l.LocalEndpoint).Port } finally { $l.Stop() }
        if ($Exclude -notcontains $port) { return $port }
    }
    throw "빈 포트를 고르지 못함 (제외 $($Exclude -join ','))"
}

function Get-ProcessTreeIds([int]$RootId) {
    # $RootId와 그 자손 PID들 (npx.cmd → cmd → node처럼 실제로 LISTEN하는 것은 자식이다)
    $all = @(Get-CimInstance Win32_Process -Property ProcessId, ParentProcessId -ErrorAction SilentlyContinue)
    $ids = [System.Collections.Generic.HashSet[int]]::new()
    [void]$ids.Add($RootId)
    $grew = $true
    while ($grew) {
        $grew = $false
        foreach ($p in $all) {
            if ($ids.Contains([int]$p.ParentProcessId) -and -not $ids.Contains([int]$p.ProcessId) -and [int]$p.ProcessId -ne [int]$p.ParentProcessId) {
                [void]$ids.Add([int]$p.ProcessId); $grew = $true
            }
        }
    }
    return @($ids)
}

function Get-PortListeners([int]$Port) {
    # 그 포트를 LISTEN하는 PID들 (IPv4·IPv6 모두)
    return @(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue | ForEach-Object { [int]$_.OwningProcess } | Select-Object -Unique)
}

function Stop-TestPg($Process) {
    # 띄운 프로세스와 자식을 끝낸다 (이미 끝났어도 조용히). 실패해도 throw하지 않는다 — finally에서 부른다
    if (-not $Process) { return }
    $prevEap = $ErrorActionPreference
    try {
        $ErrorActionPreference = "Continue"
        taskkill /T /F /PID $Process.Id 2>$null | Out-Null
    } catch { } finally { $ErrorActionPreference = $prevEap; $global:LASTEXITCODE = 0 }
}

function Start-TestPg {
    # & $Starter <포트> 가 띄운 Process를 돌려줘야 한다. 돌려주는 값: process, port, url, attempts, skipped(시도한 다른 포트와 이유)
    param([Parameter(Mandatory)][scriptblock]$Starter, [int]$Attempts = 3, [int]$ReadyTimeoutSec = 90, [int]$PollMs = 300)
    $tried = [System.Collections.Generic.List[object]]::new()
    for ($a = 1; $a -le $Attempts; $a++) {
        $port = Get-FreeTcpPort -Exclude @($tried | ForEach-Object { $_.port })
        $proc = & $Starter $port
        if (-not $proc) { throw "PGlite를 띄우는 명령이 프로세스를 돌려주지 않음" }
        $why = $null
        $returned = $false
        $sw = [Diagnostics.Stopwatch]::StartNew()
        try {  # 기다리는 중 Ctrl+C·예외로 빠져도 띄운 PGlite를 남기지 않는다 — 돌려줄 때만 호출 쪽(check.ps1 finally)에 넘긴다
            while ($true) {
                $owners = Get-PortListeners $port
                if ($owners.Count) {
                    $mine = Get-ProcessTreeIds $proc.Id
                    $other = @($owners | Where-Object { $mine -notcontains $_ })
                    if ($other.Count) { $why = "다른 프로세스(PID $($other -join ','))가 먼저 잡음"; break }
                    $returned = $true
                    return [pscustomobject]@{ process = $proc; port = $port; attempts = $a; skipped = $tried.ToArray()
                                              url = "postgresql://postgres@127.0.0.1:$port/postgres?sslmode=disable" }
                }
                if ($proc.HasExited) { $why = "띄운 프로세스가 끝남(종료 코드 $($proc.ExitCode)) — 포트를 못 잡았을 수 있음"; break }
                if ($sw.Elapsed.TotalSeconds -ge $ReadyTimeoutSec) { $why = "$($ReadyTimeoutSec)초 안에 뜨지 않음"; break }
                Start-Sleep -Milliseconds $PollMs
            }
        } finally {
            if (-not $returned) { Stop-TestPg $proc }
        }
        $tried.Add([pscustomobject]@{ port = $port; why = $why })
        Write-Host "PGlite 포트 $port 실패: $why — $(if ($a -lt $Attempts) { '다른 포트로 다시' } else { '그만' })" -ForegroundColor Yellow
    }
    throw "PGlite가 뜨지 않음 ($($Attempts)번 시도 — $((@($tried | ForEach-Object { "$($_.port) $($_.why)" })) -join '; '))"
}

# ---------- 5. frontend 의존성은 worktree 안 node_modules만 (https://github.com/reddol18/docflow/issues/246) ----------
# W51에 node_modules가 불완전한 worktree에서 'npx next'가 공용 npx 캐시의 next(깨진 SWC 바이너리)를 집어 check가 두 번 실패했다.
# 그래서 check는 worktree frontend/node_modules/.bin의 실행 파일만 부르고(npx를 거치지 않는다), 없으면 깔지 않고 바로 멈춘다.
# npm ci는 공용 npm 캐시를 쓰므로 한 번에 하나 — W51 회고 규칙 A: 컨트롤러만 돌린다(서브에이전트는 돌리지 않는다).

$script:FrontendBins = @("next", "tsc", "eslint")

function Get-FrontendNpmVersion([string]$FrontendDir) {
    # 프런트 이미지의 npm 판 — frontend/Dockerfile ARG NPM_VERSION 한 곳. 못 읽으면 ""
    $df = Join-Path $FrontendDir "Dockerfile"
    if (-not (Test-Path -LiteralPath $df)) { return "" }
    return [regex]::Match([IO.File]::ReadAllText($df, [Text.Encoding]::UTF8), '(?m)^ARG NPM_VERSION=([0-9]+\.[0-9]+\.[0-9]+)\s*$').Groups[1].Value
}

function Get-FrontendInstallCommand([string]$NpmVersion) {
    $v = if ($NpmVersion) { $NpmVersion } else { "<판>" }
    return "npx -y npm@$v ci"
}

function Get-FrontendDepsHint([string]$NpmVersion) {
    # new_worktree.ps1 -NoNpm 끝에 보이는 한 줄
    return "frontend node_modules 없음 — check 전에 컨트롤러가 frontend에서 ``$(Get-FrontendInstallCommand $NpmVersion)``"
}

function Test-FrontendDeps {
    # worktree frontend/node_modules/.bin에 next·tsc·eslint 실행 파일(.cmd)이 모두 있는지.
    # 돌려주는 값: ok, missing(없는 이름들), bin(이름 → 실행 파일 경로, ok일 때 그대로 부른다), message(ok가 아니면 고칠 명령 포함)
    param([Parameter(Mandatory)][string]$FrontendDir, [string]$NpmVersion)
    $binDir = Join-Path $FrontendDir "node_modules\.bin"
    $bin = [ordered]@{}
    $missing = [System.Collections.Generic.List[string]]::new()
    foreach ($n in $script:FrontendBins) {
        $p = Join-Path $binDir "$n.cmd"
        if (Test-Path -LiteralPath $p -PathType Leaf) { $bin[$n] = $p } else { $missing.Add($n) }
    }
    $message = $null
    if ($missing.Count) {
        $what = if (-not (Test-Path -LiteralPath (Join-Path $FrontendDir "node_modules"))) { "frontend/node_modules 없음" }
                else { "frontend/node_modules 불완전 (.bin에 $($missing -join ', ') 없음)" }
        $message = ("!! $what — 공용 npx 캐시로 넘어가지 않고 멈춥니다. 컨트롤러가 frontend 폴더에서 " +
                    "``$(Get-FrontendInstallCommand $NpmVersion)``를 돌린 뒤 다시 check하세요 " +
                    "(check는 깔지 않는다, 서브에이전트는 npm·npx를 돌리지 않는다 — https://github.com/reddol18/docflow/issues/246)")
    }
    return [pscustomobject]@{ ok = ($missing.Count -eq 0); missing = $missing.ToArray(); bin = $bin; message = $message }
}