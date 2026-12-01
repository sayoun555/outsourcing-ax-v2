# Jenkins 결과를 GitHub 커밋 상태(jenkins/deploy)로 남긴다(ADR-134). 맥북 · 휴대폰에서 커밋 옆 ✓ · ✗로 본다.
# 이 PC에 로그인된 gh(sayoun555)로 부른다. 실패해도 빌드를 실패로 만들지 않는다(알림일 뿐이다).
param(
    [Parameter(Mandatory = $true)][ValidateSet("pending", "success", "failure")][string]$State
)

if ([Console]::IsOutputRedirected) { [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false) }

$descriptions = @{
    pending = "시험 · 빌드 · 배포 중"
    success = "배포 끝"
    failure = "실패: 이 PC의 Jenkins(127.0.0.1:8080) 기록을 본다"
}
$description = "$($descriptions[$State]) (Jenkins #$env:BUILD_NUMBER)"

if (-not $env:GIT_COMMIT -or -not $env:GITHUB_REPO) {
    Write-Host "GIT_COMMIT · GITHUB_REPO가 없어 커밋 상태를 남기지 않는다"
    exit 0
}

$null = gh api --method POST "repos/$env:GITHUB_REPO/statuses/$env:GIT_COMMIT" `
    -f state=$State -f context=jenkins/deploy -f description=$description
if ($LASTEXITCODE -ne 0) {
    Write-Host "GitHub 커밋 상태를 남기지 못했다(gh 종료 코드 $LASTEXITCODE). 빌드 결과에는 영향 없다"
}
else {
    Write-Host "GitHub 커밋 상태: $State"
}
exit 0
