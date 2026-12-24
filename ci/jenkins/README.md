# Jenkins: main에 푸시하면 이 PC에 배포된다 (ADR-134)

맥북(개발)에서 `git push` → 이 PC(Windows, 운영)의 Jenkins가 1분 안에 알아채고 → 시험 → 빌드 → 무중단 배포.
결과는 GitHub 커밋 옆 ✓ · ✗(상태 이름 `jenkins/deploy`)로 보인다. 맥북에는 설치할 것이 없다.

```
맥북 ──git push──▶ GitHub(main) ◀──1분마다 확인── Jenkins(이 PC, 127.0.0.1:8080)
                                                    │ Jenkinsfile
                                                    ├ Test   지금 이미지 안에서 이 커밋 소스로 pytest(일꾼 8개) · ruff
                                                    ├ Build  docker build -t oax:local (층 캐시)
                                                    ├ Sync   운영 폴더를 이 커밋으로 빨리 감기
                                                    └ Deploy scripts/deploy.ps1 -SkipBuild
                                                             (돌던 일이 끝나길 기다림 → 그린 → 블루 → 스케줄러)
```

## 파일

| 어디 | 무엇 |
|---|---|
| `Jenkinsfile`(저장소 맨 위) | 단계. 고치면 다음 빌드부터 그대로 쓴다 |
| `ci/github-status.ps1` | 결과를 GitHub 커밋 상태로 남긴다(이 PC의 `gh` 로그인으로) |
| `ci/sync-live.ps1` | 운영 폴더를 빌드한 커밋으로 빨리 감기 |
| `ci/jenkins/install.ps1` | 설치 · 등록 · 띄우기(다시 돌려도 된다) |
| `ci/jenkins/init.groovy` | Jenkins가 켜질 때: 관리자 계정 · 실행기 1개 · `oax-deploy` 작업 |
| `%USERPROFILE%\jenkins\` | Java 21 JRE · `jenkins.war` · `home\`(JENKINS_HOME) · `jenkins.log` |
| `%USERPROFILE%\jenkins\home\secrets\oax-admin-password` | 관리자(admin) 비밀번호. 화면 · 저장소에 적지 않는다 |

## 설치 (한 번)

```powershell
cd $env:USERPROFILE\projects\outsourcing-ax-v2
powershell -ExecutionPolicy Bypass -File ci\jenkins\install.ps1
```
- Java 21 JRE(Temurin zip) · Jenkins LTS war · 플러그인(pipeline · git · timestamper · stage view)을 받아 SHA-256으로 확인한다. 관리자 권한은 필요 없다.
- 작업 스케줄러 작업 **"oax Jenkins"**가 Windows 로그인 때 띄운다. Docker Desktop처럼 사용자가 로그인해 있는 동안 돈다. 윈도 서비스로 돌리지 않는 이유: 서비스 계정은 사용자의 docker · gh · git 자격 증명을 못 쓴다.
- 그래서 서버 PC는 **자동 로그인 + 로그인 5초 뒤 화면 잠금**이다(ADR-171). Windows 업데이트가 재부팅해도 로그인 세션이 다시 생겨 Jenkins · Docker Desktop이 뜬다. 자동 로그인이 없을 때 05:30 재부팅으로 두 번 멈췄다(T31).
- 127.0.0.1:8080에서만 듣는다. 웹훅 대신 1분마다 확인(poll)하는 것도 Jenkins를 인터넷에 열지 않기 위해서다.
- 힙 512MB(`-Xmx512m`). 떠 있을 때 400MB 안팎이다.

## 쓰기

- **보기**: 이 PC 브라우저로 http://127.0.0.1:8080 → admin / 비밀번호 파일. `oax-deploy` → 빌드 번호 → Console Output.
- **다시 돌리기**: `oax-deploy` → "Build Now". 푸시 없이 지금 main을 다시 배포한다.
- **잠깐 멈추기**: `oax-deploy` → "Disable Project"(푸시해도 배포 안 됨). 다시 켜려면 "Enable".
- **Jenkins 끄기 · 켜기**: `Stop-ScheduledTask "oax Jenkins"` · `Start-ScheduledTask "oax Jenkins"`.
- **손으로 배포**(Jenkins 없이): 예전처럼 `powershell -ExecutionPolicy Bypass -File scripts\deploy.ps1`. 똑같이 한가해지길 기다린다.

## 알아 둘 것

- 배포는 돌던 AI 초안 · 크롤링 · 자동 지원이 끝나길 **최대 90분** 기다린다. 그래도 바쁘면 아무것도 바꾸지 않고 실패(✗)로 끝난다 → 나중에 "Build Now".
- 이 PC의 운영 폴더(`%USERPROFILE%\projects\outsourcing-ax-v2`)에서 고치던 파일이 들어오는 커밋과 겹치거나, 푸시하지 않은 커밋이 갈라져 있으면 Sync에서 멈춘다. 정리하고 "Build Now". 이미지는 Jenkins 작업 폴더(커밋 그대로)에서 만들어서, 운영 폴더에서 고치던 파일이 섞여 배포되지는 않는다.
- 새로 설치하면 Jenkins가 곧바로 한 번 돌린다(지난 빌드가 없어 바뀐 것으로 본다). 그때 저장소에 `Jenkinsfile`이 아직 없으면 그 빌드는 "Unable to find Jenkinsfile"로 실패한다. 문제없다(2026-12-02 #1이 그랬다).
- `bat` 줄에는 영어만 쓴다. 한글 안내는 `ci/*.ps1`(UTF-8 BOM) 안에 둔다(cmd가 한글을 깨뜨린다).
- `powershell` 단계 대신 `bat`에서 `powershell -File`을 부른다. PowerShell 5.1이 docker의 stderr 진행 줄을 오류로 바꿔 `$ErrorActionPreference = "Stop"`에서 멈추는 것을 피한다.
