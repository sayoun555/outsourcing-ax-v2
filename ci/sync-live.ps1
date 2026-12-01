# 운영 폴더(compose.yaml · .env · data가 있는 곳)를 Jenkins가 시험 · 빌드한 커밋으로 빨리 감기한다(ADR-134).
# 이미지는 Jenkins 작업 폴더에서 만들었으므로, 여기서 맞추는 것은 compose.yaml · config · Caddyfile ·
# scripts처럼 운영 폴더에서 읽는 파일이다. 빨리 감기가 안 되면(운영 폴더에서 같은 파일을 고치는 중,
# 푸시하지 않은 커밋이 갈라짐) 배포하지 않고 멈춘다. 정리한 뒤 Jenkins에서 다시 돌리거나 다음 푸시를 기다린다.
param(
    [Parameter(Mandatory = $true)][string]$LiveDir,
    [Parameter(Mandatory = $true)][string]$Commit
)

$ErrorActionPreference = "Stop"
if ([Console]::IsOutputRedirected) { [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false) }
Set-Location $LiveDir

$branch = git rev-parse --abbrev-ref HEAD
if ($branch -ne "main") { throw "운영 폴더가 main이 아니다($branch). 배포하지 않는다" }

git fetch --quiet origin
if ($LASTEXITCODE -ne 0) { throw "운영 폴더에서 git fetch 실패" }

$head = git rev-parse HEAD
if ($head -eq $Commit) {
    Write-Host "운영 폴더는 이미 $Commit 이다"
    exit 0
}

git merge-base --is-ancestor $Commit HEAD
if ($LASTEXITCODE -eq 0) {
    Write-Host "운영 폴더가 $Commit 보다 앞서 있다(푸시 전 커밋). 그대로 둔다"
    exit 0
}

git merge --ff-only --quiet $Commit
if ($LASTEXITCODE -ne 0) {
    throw "운영 폴더를 $Commit 로 빨리 감기하지 못했다. 운영 폴더에서 고치던 파일 · 푸시하지 않은 커밋을 먼저 정리한다"
}
Write-Host "운영 폴더: $head → $Commit"
exit 0
