# 이 PC(Windows · Docker Desktop)에 고친 코드를 올린다(ADR-092).
#
# 1. 새 이미지를 먼저 빌드한다. 이 동안 지금 컨테이너는 그대로 돈다.
# 2. 컨테이너만 바꿔 끼운다. 끊기는 시간은 앱이 다시 켜지는 몇 초다(무중단은 아니다).
# 3. 터널(--profile tunnel)을 늘 함께 올린다. 터널은 oax 컨테이너의 네트워크를 빌려 쓰므로,
#    프로필 없이 oax만 다시 만들면 터널이 옛 네트워크에 남아 바깥 주소가 끊긴다.
# 4. 앱이 다시 답할 때까지 기다리고, 끊긴 시간을 보인다.
#
# 쓰는 법(저장소 폴더에서): powershell -ExecutionPolicy Bypass -File scripts\deploy.ps1

$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)
$env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")

Write-Host "1/3 이미지 빌드(지금 컨테이너는 계속 돈다)"
docker compose build oax
if ($LASTEXITCODE -ne 0) { throw "빌드 실패: 지금 컨테이너는 그대로다" }

Write-Host "2/3 컨테이너 교체(터널 포함)"
$started = Get-Date
docker compose --profile tunnel up -d
if ($LASTEXITCODE -ne 0) { throw "교체 실패: docker compose --profile tunnel ps 로 상태를 본다" }

Write-Host "3/3 앱이 답하기를 기다린다"
$ok = $false
for ($i = 0; $i -lt 60; $i++) {
    try {
        $code = (Invoke-WebRequest -Uri "http://127.0.0.1:8790/login" -UseBasicParsing -TimeoutSec 2).StatusCode
        if ($code -eq 200) { $ok = $true; break }
    } catch { }
    Start-Sleep -Milliseconds 500
}
$seconds = [Math]::Round(((Get-Date) - $started).TotalSeconds, 1)
if (-not $ok) { throw "앱이 30초 안에 답하지 않았다: docker compose logs --tail 50 oax" }
Write-Host "끝: 앱이 $seconds 초 만에 다시 답했다"
docker compose --profile tunnel ps --format "table {{.Name}}\t{{.Status}}"
