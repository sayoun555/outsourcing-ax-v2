# 이 PC(Windows)에 Jenkins를 설치하고 띄운다(ADR-134). 다시 돌려도 이미 있는 것은 건너뛴다.
#
# - %USERPROFILE%\jenkins 아래에 Java 21 JRE(Temurin zip) · Jenkins LTS war · 플러그인을 둔다(관리자 권한 불필요).
#   내려받은 파일은 공식 체크섬(SHA-256)으로 확인한다.
# - 작업 스케줄러 작업 "oax Jenkins"가 로그인할 때 띄운다. Docker Desktop처럼 사용자 로그인 동안 돈다
#   (윈도 서비스로 돌리면 사용자의 docker · gh · git 자격 증명을 못 쓴다).
# - 127.0.0.1:8080에서만 듣는다(인터넷에 열지 않는다). 힙은 512MB로 묶는다.
# - 관리자 비밀번호는 처음 한 번 무작위로 만들어 home\secrets\oax-admin-password 에 둔다(화면에 찍지 않는다).
#
# 쓰는 법(저장소 폴더에서): powershell -ExecutionPolicy Bypass -File ci\jenkins\install.ps1
param(
    [string]$JenkinsVersion = "2.580.3",
    [string]$PluginManagerVersion = "2.17.0",
    [int]$Port = 8080
)

$ErrorActionPreference = "Stop"
$Root = Join-Path $env:USERPROFILE "jenkins"
$Home_ = Join-Path $Root "home"
$Downloads = Join-Path $Root "dl"
$TaskName = "oax Jenkins"
New-Item -ItemType Directory -Force $Root, $Home_, $Downloads, (Join-Path $Home_ "secrets"), (Join-Path $Home_ "init.groovy.d") | Out-Null

function Get-Verified([string]$url, [string]$path, [string]$sha256) {
    if (-not (Test-Path $path)) {
        Write-Host "받는 중: $url"
        curl.exe -fsSL -o $path $url
        if ($LASTEXITCODE -ne 0) { throw "받지 못했다: $url" }
    }
    $actual = (Get-FileHash -Algorithm SHA256 $path).Hash.ToLower()
    if ($actual -ne $sha256.ToLower()) {
        Remove-Item -Force $path
        throw "체크섬이 다르다: $path"
    }
}

# 1. Java 21 JRE
$java = Join-Path $Root "jre\bin\javaw.exe"
if (-not (Test-Path $java)) {
    $asset = (Invoke-RestMethod "https://api.adoptium.net/v3/assets/latest/21/hotspot?os=windows&architecture=x64&image_type=jre&vendor=eclipse")[0].binary.package
    $zip = Join-Path $Downloads "jre.zip"
    Get-Verified $asset.link $zip $asset.checksum
    $unpacked = Join-Path $Downloads "jre-x"
    Expand-Archive -Path $zip -DestinationPath $unpacked -Force
    Move-Item (Get-ChildItem $unpacked -Directory | Select-Object -First 1).FullName (Join-Path $Root "jre")
    Remove-Item -Recurse -Force $unpacked
}

# 2. Jenkins LTS war
$war = Join-Path $Root "jenkins.war"
if (-not (Test-Path $war)) {
    $base = "https://get.jenkins.io/war-stable/$JenkinsVersion"
    $sha = ((curl.exe -fsSL "$base/jenkins.war.sha256") -split "\s+")[0]
    Get-Verified "$base/jenkins.war" (Join-Path $Downloads "jenkins.war") $sha
    Copy-Item (Join-Path $Downloads "jenkins.war") $war
}

# 3. 플러그인(의존성까지): 파이프라인 · git · 시각 표시 · 단계 화면
$plugins = Join-Path $Home_ "plugins"
if (-not (Test-Path (Join-Path $plugins "workflow-aggregator.jpi"))) {
    $jar = Join-Path $Downloads "jenkins-plugin-manager-$PluginManagerVersion.jar"
    $base = "https://github.com/jenkinsci/plugin-installation-manager-tool/releases/download/$PluginManagerVersion"
    $sha = ((curl.exe -fsSL "$base/jenkins-plugin-manager-$PluginManagerVersion.jar.sha256") -split "\s+")[0]
    Get-Verified "$base/jenkins-plugin-manager-$PluginManagerVersion.jar" $jar $sha
    & (Join-Path $Root "jre\bin\java.exe") -jar $jar --war $war --plugin-download-directory $plugins `
        --plugins workflow-aggregator git timestamper pipeline-stage-view
    if ($LASTEXITCODE -ne 0) { throw "플러그인 설치 실패" }
}

# 4. 관리자 비밀번호(처음 한 번) · 켜질 때 도는 설정 스크립트
$secret = Join-Path $Home_ "secrets\oax-admin-password"
if (-not (Test-Path $secret)) {
    $bytes = New-Object byte[] 24
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    [IO.File]::WriteAllText($secret, [Convert]::ToBase64String($bytes).Replace("+", "A").Replace("/", "B").TrimEnd("="))
}
Copy-Item (Join-Path $PSScriptRoot "init.groovy") (Join-Path $Home_ "init.groovy.d\oax.groovy") -Force

# 5. 로그인할 때 띄우는 작업
$arguments = @(
    "-Xmx512m",
    "-Dfile.encoding=UTF-8",
    "-DJENKINS_HOME=`"$Home_`"",
    "-Djenkins.install.runSetupWizard=false",
    "-jar", "`"$war`"",
    "--httpListenAddress=127.0.0.1",
    "--httpPort=$Port",
    "--logfile=`"$(Join-Path $Root 'jenkins.log')`""
) -join " "
$action = New-ScheduledTaskAction -Execute $java -Argument $arguments -WorkingDirectory $Root
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null

# 6. 지금 띄우고 뜰 때까지 기다린다
if (-not (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)) {
    Start-ScheduledTask -TaskName $TaskName
}
for ($i = 0; $i -lt 180; $i++) {
    try {
        $code = (Invoke-WebRequest -Uri "http://127.0.0.1:$Port/login" -UseBasicParsing -TimeoutSec 5).StatusCode
        if ($code -eq 200) { break }
    } catch { }
    Start-Sleep -Seconds 2
}
if ($i -ge 180) { throw "Jenkins가 6분 안에 뜨지 않았다: $(Join-Path $Root 'jenkins.log')" }
Write-Host "Jenkins: http://127.0.0.1:$Port (admin, 비밀번호 파일: $secret)"
