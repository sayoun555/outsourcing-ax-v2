# 이 PC(Windows · Docker Desktop)에 고친 코드를 무중단으로 올린다(ADR-093, ADR-134).
# 평소에는 Jenkins가 main에 푸시될 때마다 부른다(Jenkinsfile). 손으로 돌려도 똑같이 동작한다.
#
# 1. 새 이미지를 먼저 빌드한다. 이 동안 지금 컨테이너는 그대로 돈다(빌드 실패면 아무것도 안 바꾼다).
# 2. 앞단(edge · n8n · 터널)이 없으면 띄운다. 있으면 건드리지 않는다.
# 3. 돌던 일(AI 초안 · 크롤링 · 자동 지원)이 끝나길 기다린다. 잠금 컨테이너(oax-deploy-hold)가 앱과 같은
#    실행 잠금 셋을 쥐어, 바꿔 끼우는 동안 새 실행이 시작되지 않게 한다. 잠금 밖 프로세스(크로미움 ·
#    claude · agy · codex)도 없는지 본다. 기다려도 한가해지지 않으면 아무것도 바꾸지 않고 멈춘다.
# 4. 웹 그린을 새 이미지로 바꾸고 건강해질 때까지 기다린다. 이 동안 블루가 받는다.
# 5. 웹 블루를 바꾸고 기다린다. 이 동안 그린이 받는다(Caddy가 알아서 넘긴다).
# 6. 스케줄러(oax)를 바꾼다. 화면이 없어 몇 초 멈춰도 사람이 느끼지 않는다. 끝나면 잠금을 푼다.
# 4~6 동안 결재 화면을 0.2초마다 열어 실패한 요청 수를 센다.
#
# Caddyfile을 고쳤을 때만: docker compose --profile tunnel up -d --force-recreate edge n8n tunnel
#   (앞단을 바꿔 끼우는 몇 초는 끊긴다)
# 쓰는 법(저장소 폴더에서): powershell -ExecutionPolicy Bypass -File scripts\deploy.ps1
#   -SkipBuild          빌드를 건너뛴다(Jenkins가 빌드 단계를 따로 돌린 뒤)
#   -IdleWaitMinutes N  한가해지길 기다리는 최대 시간(기본 90분)
param(
    [switch]$SkipBuild,
    [int]$IdleWaitMinutes = 90
)

$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)
$env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
# Jenkins처럼 출력을 파일로 받을 때 한글이 깨지지 않게 한다(콘솔에서 돌릴 때는 그대로 둔다).
if ([Console]::IsOutputRedirected) { [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false) }

$HoldName = "oax-deploy-hold"
$AppContainers = @("oax", "oax-web-blue", "oax-web-green")
# 잠금 밖에서도 돌 수 있는 무거운 일: 브라우저와 AI CLI 셋
$BusyPattern = '(chrome|chromium|headless_shell)|(^|[\s/])(claude|agy|codex)(\s|$)'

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

function Test-Running([string]$name) {
    return [bool](docker ps --filter "name=^$name$" --format "{{.Names}}")
}

function Remove-Hold {
    if (docker ps -a --filter "name=^$HoldName$" --format "{{.Names}}") {
        docker rm -f $HoldName | Out-Null
    }
}

function Get-BusyProcesses {
    $busy = @()
    foreach ($container in $AppContainers) {
        if (-not (Test-Running $container)) { continue }
        foreach ($line in (docker top $container | Select-Object -Skip 1)) {
            if ($line -match $BusyPattern) { $busy += "${container}: " + ($line -replace '\s+', ' ').Trim() }
        }
    }
    return $busy
}

Remove-Hold   # 지난 배포가 중간에 끊겨 남은 잠금 컨테이너

if ($SkipBuild) {
    Write-Host "1/6 이미지 빌드: 건너뜀(-SkipBuild)"
}
else {
    Write-Host "1/6 이미지 빌드(지금 컨테이너는 계속 돈다)"
    docker compose build web-blue
    if ($LASTEXITCODE -ne 0) { throw "빌드 실패: 지금 컨테이너는 그대로다" }
}

Write-Host "2/6 앞단(edge · n8n · 터널)이 없으면 띄운다"
docker compose --profile tunnel up -d --no-recreate edge n8n tunnel
if ($LASTEXITCODE -ne 0) { throw "앞단을 띄우지 못했다" }

$probe = $null
$counts = @("-", "-")
try {
    Write-Host "3/6 돌던 일(AI 초안 · 크롤링 · 자동 지원)이 끝나길 기다린다(최대 $IdleWaitMinutes 분)"
    docker compose run -d --rm --no-deps --name $HoldName oax python /app/docker/deploy_hold.py | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "잠금 컨테이너($HoldName)를 띄우지 못했다" }
    $deadline = (Get-Date).AddMinutes($IdleWaitMinutes)
    $lastNote = ""
    while ($true) {
        if (-not (Test-Running $HoldName)) { throw "잠금 컨테이너($HoldName)가 멈췄다" }
        $log = @(docker logs $HoldName)
        if ($log -match "^HELD") {
            $busy = @(Get-BusyProcesses)
            if ($busy.Count -eq 0) { break }
            $note = "잠금은 쥐었다. 아직 도는 프로세스: " + ($busy -join " | ")
        }
        else {
            $waiting = @($log | Where-Object { $_ -match "^WAITING" })
            $note = if ($waiting.Count) { "기다리는 중: " + $waiting[-1] } else { "기다리는 중" }
        }
        if ($note -ne $lastNote) { Write-Host "  $note"; $lastNote = $note }
        if ((Get-Date) -gt $deadline) {
            throw "$IdleWaitMinutes 분 안에 한가해지지 않아 배포하지 않았다(지금 컨테이너는 그대로다). 나중에 다시 돌린다"
        }
        Start-Sleep -Seconds 5
    }
    Write-Host "  한가하다. 바꿔 끼우는 동안 새 실행을 막아 둔다"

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

    Write-Host "4/6 웹 그린 교체(블루가 받는 중)"
    Replace-Service "web-green"
    Wait-Healthy "oax-web-green"

    Write-Host "5/6 웹 블루 교체(그린이 받는 중)"
    Replace-Service "web-blue"
    Wait-Healthy "oax-web-blue"

    Write-Host "6/6 스케줄러 교체"
    Replace-Service "oax"
}
finally {
    if ($probe) {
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
    Remove-Hold   # 잠금을 푼다: 새 스케줄러가 다음 틱부터 일을 이어 받는다
}
Write-Host ("끝: 바꿔 끼우는 동안 결재 화면 요청 {0}번 성공 · {1}번 실패" -f $counts[0], $counts[1])
docker compose --profile tunnel ps --format "table {{.Name}}\t{{.Status}}"
