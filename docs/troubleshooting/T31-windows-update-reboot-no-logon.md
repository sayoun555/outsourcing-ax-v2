# T31 외주 사이트 접속 오류 — Windows 업데이트 재부팅 뒤 아무도 로그인하지 않아 Docker Desktop · Jenkins가 안 떴다(12-10 · 12-12 두 번)

2026-12-10 · 운영 서버(Windows 미니 PC) · `compose.yaml` · `ci/jenkins/README.md`

## 1. 배경

- oax는 서버 PC의 Docker Desktop 위에서 돈다(웹 두 벌 · 스케줄러 · 앞단 · n8n · 터널 · 디스코드 Claude, ADR-093).
- Docker Desktop은 Windows 사용자가 로그인할 때 켜진다(`HKCU\...\Run`의 "Docker Desktop"). Jenkins도 "로그인할 때 · 그 사용자 화면에서만(Interactive)" 도는 예약 작업 "oax Jenkins"다. 서비스로 돌리지 않은 이유는 `ci/jenkins/README.md`에 있다(서비스 계정은 사용자의 docker · gh · git 자격 증명을 못 쓴다).

## 2. 현상

사용자(2026-12-10): "외주 사이트 클라우드 플레어 에러났다 확인".

```
$ curl -s -o /tmp/oax-err.html -w "status=%{http_code}" https://oax.example.com/login
status=302        (Cloudflare Access 로그인으로 넘김 — oax에 닿기 전)

> docker ps   (서버, SSH)
failed to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine; check if the path is correct and if the daemon is running: open //./pipe/dockerDesktopLinuxEngine: The system cannot find the file specified.
```

Access 로그인 뒤 터널 끝(oax)이 없어 Cloudflare 오류 화면이 뜬 것으로 본다(사용자 화면의 오류 번호는 보지 못함).

## 3. 조사 과정

| 가설 | 실험 | 결과 |
|---|---|---|
| 터널 · 웹 컨테이너가 죽었다 | `docker ps` | Docker 자체에 닿지 않는다 |
| 서버가 다시 켜졌다 | `LastBootUpTime` | 맞음. 2026-12-10 05:32:49, 확인 시각 08:10 |
| 다시 켠 뒤 로그인이 없다 | `query user` · 프로세스 · 서비스 | 맞음. 로그인한 사용자 없음, Docker Desktop 프로세스 없음, `com.docker.service` Stopped(Manual) |
| 누가 다시 켰나 | 시스템 이벤트 1074 · 19 · 43 | Windows 업데이트. `TrustedInstaller.exe ... has initiated the 다시 시작 ... 운영 체제: 업그레이드(계획됨)` 05:32:27, `2026-12 보안 업데이트 (KB5135566)` 설치 성공 05:35. 05:30 · 05:32 두 번 다시 켜짐 |
| SSH에서 `docker desktop start`로 켠다 | 실행 → 상태 확인 | "Status starting"까지 나왔다가 다시 꺼졌다(SSH 연결이 끝나며 함께 끝난 것으로 본다 — 확인하지 못함) |
| 로그인 없이 그 사용자로 도는 예약 작업(S4U)으로 켠다 | `Register-ScheduledTask ... -LogonType S4U` → 시작 | 맞음. Docker Desktop running, 컨테이너 7개가 `restart: unless-stopped`로 다시 떴다 |

## 4. 원인

- Windows 업데이트가 활동 시간(11시~다음 날 5시) 밖인 05:30에 자동으로 다시 시작했다.
- 다시 켜진 뒤 로그인하는 사람이 없었다. Docker Desktop과 Jenkins는 로그인 때만 켜지게 되어 있어 둘 다 꺼진 채였다. 그래서 웹 · 스케줄러 · 터널 · n8n · 디스코드 Claude가 05:32~08:17(약 2시간 45분) 멈췄다.
- 그동안 드러나지 않은 이유: 서버를 옮긴 뒤(2026-11-26) 처음 맞은 자동 재부팅이다. 배포 문서 리눅스 판에는 `loginctl enable-linger`(로그인 없이 돈다)가 있지만, Windows 판에는 로그인 없이 다시 켜는 방법이 없었다.

## 5. 해결

지금 한 것(복구):
```powershell
$a = New-ScheduledTaskAction -Execute 'C:\Program Files\Docker\Docker\Docker Desktop.exe'
$p = New-ScheduledTaskPrincipal -UserId (whoami) -LogonType S4U -RunLevel Highest
Register-ScheduledTask -TaskName 'oax-start-docker-desktop-test' -Action $a -Principal $p -Settings $s -Force
Start-ScheduledTask -TaskName 'oax-start-docker-desktop-test'
```
- **S4U**: 비밀번호를 저장하지 않고 그 사용자로 돈다. SSH 연결과 상관없이 남는다.
- 결과: 웹 두 벌 healthy, 서버 안 `/login` 200, 터널 연결 4개(icn05 · icn06), 스케줄러가 밀린 마감 확인부터 이어 돌았다("[완료] wishket 마감 확인: 확인 7").

남은 것:
- Jenkins는 아직 꺼져 있다(8080 응답 없음). 예약 작업이 Interactive라 로그인해야 켜진다. 그사이 main에 푸시해도 배포되지 않는다.
- 이 S4U 작업에는 시작 조건(트리거)이 없다. 다음 재부팅 때는 다시 꺼진다. 영구 대책은 사용자가 고를 일이다(아래 6절).

## 6. 버린 방법 · 남은 선택

| 방법 | 대가 · 판단 |
|---|---|
| SSH에서 `docker desktop start` | 켜졌다가 꺼졌다 |
| 서버에 사람이 로그인 | 지금 바로는 못 한다(원격). 같은 일이 또 난다 |
| 자동 로그인(Autologon) + 곧바로 화면 잠금 | 다시 켜지면 설계대로 Docker Desktop · Jenkins가 뜬다. 대가: 비밀번호가 LSA 비밀로 저장되고, 잠그기 전 짧은 순간 화면이 열린다 — **사용자 결정 대기** |
| S4U 작업을 "켤 때" 트리거로(Docker Desktop · Jenkins) | 로그인 없이 뜬다. 대가: Jenkins의 git · gh 자격 증명이 Windows 자격 증명 관리자에 있으면 S4U에서 못 읽을 수 있다(T29와 같은 꼴, 확인하지 못함). 나중에 사람이 로그인하면 Docker Desktop이 두 번 뜰 수 있다(확인하지 못함) |
| 업데이트 자동 재시작 끄기 | 보안 업데이트가 사람이 다시 켤 때까지 밀린다 |

## 7. 확인

- `docker ps`: oax · oax-web-blue(healthy) · oax-web-green(healthy) · oax-claude-discord · oax-n8n · oax-tunnel · oax-edge 모두 Up.
- `curl http://127.0.0.1:8790/login` → 200. 터널 로그 `Registered tunnel connection connIndex=0~3`.

## 7-1. 두 번째(2026-12-12)

- 사용자 23:20 "클라우드 플레어 에러났다". 맥에서 SSH(Tailscale <tailscale-ip>) 시간 초과, Tailscale ping 응답 없음.
- 사용자가 서버 PC를 켜고 23:24 로그인. 이벤트 1074: `MoUsoCoreWorker.exe … has initiated the 다시 시작` 05:30:04. 즉 05:30 ~ 23:24 약 18시간 멈춤. 로그인하자 Docker Desktop · Jenkins가 설계대로 떴다(컨테이너 7개 Up, `/login` 200, Jenkins 200, 터널 연결 4개, 디스코드 Claude 자동 모드).
- 맥에서 Tailscale 주소로 SSH가 안 된 것은 서버 탓이 아니었다. `route -n get <tailscale-ip>` → `interface: en0 · gateway: <lan-ip>`. 맥에 켜진 다른 VPN(utun4)이 경로를 가져가 Tailscale 대역이 공유기로 샜다. `tailscale ping`(내부)은 닿고 OS `ping`은 100% 손실. 이번엔 집 공유기 주소(<lan-ip>)로 붙었다.
- 대책은 사람이 골랐다: 자동 로그인 + 로그인 직후 잠금(ADR-171). 계정이 Microsoft 계정이고 "Windows Hello 로그인만 허용"이 켜져 있어(`DevicePasswordLessBuildVersion`=2) 먼저 껐다(0). 잠금 작업 "oax lock after autologon"을 만들고, 12-10의 임시 S4U 작업은 지웠다. 비밀번호 입력(`netplwiz`)은 사용자가 서버 앞에서 한다.

## 8. 배운 점

- 바깥 주소가 Access 302만 주면 원점(oax)이 살았는지 모른다. 서버에서 `docker ps` · 터널 로그부터 본다.
- "로그인 때 켜짐"으로 둔 것(Docker Desktop · Jenkins 예약 작업)은 무인 서버에서 재부팅 한 번에 다 꺼진다. 다시 켜진 시각(`LastBootUpTime`)과 이벤트 1074부터 본다.
- 원격 접속이 안 될 때 서버를 의심하기 전에 내 쪽 경로를 본다(`route -n get <주소>`). 다른 VPN이 Tailscale 경로를 가로챌 수 있다.
