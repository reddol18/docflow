<#
로컬 검사 (CI 0층을 이 PC에서). LLM·외부 API 호출 없음(토큰 0).
https://github.com/reddol18/docflow/issues/24 , https://github.com/reddol18/docflow/issues/25

  .\scripts\check.ps1            # 전부
  .\scripts\check.ps1 -Quick     # semgrep·trivy·osv 빼고 (커밋 전 빠르게)
  .\scripts\check.ps1 -Skip frontend,pg

검사                                   막음(실패 시 종료 코드 1)
  frontend   worktree node_modules/.bin(next·tsc·eslint) 확인 → 이미지 npm(Dockerfile ARG NPM_VERSION)으로 lock 확인 → next typegen → tsc → eslint → node --test(tls-proxy·sso)  예
  ruff       보안 규칙(S) 포함                 예
  lock       requirements.txt 판이 lock과 같은지·해시 있는지  예
  pytest     실제 Postgres(PGlite) 시험 포함  예
  gitleaks   커밋 이력의 비밀값                예
  osv        의존성 취약점 (osv-scanner.toml)  예
  semgrep    정적 분석 (OWASP·Python·TS)       예
  trivy      k8s·Dockerfile 설정 (HIGH 이상)   예 (issues/29부터)

필요한 것: node(npx), uv(uvx), worktree의 frontend/node_modules — check는 깔지 않는다. 없거나 불완전(.bin에 next·tsc·eslint 중
하나라도 없음)하면 frontend 단계가 공용 npx 캐시로 넘어가지 않고 바로 실패하며 고칠 명령(frontend 폴더에서 npx -y npm@<NPM_VERSION> ci)을
보인다. 그 명령과 check 실행은 컨트롤러만, 한 번에 하나 (W51 회고 규칙 A, https://github.com/reddol18/docflow/issues/246 —
서브에이전트는 check.ps1·npm ci·npx를 돌리지 않는다). next·tsc·eslint는 npx가 아니라 node_modules/.bin 경로로 부른다. gitleaks·osv-scanner·trivy는 처음에 받아 %LOCALAPPDATA%\docflow-tools에 두고
scripts/tool_pins.txt에 고정한 SHA256으로 확인한다 — 받을 때 자산, 부를 때마다 실행 파일. 다르면 실행하지 않고 그 검사 실패
(https://github.com/reddol18/docflow/issues/46).
끝에 PR 본문 '테스트' 칸에 붙일 요약을 출력한다.

commit status (https://github.com/reddol18/docflow/issues/85): 끝에서 `scripts/gate_status.py`가 조건을 보고 HEAD에
docflow/local-check(success)를 올린다 — 막는 검사 모두 통과, 건너뜀 없음(코드 없는 PR만 osv·semgrep·trivy 허용),
시작·끝 모두 커밋 안 된 변경 없음, HEAD가 그대로이고 push돼 있을 때만. 실패·건너뜀·변경 있음이면 올리지 않는다.
main ruleset이 이 status를 병합 필수 조건으로 건다. 올리지 않으려면 -NoStatus.
종료 코드는 검사 결과만 따른다 (status를 올렸든 못 올렸든 같다).

실행 기록 (https://github.com/reddol18/docflow/issues/55): 매 실행 끝에 커밋하지 않는(.gitignore /logs/) `logs/check_runs.jsonl`에
JSON 한 줄을 덧붙인다 — 시각·브랜치·커밋·커밋 안 된 변경 여부·검사별 pass/fail/skip만 (경로·환경 변수·출력은 넣지 않는다).
워크트리에서 돌려도 본 저장소(git common dir의 부모) 한 파일에 모인다. `scripts/weekly_metrics.py`가 브랜치별 첫 실행을 센다.
기록을 못 써도 경고만 하고 검사 결과(종료 코드)는 그대로.

환경 때문에 막히지 않게 (https://github.com/reddol18/docflow/issues/223, 도우미는 scripts/lib/check_env.ps1):
- 시작에 작업 폴더 드라이브 여유가 기준(15GB, DOCFLOW_MIN_FREE_GB) 미만이면 검사하지 않고 멈춘다(종료 코드 1, 실행 기록 안 남김).
- 잠금: git 공통 폴더 안 check.lock — 모든 worktree(와 deploy.ps1 안의 check)가 한 번에 하나만 돈다. 이미 돌고 있으면
  '다른 check가 돌고 있어 기다립니다 (PID, 시작 시각, worktree)' 한 줄을 보이고 최대 30분 기다린다(넘으면 실패). 잠금의 PID가 죽었으면
  풀고 진행. 정상·예외·Ctrl+C 종료 모두 finally에서 푼다.
  기다리는 check는 잠금 옆 check.queue 폴더에 번호표(<UTC ticks>-<PID>)를 두고 기다린 순서대로 잡는다(https://github.com/reddol18/docflow/issues/246) —
  앞에 기다리는 check가 있으면 'check 대기열에서 차례를 기다립니다 (앞에 N개, 맨 앞 PID)' 한 줄. 죽은 PID의 번호표는 치우고,
  시간 초과·예외·Ctrl+C에도 자기 번호표를 지운다.
- pytest의 시험용 PGlite는 빈 포트에 띄운다(https://github.com/reddol18/docflow/issues/185, Start-TestPg). 잠금은 같은 저장소의
  worktree끼리만 막으므로, 끊긴 check가 남긴 PGlite·손으로 띄운 PGlite·다른 클론과도 부딪히지 않게. 남이 먼저 잡으면 다른 포트로 다시.
- pytest 실패가 tests/flaky.txt 안 시험뿐이면 그 시험만 한 번 다시 돌리고, 요약 표 pytest 칸과 실행 기록 reruns에 남긴다.
#>
param(
    [switch]$Quick,
    [string[]]$Skip = @(),
    [switch]$NoStatus
)
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
$tools = Join-Path $env:LOCALAPPDATA "docflow-tools"
$V = @{ semgrep = "1.180.0"; ruff = "0.14.3"  # gitleaks·osv·trivy는 scripts/tool_pins.txt (버전·해시)
        pglite = "0.5.14"; pgliteSocket = "0.2.17" }  # 프런트 이미지의 npm 판은 frontend/Dockerfile ARG NPM_VERSION 한 곳 (frontend 단계가 읽는다)
$Skip = @($Skip | ForEach-Object { $_ -split "," } | ForEach-Object { $_.Trim() } | Where-Object { $_ })  # -File로 부르면 "a,b"가 한 문자열로 온다
if ($Quick) { $Skip += "osv", "semgrep", "trivy" }
$env:PYTHONUTF8 = "1"
$results = [System.Collections.Generic.List[object]]::new()
$reruns = [System.Collections.Generic.List[object]]::new()  # 불안정 시험 다시 돌림 {test, issue, ok} (issues/223)

function Step([string]$name, [bool]$blocking, [scriptblock]$body) {
    if ($Skip -contains $name) { $results.Add([pscustomobject]@{ name = $name; ok = $null; blocking = $blocking; sec = 0 }); return }
    Write-Host "`n== $name" -ForegroundColor Cyan
    $t = [Diagnostics.Stopwatch]::StartNew()
    $ok = $true
    try { & $body; if ($LASTEXITCODE) { $ok = $false } } catch { Write-Host $_ -ForegroundColor Red; $ok = $false }
    $results.Add([pscustomobject]@{ name = $name; ok = $ok; blocking = $blocking; sec = [int]$t.Elapsed.TotalSeconds })
}

# 버전·해시는 scripts/tool_pins.txt 한 곳에 고정한다 (https://github.com/reddol18/docflow/issues/46).
# 릴리스의 체크섬 파일은 받지 않는다(자산과 같은 출처). 받을 때는 자산 해시, 받아 둔 실행 파일은 부를 때마다 실행 파일 해시를 본다.
# 무결성 실패(해시 불일치·고정 파일 형식)는 '!! 검사 도구 무결성 실패'로 시작해 일반 실패(받기 실패 등)와 구별한다.
function Get-Pin([string]$name, [string]$platform = "windows-x64") {
    $pins = Join-Path $PSScriptRoot "tool_pins.txt"
    $bad = "!! 검사 도구 무결성 실패: tool_pins.txt $name $platform"
    $rows = @(Get-Content -Encoding UTF8 $pins | Where-Object { $_ -and $_ -notmatch '^\s*#' } | ForEach-Object {
            $f = $_.Trim() -split '\s+'
            [pscustomobject]@{ name = $f[0]; platform = $f[2]; n = $f.Count; ver = $f[1]; repo = $f[3]; asset = $f[4]
                               assetSha = $f[5]; exe = $f[6]; exeSha = $f[7] }
        } | Where-Object { $_.name -eq $name -and $_.platform -eq $platform })
    if ($rows.Count -ne 1 -or $rows[0].n -ne 8) { throw "$bad 줄이 하나(8칸)여야 합니다 ($($rows.Count)개)" }
    $p = $rows[0]
    # 칸 형식: 경로·URL에 들어가는 칸은 영숫자로 시작하는 [A-Za-z0-9._-]만 (옵션·경로 이탈 막기), 해시는 소문자 64자리
    $nameRe = '^[A-Za-z0-9][A-Za-z0-9._-]*$'
    foreach ($v in $p.ver, $p.asset, $p.exe) { if ($v -cnotmatch $nameRe) { throw "$bad 칸 형식이 틀림: $v" } }
    if ($p.repo -cnotmatch '^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$') { throw "$bad 저장소 형식이 틀림: $($p.repo)" }
    foreach ($h in $p.assetSha, $p.exeSha) { if ($h -cnotmatch '^[0-9a-f]{64}$') { throw "$bad 해시 형식이 틀림" } }
    $p.assetSha = $p.assetSha.ToUpper(); $p.exeSha = $p.exeSha.ToUpper()  # Get-FileHash는 대문자
    $p
}

function Get-Tool([string]$name) {
    $p = Get-Pin $name
    $toolsDir = $tools
    if ($env:DOCFLOW_TOOLS_DIR -and $env:DOCFLOW_TOOLS_DIR -ne $tools) {  # 시험용으로 바꿀 수 있다 — 바꿨으면 늘 보인다
        $toolsDir = $env:DOCFLOW_TOOLS_DIR
        Write-Host "경고: 검사 도구를 기본값이 아닌 곳에서 씀 (DOCFLOW_TOOLS_DIR=$toolsDir)" -ForegroundColor Yellow
    }
    $dir = Join-Path $toolsDir "$name-$($p.ver)"
    $path = Join-Path $dir $p.exe
    if (-not (Test-Path $path)) {
        # 임시 폴더에 받아 풀고, 실행 파일 해시까지 맞으면 제자리로 옮긴다 (중간에 끊기면 제자리에 없으니 다음에 다시 받는다)
        $new = Join-Path $toolsDir ".$name-new-$([IO.Path]::GetRandomFileName())"
        New-Item -ItemType Directory -Force $new | Out-Null
        try {
            $a = Join-Path $new $p.asset
            Invoke-WebRequest "https://github.com/$($p.repo)/releases/download/v$($p.ver)/$($p.asset)" -OutFile $a -UseBasicParsing
            $got = (Get-FileHash $a -Algorithm SHA256).Hash
            if ($got -ne $p.assetSha) { throw "!! 검사 도구 무결성 실패: $($p.asset) 해시가 tool_pins.txt와 다름 (받은 $got) — 받지 않고 멈춤" }
            $x = Join-Path $new "x"
            if ($p.asset -like "*.zip") { Expand-Archive -Force $a $x } else { New-Item -ItemType Directory $x | Out-Null; Move-Item $a (Join-Path $x $p.exe) }
            $e = Join-Path $x $p.exe
            if (-not (Test-Path $e)) { throw "$($p.asset) 안에 $($p.exe)가 없음" }
            $got = (Get-FileHash $e -Algorithm SHA256).Hash
            if ($got -ne $p.exeSha) { throw "!! 검사 도구 무결성 실패: $($p.asset) 안 $($p.exe) 해시가 tool_pins.txt와 다름 ($got) — 받지 않고 멈춤" }
            New-Item -ItemType Directory -Force $dir | Out-Null
            # 같은 드라이브 안 이름 바꾸기. 실패해도 그 사이 다른 실행이 제자리에 놓았으면 아래 해시 확인으로 간다
            try { Move-Item $e $path -ErrorAction Stop } catch { if (-not (Test-Path $path)) { throw } }
        } finally { Remove-Item -Recurse -Force $new -ErrorAction SilentlyContinue }
    }
    # 받아 둔 실행 파일도 매번 (바뀌었으면 지우지 않고 멈춘다 — 무엇이 바뀌었는지 볼 수 있게)
    $got = (Get-FileHash $path -Algorithm SHA256).Hash
    if ($got -ne $p.exeSha) { throw "!! 검사 도구 무결성 실패: $path 해시가 tool_pins.txt와 다름 ($got) — 실행하지 않음. 확인 뒤 $dir 를 지우면 다시 받는다" }
    return $path
}

# 디스크 여유 → 잠금 (https://github.com/reddol18/docflow/issues/223). 기다렸으면 그 사이 줄었을 수 있어 여유를 한 번 더 본다
. (Join-Path $PSScriptRoot "lib\check_env.ps1")
try { Test-DiskFree -Path $root -What "검사를" | Out-Null } catch { Write-Host $_ -ForegroundColor Red; exit 1 }
$lock = $null
try {
    $lock = Enter-CheckLock -LockPath (Get-CheckLockPath $root) -Worktree $root
    if ($lock.waitedSec -gt 0) { Test-DiskFree -Path $root -What "검사를" | Out-Null }
} catch { Exit-CheckLock $lock; Write-Host $_ -ForegroundColor Red; exit 1 }
try {  # 잠금 — 끝의 finally에서 푼다 (아래 본문은 diff를 줄이려 들여쓰기를 그대로 둔다)

Push-Location $root
try {
    $fullSha = (git rev-parse HEAD).Trim()
    $sha = $fullSha.Substring(0, 7)
    $branch = "$(git rev-parse --abbrev-ref HEAD)".Trim()  # 떨어진 HEAD면 "HEAD"
    $commonDir = "$(git rev-parse --git-common-dir)".Trim()
    $porcelain = git status --porcelain
    $dirty = [bool]$porcelain -or [bool]$LASTEXITCODE  # git status가 실패하면 변경 있음으로 본다 (status 안 올림)

    Step "frontend" $true {
        Push-Location frontend
        try {
            # 의존성 확인(아래) 다음 lock 확인: 프런트 이미지의 npm 판으로 'npm ci'가 lock을 받는지 — npm 판마다 lock 검사가 달라 이 PC의 npm(11.6.2)은
            # 통과하고 이미지 빌드만 실패한 적이 있다 (https://github.com/reddol18/docflow/issues/48). 판은 frontend/Dockerfile의
            # ARG NPM_VERSION 한 곳(빌드가 이미지 npm과 같은지 확인한다), package.json devEngines도 같아야 한다.
            # --dry-run: node_modules·lock을 건드리지 않는다(2026-11-10 확인). 이미지와 같은 플랫폼(linux x64 musl)으로 푼다
            $npmVer = Get-FrontendNpmVersion (Get-Location).Path
            if (-not $npmVer) { Write-Host "frontend/Dockerfile에서 ARG NPM_VERSION=<판>을 읽지 못함" -ForegroundColor Red; $global:LASTEXITCODE = 1; return }
            # worktree 안 의존성만 (https://github.com/reddol18/docflow/issues/246, W51 회고 규칙 A): node_modules/.bin에 next·tsc·eslint가
            # 없으면 공용 npx 캐시로 넘어가지 않고 여기서 멈춘다 — 깔지도 않는다(npm ci는 컨트롤러가, 한 번에 하나). 네트워크 전에 본다
            $fe = Test-FrontendDeps -FrontendDir (Get-Location).Path -NpmVersion $npmVer
            if (-not $fe.ok) { Write-Host $fe.message -ForegroundColor Red; $global:LASTEXITCODE = 1; return }
            $devEng = (Get-Content -Raw -Encoding UTF8 package.json | ConvertFrom-Json).devEngines.packageManager
            if (-not $devEng -or $devEng.name -ne "npm" -or $devEng.version -ne $npmVer) {
                Write-Host "frontend/package.json devEngines.packageManager가 npm $npmVer(Dockerfile)과 다름" -ForegroundColor Red; $global:LASTEXITCODE = 1; return
            }
            $out = cmd /c "npx -y npm@$npmVer ci --dry-run --ignore-scripts --no-audit --no-fund --registry=https://registry.npmjs.org/ --os=linux --cpu=x64 --libc=musl 2>&1"
            $lockCode = $LASTEXITCODE
            if ($lockCode) {
                $out | Select-Object -Last 15 | ForEach-Object { Write-Host $_ }
                if ($out -match 'EUSAGE|in sync') {
                    Write-Host "lock 불일치 — frontend 폴더에서 npx npm@$npmVer install --package-lock-only" -ForegroundColor Red
                } else { Write-Host "npm 실행 실패(네트워크?) — 위 출력 확인" -ForegroundColor Red }
                $global:LASTEXITCODE = $lockCode; return
            }
            Write-Host "lock 확인: npm $npmVer ci (linux x64 musl) 통과"
            # npx가 아니라 worktree의 실행 파일 경로로 부른다 — 캐시로 넘어갈 길이 없다
            & $fe.bin.next typegen | Out-Null; if ($LASTEXITCODE) { return }
            & $fe.bin.tsc --noEmit; if ($LASTEXITCODE) { return }
            & $fe.bin.eslint src; if ($LASTEXITCODE) { return }
            node --test tls-proxy.test.mjs src/lib/sso.test.mjs src/lib/readonly.test.mjs  # 읽기 전용 공개에서 막는 요청 (https://github.com/reddol18/docflow/issues/131), web 파드 TLS 종단 (https://github.com/reddol18/docflow/issues/48), 로그인 SSO 버튼 판단 (https://github.com/reddol18/docflow/issues/39)
        } finally { Pop-Location }
    }

    Step "ruff" $true { uvx --quiet "ruff@$($V.ruff)" check . --output-format concise }

    # 이미지는 requirements.lock으로 설치한다 — requirements.txt만 바꾸고 lock을 안 만들면 여기서 막는다 (https://github.com/reddol18/docflow/issues/33)
    Step "lock" $true { uv run --quiet --no-project python -I scripts/lock_hashes.py --check requirements.txt requirements.lock }

    Step "pytest" $true {
        $pg = $null
        if ($Skip -notcontains "pg") {
            # 실제 Postgres 엔진(PGlite, WASM)을 잠깐 띄워 리포트 SQL 시험을 돌린다. 포트는 고정하지 않고 빈 포트를 고른다
            # (https://github.com/reddol18/docflow/issues/185) — 남은 PGlite·손으로 띄운 PGlite·다른 클론과 부딪히지 않게.
            # 고른 뒤 남이 먼저 잡으면 다른 포트로 다시 (Start-TestPg, scripts/lib/check_env.ps1)
            $started = Start-TestPg -Starter {
                param($port)
                Start-Process -PassThru -WindowStyle Hidden npx.cmd -ArgumentList @(
                    "-y", "-p", "@electric-sql/pglite@$($V.pglite)", "-p", "@electric-sql/pglite-socket@$($V.pgliteSocket)",
                    "pglite-server", "--port=$port", "--max-connections=4")
            }
            $pg = $started.process
            Write-Host "PGlite: 127.0.0.1:$($started.port) (시도 $($started.attempts)번)"
            $env:TEST_PG_URL = $started.url
            $env:TEST_PG_NO_PREPARE = "1"  # PGlite 소켓 서버는 prepared statement 재사용에 약하다
        }
        $code = 1
        try {
            # 버전은 requirements-test.txt (앱을 불러와 경로 보호를 시험할 만큼, OCR 제외)
            # 실패가 tests/flaky.txt(알려진 불안정 시험, 이슈 URL 필수) 안 시험뿐이면 그 시험만 한 번 다시 돌린다 — 목록 밖 실패가 섞이면 그대로 실패
            # (https://github.com/reddol18/docflow/issues/223). 실패 목록은 실행마다 새 pytest 캐시 폴더의 lastfailed에서 읽는다
            $py = Invoke-PytestWithFlakyRerun -FlakyPath (Join-Path $root "tests\flaky.txt") -Run {
                param($cache, $tests)
                uv run --quiet --no-project --with-requirements requirements-test.txt python -m pytest -q -o "cache_dir=$cache" @tests
            }
            foreach ($x in $py.reruns) { $reruns.Add($x) }
            $code = $py.code
            if ($code -eq 5) { Write-Host "(모은 시험 없음 — 통과로 본다)"; $code = 0 }
        } finally {
            Remove-Item Env:TEST_PG_URL, Env:TEST_PG_NO_PREPARE -ErrorAction SilentlyContinue
            Stop-TestPg $pg  # 시험이 실패·예외로 끝나도 PGlite(자식 node 포함)를 끝낸다
            $global:LASTEXITCODE = $code  # taskkill의 종료 코드가 시험 결과를 덮지 않게
        }
    }

    Step "gitleaks" $true {
        $gl = Get-Tool gitleaks
        & $gl git . --no-banner --redact
    }

    Step "osv" $true {
        $osv = Get-Tool osv
        # --no-resolve: requirements.lock은 이미지에 깔리는 전체 목록(해시 포함)이라 다시 풀지 않는다 (풀면 setuptools 거짓 경보)
        # requirements.txt도 함께 본다 (lock 단계가 둘의 판이 같은지 막지만, 예전에 PyJWT 2.10.1이 lock에 없어 지나간 적이 있다)
        # eval/synth/requirements.txt: 합성 기록물 생성기(개발 PC 전용)의 직접 의존성만 — augraphy 간접 의존성은 고정 안 됨 (https://github.com/reddol18/docflow/issues/139)
        & $osv scan source --no-resolve --config osv-scanner.toml --lockfile requirements.txt:requirements.lock `
            --lockfile requirements.txt:requirements.txt --lockfile requirements.txt:requirements-test.txt `
            --lockfile requirements.txt:eval/synth/requirements.txt --lockfile requirements.txt:eval/answer/requirements.lock `
            --lockfile frontend/package-lock.json --lockfile eval/promptfoo/package-lock.json   # 평가 하네스(개발 PC 전용) 의존성
    }

    Step "semgrep" $true {
        $env:SEMGREP_SEND_METRICS = "off"
        # k8s 매니페스트도 본다 (권한 상승·root 실행 규칙, https://github.com/reddol18/docflow/issues/29)
        uvx --quiet "semgrep@$($V.semgrep)" scan --metrics=off --error --quiet --config p/python --config p/typescript `
            --config p/owasp-top-ten --exclude sim --severity ERROR --severity WARNING
    }

    Step "trivy" $true {
        $tv = Get-Tool trivy
        # 빌드 산출물은 건너뛴다 (next dev가 .next 안 파일을 잠가 두면 스캔이 멈춘다)
        & $tv config --quiet --severity HIGH,CRITICAL --exit-code 1 --skip-dirs frontend/node_modules --skip-dirs frontend/.next .
    }
} finally {
    Pop-Location
}

$failed = @($results | Where-Object { $_.blocking -and $_.ok -eq $false })
# 막지 않는 Step은 없다(trivy는 issues/29부터 막음) — 생기면 `Step 이름 $false`로 두고 merge_gate.REPORT_ONLY에도 넣는다
# (시험이 둘이 같은지 확인한다). 그 실패는 '실패 (보고만)'으로 적어 merge_gate가 막지 않게 한다 (issues/106)
$mark = { param($r) if ($null -eq $r.ok) { "건너뜀" } elseif ($r.ok) { "통과" } elseif (-not $r.blocking) { "실패 (보고만)" } else { "**실패**" } }
Write-Host "`n---- PR '테스트' 칸에 붙일 요약 ----"
$at = "{0:yyyy-MM-dd HH:mm}" -f (Get-Date)
Write-Host ("로컬 검사 ``scripts/check.ps1`` — 커밋 ``{0}``{1}, {2}" -f $sha, $(if ($dirty) { " + 커밋 안 된 변경" } else { "" }), $at)
Write-Host "| 검사 | 결과 | 초 |"
Write-Host "|---|---|---|"
# 불안정 시험을 다시 돌렸으면 pytest 칸에 적는다 (칸은 '통과'/'**실패**'로 시작 그대로 — merge_gate가 앞머리로 판정)
$rerunNote = if ($reruns.Count) { " (불안정 시험 다시 돌림: " + (($reruns | ForEach-Object { "$($_.test) $(if ($_.ok) { '통과' } else { '실패' }) $($_.issue)" }) -join "; ") + ")" } else { "" }
foreach ($r in $results) { Write-Host ("| {0} | {1}{2} | {3} |" -f $r.name, (& $mark $r), $(if ($r.name -eq "pytest") { $rerunNote } else { "" }), $r.sec) }
if ($failed.Count) { Write-Host "`n실패: $($failed.name -join ', ')" -ForegroundColor Red }
else { Write-Host "`n막는 검사 모두 통과" -ForegroundColor Green }

# 실행 기록 한 줄 (https://github.com/reddol18/docflow/issues/55) — 위 머리말 참고
try {
    $states = [ordered]@{}
    foreach ($r in $results) { $states[$r.name] = if ($null -eq $r.ok) { "skip" } elseif ($r.ok) { "pass" } else { "fail" } }
    $entry = [ordered]@{
        at      = (Get-Date).ToString("yyyy-MM-dd'T'HH':'mm':'sszzz", [Globalization.CultureInfo]::InvariantCulture)
        branch  = $branch
        commit  = $fullSha
        dirty   = $dirty
        quick   = [bool]$Quick
        skip    = @($Skip | Where-Object { $_ -cmatch '^[A-Za-z0-9_-]{1,32}$' } | Select-Object -Unique)  # 옵션 이름만 (pg 등)
        results = $states
        reruns  = @($reruns | ForEach-Object { [ordered]@{ test = $_.test; issue = $_.issue; ok = $_.ok } })  # 불안정 시험 다시 돌림 (issues/223)
        ok      = ($failed.Count -eq 0)
    }
    if (-not $commonDir) { throw "git rev-parse --git-common-dir 실패" }  # 비면 저장소 밖(부모 폴더)에 쓰게 된다
    # 본 저장소에서는 상대 경로(.git), 워크트리에서는 절대 경로가 온다
    $commonAbs = if ([IO.Path]::IsPathRooted($commonDir)) { $commonDir } else { Join-Path $root $commonDir }
    $logDir = Join-Path (Split-Path ([IO.Path]::GetFullPath($commonAbs)) -Parent) "logs"
    New-Item -ItemType Directory -Force $logDir | Out-Null
    $line = ConvertTo-Json -InputObject $entry -Compress -Depth 3
    [IO.File]::AppendAllText((Join-Path $logDir "check_runs.jsonl"), $line + "`n", [Text.UTF8Encoding]::new($false))
    Write-Host "실행 기록: logs/check_runs.jsonl ($branch)"
} catch {
    Write-Host "실행 기록을 못 씀 (검사 결과는 그대로): $_" -ForegroundColor Yellow
}

# commit status docflow/local-check — 올릴지는 gate_status.py가 정한다 (실패여도 넘겨서 '올리지 않음' 이유를 보인다)
if ($NoStatus) {
    Write-Host "(-NoStatus: commit status 올리지 않음)"
} else {
    $stArgs = @("--start-sha", $fullSha, "--at", $at)
    if ($dirty) { $stArgs += "--start-dirty" }
    foreach ($r in $results) {
        $state = if ($null -eq $r.ok) { "skip" } elseif ($r.ok) { "pass" } else { "fail" }
        $stArgs += "--result", ("{0}={1}" -f $r.name, $state)  # 막는 검사인지는 gate_status가 merge_gate.CHECKS로 정한다
    }
    foreach ($s in $Skip) { if (@($results.name) -notcontains $s) { $stArgs += "--skip-opt", $s } }  # 예: pg
    $prevEnc = [Console]::OutputEncoding
    $prevEap = $ErrorActionPreference
    $stCode = -1
    try {
        # stderr 한 줄·uv 오류가 검사 결과(종료 코드)를 바꾸지 않게 감싼다
        $ErrorActionPreference = "Continue"
        [Console]::OutputEncoding = [Text.Encoding]::UTF8
        Push-Location $root
        try {
            uv run --quiet --no-project python -I scripts/gate_status.py local-check @stArgs | ForEach-Object { Write-Host $_ }
            $stCode = $LASTEXITCODE
        } finally { Pop-Location }
    } catch {
        Write-Host "gate_status 실행 오류: $_" -ForegroundColor Yellow
    } finally {
        [Console]::OutputEncoding = $prevEnc
        $ErrorActionPreference = $prevEap
    }
    switch ($stCode) {
        0 { Write-Host "commit status: 올림 (docflow/local-check = success)" -ForegroundColor Green }
        1 { Write-Host "commit status: 올리지 않음 (이유는 바로 위 줄)" -ForegroundColor Yellow }
        default { Write-Host "commit status: 올리기 실패 (종료 코드 $stCode) — 검사 결과는 그대로" -ForegroundColor Yellow }
    }
}
} finally { Exit-CheckLock $lock }  # 잠금 풀기 — 정상·예외·Ctrl+C 모두
if ($failed.Count) { exit 1 }
exit 0
