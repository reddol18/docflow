<#
PR 병합은 이 스크립트로만 한다 (https://github.com/reddol18/docflow/issues/83). LLM 호출 없음(토큰 0).
병합 전에 PR 본문·댓글에서 절차 흔적을 확인하고, 하나라도 빠지면 병합하지 않고 빠진 것을 출력한다.
판정은 모두 `scripts/merge_gate.py`(규칙·공유 함수는 그 머리말), 이 파일은 감싸기만 한다.

  .\scripts\merge.ps1 84 -DryRun     # 확인만 (병합 안 함)
  .\scripts\merge.ps1 84             # 확인 → 묻고 → 확인한 head 그대로 squash 병합 (제목 끝 "(#84)")
  .\scripts\merge.ps1 84 -Yes        # 묻지 않고 한 번에 확인·병합 — 사용자가 이 PR 병합을 승인한 뒤에만

commit status `docflow/review-gate`(https://github.com/reddol18/docflow/issues/85)는 병합을 실제로 하는 호출(묻고 y, -Yes)에서만
판정 통과일 때 병합 직전에 올린다. -DryRun·처음 판정·취소에서는 올리지 않는다 — main ruleset(`scripts/protect_main.ps1`)이 이것과
`docflow/local-check`(`scripts/check.ps1`이 올림)를 요구하므로 웹 화면·`gh pr merge`로는 승인 없이 병합할 수 없다.
판정이 거부인데 head에 전의 success가 있으면 failure로 덮는다. success를 올린 뒤 병합하지 못하고 끝나도 failure로 덮는다
(https://github.com/reddol18/docflow/issues/106).

확인하는 흔적(저장소 주인·멤버·협업자의 글만): 로컬 검사 요약과 head 커밋의 `docflow/local-check` status(PR head 커밋, 막는 검사 모두 통과, 건너뜀 거부 — 코드 없는 PR만 osv·semgrep·trivy 건너뜀 허용) ·
계약 리뷰 · 버그 리뷰 결과 댓글(댓글·리뷰 한 글 안에 이름과 '| 지적 | 반영 |' 표, 코드 없는 PR은 면제) ·
관련 이슈 보안 영향 칸에 체크가 있거나 그 이슈를 외부인이 열었으면 보안 리뷰 결과 댓글.
묻고 병합할 때는 처음 판정한 head를 --expect-head로 넘긴다: 그 사이 push가 있으면 병합하지 않는다.
병합한 뒤(-Yes·묻고 y) 원본 클론(main 고정, 이 저장소의 주 작업 트리 — 워크트리에서 돌려도 같다)이 main이고
`git status --porcelain`이 비었을 때만 `git pull --ff-only`를 한다. 아니면 pull하지 않고 낯선 파일을 보이고 종료 코드 3으로
멈춘다 — 병합 자체는 끝났다 (https://github.com/reddol18/docflow/issues/205, W49 회고 A). -DryRun은 원본 클론이 깨끗한지 미리
한 줄로 보인다(알리기만, 판정과 상관없음). 판정·pull은 모두 `scripts/merge_gate.py`(--sync-clone·--clone-status).
종료 코드: 0 통과(병합함·원본 클론 pull함 / -DryRun이면 확인만), 1 빠진 흔적·취소, 2 병합할 수 없음(이미 병합·닫힘·초안,
head 바뀜, 없는 이슈 등), 3 병합은 했지만 원본 클론을 pull하지 않음(낯선 파일·main 아님·git 오류).
#>
param(
    [Parameter(Mandatory = $true)][int]$PR,
    [switch]$DryRun,
    [switch]$Yes
)
$ErrorActionPreference = "Stop"
$py = Join-Path $PSScriptRoot "merge_gate.py"
$prevEnc = [Console]::OutputEncoding
[Console]::OutputEncoding = [Text.Encoding]::UTF8  # 파이썬 출력(UTF-8)이 깨지지 않게
$env:PYTHONUTF8 = "1"
$code = 1
try {
    if ($Yes -and -not $DryRun) {
        uv run --quiet --no-project python -I $py $PR --merge --sync-clone  # 판정 한 번, 판정한 head 그대로 병합, 원본 클론 pull
        $code = $LASTEXITCODE
    } else {
        $more = @()
        if ($DryRun) { $more = @("--clone-status") }  # 원본 클론이 깨끗한지 미리 (판정과 상관없음)
        $out = @(uv run --quiet --no-project python -I $py $PR @more)
        $code = $LASTEXITCODE
        $out | ForEach-Object { Write-Host $_ }
        $head = ($out | Where-Object { $_ -match "^head ([0-9a-f]{40})," } | Select-Object -First 1) -replace "^head ([0-9a-f]{40}),.*", '$1'
        if ($code -ne 0) {
            # 빠진 것·상태는 merge_gate.py가 출력했다
        } elseif ($DryRun) {
            Write-Host "(-DryRun: 병합하지 않음)"
        } elseif (-not $head) {
            Write-Host "판정 출력에서 head 커밋을 찾지 못했습니다. 병합하지 않습니다." -ForegroundColor Red
            $code = 2
        } elseif ((Read-Host "PR #$PR (head $($head.Substring(0, 7)))을 squash 병합할까요? (y/N)") -eq "y") {
            uv run --quiet --no-project python -I $py $PR --merge --expect-head $head --sync-clone
            $code = $LASTEXITCODE
        } else {
            Write-Host "취소했습니다."
            $code = 1
        }
    }
} finally {
    [Console]::OutputEncoding = $prevEnc
}
exit $code