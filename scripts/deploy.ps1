# 이 PC(Windows · Docker Desktop)에 고친 코드를 무중단으로 올린다(ADR-093, ADR-092를 대체).
#
# 1. 새 이미지를 먼저 빌드한다. 이 동안 지금 컨테이너는 그대로 돈다(빌드 실패면 아무것도 안 바꾼다).
# 2. 앞단(edge · n8n · 터널)이 없으면 띄운다. 있으면 건드리지 않는다.
# 3. 웹 그린을 새 이미지로 바꾸고 건강해질 때까지 기다린다. 이 동안 블루가 받는다.
# 4. 웹 블루를 바꾸고 기다린다. 이 동안 그린이 받는다(Caddy가 알아서 넘긴다).
# 5. 스케줄러(oax)를 바꾼다. 화면이 없어 몇 초 멈춰도 사람이 느끼지 않는다.
# 6. 3~5 동안 결재 화면을 0.2초마다 열어 실패한 요청 수를 센다.
#
# Caddyfile을 고쳤을 때만: docker compose --profile tunnel up -d --force-recreate edge n8n tunnel
#   (앞단을 바꿔 끼우는 몇 초는 끊긴다)
# 쓰는 법(저장소 폴더에서): powershell -ExecutionPolicy Bypass -File scripts\deploy.ps1

$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)
$env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")

function Wait-Healthy([string]$name) {
    for ($i = 0; $i -lt 120; $i++) {
        $state = (docker inspect -f "{{.State.Health.Status}}" $name 2>$null)
        if ($state -eq "healthy") { return }
        Start-Sleep -Seconds 1
    }
    throw "$name 이 2분 안에 건강해지지 않았다: docker compose logs --tail 50 $name"
}

function Replace-Service([string]$service) {
    docker compose up -d --no-deps --force-recreate $service
    if ($LASTEXITCODE -ne 0) { throw "$service 교체 실패" }
}

Write-Host "1/5 이미지 빌드(지금 컨테이너는 계속 돈다)"
docker compose build web-blue
if ($LASTEXITCODE -ne 0) { throw "빌드 실패: 지금 컨테이너는 그대로다" }

Write-Host "2/5 앞단(edge · n8n · 터널)이 없으면 띄운다"
docker compose --profile tunnel up -d --no-recreate edge n8n tunnel
if ($LASTEXITCODE -ne 0) { throw "앞단을 띄우지 못했다" }

# 바꿔 끼우는 동안 결재 화면을 계속 열어 본다(로그인 화면은 로그인 없이 200).
$probe = Start-Job -ScriptBlock {
    $ok = 0; $failed = 0
    $deadline = (Get-Date).AddMinutes(6)
    while ((Get-Date) -lt $deadline -and -not (Test-Path "$using:PWD\.deploy-probe-stop")) {
        try {
            $code = (Invoke-WebRequest -Uri "http://127.0.0.1:8790/login" -UseBasicParsing -TimeoutSec 5).StatusCode
            if ($code -eq 200) { $ok++ } else { $failed++ }
        } catch { $failed++ }
        Start-Sleep -Milliseconds 200
    }
    "$ok $failed"
}

try {
    Write-Host "3/5 웹 그린 교체(블루가 받는 중)"
    Replace-Service "web-green"
    Wait-Healthy "oax-web-green"

    Write-Host "4/5 웹 블루 교체(그린이 받는 중)"
    Replace-Service "web-blue"
    Wait-Healthy "oax-web-blue"

    Write-Host "5/5 스케줄러 교체"
    Replace-Service "oax"
}
finally {
    New-Item -ItemType File -Force ".deploy-probe-stop" | Out-Null
    # -AutoRemoveJob은 작업이 먼저 끝나 있으면 ReceiveJobAutoRemovalError를 낸다(2026-11-26).
    # 받은 뒤 따로 지우고, 멈춤 파일은 무슨 일이 있어도 지운다(남으면 다음 배포의 재기가 바로 끝난다).
    try {
        $counts = (Receive-Job -Job $probe -Wait -ErrorAction Stop) -split " "
    }
    catch {
        $counts = @("?", "?")
    }
    finally {
        Remove-Job -Job $probe -Force -ErrorAction SilentlyContinue
        Remove-Item -Force ".deploy-probe-stop" -ErrorAction SilentlyContinue
    }
}
Write-Host ("끝: 바꿔 끼우는 동안 결재 화면 요청 {0}번 성공 · {1}번 실패" -f $counts[0], $counts[1])
docker compose --profile tunnel ps --format "table {{.Name}}\t{{.Status}}"
