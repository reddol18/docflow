<#
새 worktree 만들기 (https://github.com/reddol18/docflow/issues/223, W50 회고 결정 A) — 디스크 여유 확인 → git worktree add → frontend npm ci.
W50에 worktree마다 npm ci로 E:가 차서 check가 막혔다. 만들기 전에 그 드라이브 여유가 기준(15GB, scripts/lib/check_env.ps1
Get-MinFreeGB 한 곳 — 시험에서만 DOCFLOW_MIN_FREE_GB로 바꿈) 미만이면 아무것도 하지 않고 멈춘다(종료 코드 1).

  .\scripts\new_worktree.ps1 w51-223 -Branch feat/223-check-env              # <본 저장소 옆>\wt\w51-223, origin/main에서
  .\scripts\new_worktree.ps1 w51-223 -Branch feat/x -Base origin/main -NoNpm  # npm ci 건너뜀 (frontend 검사 안 할 때)
  .\scripts\new_worktree.ps1 x -Branch feat/x -Path E:\somewhere\x

- 기본 위치: 본 저장소(git common dir의 부모) 옆 wt\<이름> — 원본 클론 밖에 둔다 (W49 규칙 A: 하위 작업은 자기 worktree에만 쓴다).
- 먼저 git fetch origin (-NoFetch로 건너뜀) 뒤 -Base(기본 origin/main)에서 새 브랜치를 추적 없이(--no-track) 만든다 —
  upstream이 origin/main으로 잡히면 'git push'가 main을 노린다. 첫 push는 git push -u origin <브랜치>.
- frontend npm ci: scripts/check.ps1 frontend 단계는 깔지 않고, worktree node_modules가 없거나 불완전하면 바로 실패한다
  (https://github.com/reddol18/docflow/issues/246) — 여기서 미리 깐다(여유 확인 뒤). -NoNpm이면 끝에
  'frontend node_modules 없음 — check 전에 컨트롤러가 frontend에서 `npx -y npm@<판> ci`' 한 줄을 보인다(판은 frontend/Dockerfile ARG NPM_VERSION).
  W51 회고 규칙 A: npm ci·check는 컨트롤러만 — 서브에이전트에게 줄 worktree는 -NoNpm으로 만들지 말거나 컨트롤러가 깔아 둔다.
  pytest는 uv 공용 캐시(uv run --with-requirements)를 써서 worktree마다 깔 것이 없다.
#>
param(
    [Parameter(Mandatory)][string]$Name,
    [Parameter(Mandatory)][string]$Branch,
    [string]$Base = "origin/main",
    [string]$Path,
    [switch]$NoNpm,
    [switch]$NoFetch
)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "lib\check_env.ps1")
if ($Name -cnotmatch '^[A-Za-z0-9][A-Za-z0-9._-]*$') { Write-Host "이름은 영숫자로 시작하는 [A-Za-z0-9._-]만: '$Name'" -ForegroundColor Red; exit 1 }
$repo = Split-Path $PSScriptRoot -Parent
if (-not $Path) {
    $common = "$(git -C $repo rev-parse --git-common-dir)".Trim()
    if ($LASTEXITCODE -or -not $common) { Write-Host "git rev-parse --git-common-dir 실패" -ForegroundColor Red; exit 1 }
    $abs = if ([IO.Path]::IsPathRooted($common)) { $common } else { Join-Path $repo $common }
    $main = Split-Path ([IO.Path]::GetFullPath($abs)) -Parent  # 본 저장소
    $Path = Join-Path (Split-Path $main -Parent) "wt\$Name"
}
$Path = [IO.Path]::GetFullPath($Path)
if (Test-Path -LiteralPath $Path) { Write-Host "이미 있음: $Path" -ForegroundColor Red; exit 1 }

# 맨 먼저 디스크 여유 — 모자라면 git·npm 어느 것도 부르지 않는다
try { Test-DiskFree -Path $Path -What "worktree를 만들지 않고" | Out-Null } catch { Write-Host $_ -ForegroundColor Red; exit 1 }

if (-not $NoFetch) {
    git -C $repo fetch origin
    if ($LASTEXITCODE) { Write-Host "git fetch origin 실패 — 오프라인이면 -NoFetch" -ForegroundColor Red; exit 1 }
}
git -C $repo worktree add --no-track -b $Branch $Path $Base
if ($LASTEXITCODE) { Write-Host "git worktree add 실패" -ForegroundColor Red; exit 1 }

if (-not $NoNpm) {
    Push-Location (Join-Path $Path "frontend")
    try {
        npm ci --no-audit --no-fund
        if ($LASTEXITCODE) { Write-Host "frontend npm ci 실패 — worktree는 만들어 둠 ($Path). 공간·네트워크 확인 뒤 frontend 폴더에서 npm ci" -ForegroundColor Red; exit 1 }
    } finally { Pop-Location }
}

# 만든 뒤 여유도 보인다 (모자라졌으면 경고만 — 만든 것은 그대로)
try { Test-DiskFree -Path $Path -What "다음 작업을" | Out-Null } catch { Write-Host "경고: $_" -ForegroundColor Yellow }
Write-Host "worktree 만듦: $Path (브랜치 $Branch, 기준 $Base). 첫 push: git push -u origin $Branch" -ForegroundColor Green
if ($NoNpm) {  # check frontend 단계는 깔지 않고 실패한다 (https://github.com/reddol18/docflow/issues/246)
    Write-Host (Get-FrontendDepsHint (Get-FrontendNpmVersion (Join-Path $Path "frontend"))) -ForegroundColor Yellow
}
exit 0
