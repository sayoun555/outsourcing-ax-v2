# T29 SSH로 서버에서 `docker build`가 바탕 이미지를 받지 못함 — "A specified logon session does not exist"

2026-12-08 · ADR-169 · `docker/claude-discord/Dockerfile`

## 1. 배경

- 디스코드용 Claude Code 이미지(`docker/claude-discord/`)를 서버(Windows, Docker Desktop)에서 시험 빌드하던 중이었다.
- 맥에서 SSH로 서버에 들어가 `docker build`를 불렀다. 평소 서버 빌드는 Jenkins가 한다(ADR-134). SSH로는 `docker exec` · `docker cp`만 써 왔고, 새 이미지를 받은 적은 없었다.

## 2. 현상

처음 바탕은 `debian:bookworm-slim`이었다(서버에 없음).

```
#2 ERROR: error getting credentials - err: exit status 1, out: `A specified logon session does not exist. It may already have been terminated.`
------
 > [internal] load metadata for docker.io/library/debian:bookworm-slim:
------
ERROR: failed to build: failed to solve: error getting credentials - err: exit status 1, out: `A specified logon session does not exist. It may already have been terminated.`
```

서버 Docker 설정(`%USERPROFILE%\.docker\config.json`, 인증 값 없음):
```
"auths": {},
"credsStore": "desktop",
"currentContext": "desktop-linux",
```

## 3. 조사 과정

| 가설 | 실험 | 결과 |
|---|---|---|
| 자격 증명 도우미(`credsStore: desktop`)가 SSH 세션에서 Windows 자격 증명 관리자를 못 연다 | `.docker` 폴더를 복사하고 `credsStore`만 뺀 설정을 `DOCKER_CONFIG`로 주고 다시 빌드 | 같은 오류. 이 방법으로는 풀리지 않았다 |
| 서버에 이미 있는 이미지를 바탕으로 쓰면 받을 일이 없다 | `docker images`로 확인: `python:3.12-slim-bookworm`(oax 바탕)이 있음 → 바탕을 바꿔 다시 빌드 | 성공(`naming to docker.io/library/oax-claude-discord:test` · `DONE`) |

## 4. 원인

- 확인한 것: SSH 세션의 `docker build`가 바탕 이미지 정보를 레지스트리에서 받으려고 자격 증명 도우미를 부를 때 실패한다. 서버에 이미 있는 이미지는 그 단계를 지나간다.
- 확인하지 못한 것
  - 도우미가 SSH 로그온에서 왜 실패하는지: 오류 문구는 "로그온 세션이 없다"이다. Windows 자격 증명 관리자가 대화형 로그온 세션을 요구한다고 짐작하지만 확인하지 않았다.
  - `credsStore`를 뺀 설정이 왜 듣지 않았는지: Docker Desktop의 빌더가 클라이언트 설정과 따로 도우미를 부르는지 확인하지 않았다.
  - 두 번째 빌드는 `DOCKER_CONFIG`를 준 채로 성공했다. 그 설정이 성공에 필요했는지는 따로 시험하지 않았다.
- 그동안 드러나지 않은 이유: 서버 빌드는 Jenkins가 해 왔고, SSH로는 이미지를 받아 오는 명령을 쓴 적이 없다. Jenkins가 어떤 로그온으로 도는지는 확인하지 않았다.

## 5. 해결

전(`docker/claude-discord/Dockerfile`):
```dockerfile
FROM debian:bookworm-slim
```
후:
```dockerfile
FROM python:3.12-slim-bookworm
```
apt 목록에서 `python3`를 뺐다(바탕에 파이썬이 있다). entrypoint는 `python3` 대신 `python`을 부른다.

**왜 이 방법인가**
- 서버에 이미 있고 oax 이미지와 바탕 층을 함께 쓴다. 새로 받지 않으니 SSH에서도, Jenkins에서도 같은 조건으로 빌드된다.
- 크기 차이(파이썬 포함)는 받아들였다. entrypoint가 설정 JSON을 고칠 때 파이썬을 쓰고, Claude도 작업에 쓴다.
- 운영에서 올릴 때는 서버 운영 폴더에서 `docker compose --profile discord up -d --build claude-discord`를 부른다. 원격으로 부를 때 같은 오류가 다시 나면 서버 화면(대화형 로그온)에서 부른다.

## 6. 버린 방법

| 방법 | 버린 이유 |
|---|---|
| `credsStore`를 뺀 `DOCKER_CONFIG` | 시험했고 같은 오류였다 |
| 서버의 `config.json`에서 `credsStore` 지우기 | Docker Desktop이 쓰는 설정이다. 다른 도구 · Jenkins에 미칠 영향을 모른다 |
| 맥에서 빌드해 이미지 파일로 옮기기 | 맥은 arm64, 서버는 amd64다. 교차 빌드 · 이미지 옮기기가 늘어난다 |
| Jenkins로만 빌드 | 이 서비스는 배포 스크립트 밖(프로필 `discord`)에 두었다. 시험마다 푸시해야 한다 |

## 7. 확인

- 바탕을 바꾼 뒤 SSH에서 빌드 두 번(bubblewrap 더하기 전 · 후) 모두 `DONE`.
- 그 이미지로 시험 컨테이너가 떠서 Claude Code v2.1.339 세션 화면이 나왔다(T28 7절).

## 8. 배운 점

- SSH로 Windows의 Docker를 다룰 때 이미지를 받아 오는 명령(`build` · `pull`)은 자격 증명 도우미에서 막힐 수 있다. 이미 있는 이미지를 바탕으로 쓰거나 서버 화면에서 부른다.
- 오류의 "load metadata for …" 줄이 어느 이미지를 받으려 했는지 알려 준다. 그 이미지가 서버에 있는지부터 본다(`docker images`).
