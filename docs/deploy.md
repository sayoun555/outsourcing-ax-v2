# 배포: 맥북 → 미니 PC (ADR-077)

## 구성
- **도는 곳은 한 대**다. 지금은 맥북, 옮긴 뒤에는 미니 PC(리눅스)가 `oax serve` 하나를 계속 돌린다.
  - 결재 화면: http://127.0.0.1:8765
  - 수집: 6시간마다
  - 마감 확인: 1시간마다
  - 처리(AI 단계): 30분마다
  - 자동 지원: 결재 화면에서 지원을 결정하면 그 기계가 제출한다
- **결재 · 지원 결정은 맥북에서** 한다. 미니 PC로 옮긴 뒤에는 맥북에서 SSH 터널로 미니 PC의 결재 화면을 연다. 화면은 미니 PC 밖으로 열리지 않는다(127.0.0.1, 로그인 없음).
- **두 대에서 동시에 돌리지 않는다.** DB가 기계마다 따로라, 둘 다 돌면 같은 공고를 두 번 수집하고 두 번 지원할 수 있다. 옮길 때는 맥북 서비스를 먼저 내린다.
- **미니 PC에서는 `OAX_APPLY_SUBMIT_MODE=auto`(기본)를 쓴다.** manual은 채운 브라우저 창을 그 기계 화면에 띄우는데, 맥북에서는 그 창이 보이지 않는다.

## 1. 지금: 맥북에서 돌리기
```sh
cd outsourcing-ax-v2
uv sync
uv run playwright install chromium
cp .env.example .env          # 비밀번호 · 웹훅을 채운다(CLAUDE.md "사람 작업")
uv run oax service install    # launchd에 올린다. 로그인하면 시작하고, 죽으면 다시 띄운다
```
- 결재 화면: http://127.0.0.1:8765/dashboard
- 기록 보기: `tail -f ~/Library/Logs/oax/serve.log`
- 내리기: `uv run oax service uninstall`
- 맥북이 잠자기에 들어가면 수집도 멈춘다. 꾸준히 돌리려면 미니 PC로 옮긴다.

## 2. 미니 PC(리눅스) 준비
```sh
# uv(파이썬 도구)
curl -LsSf https://astral.sh/uv/install.sh | sh
# 저장소(비공개): gh로 로그인한 뒤 받는다
gh auth login
gh repo clone sayoun555/outsourcing-ax-v2 && cd outsourcing-ax-v2
uv sync
uv run playwright install --with-deps chromium   # 브라우저와 시스템 라이브러리(sudo를 묻는다)
```
- Claude Code CLI를 설치한다. 방법은 공식 문서를 따른다: https://code.claude.com/docs/en/setup
- 그다음 `claude`를 한 번 실행해 **구독 계정으로 로그인**한다. 화면 없는 미니 PC면 안내된 주소를 맥북 브라우저로 연다.
- API 키(`ANTHROPIC_API_KEY`)는 넣지 않는다. 넣어도 `oax`는 하위 프로세스에 넘기지 않는다(COMMON §2).
- LLM 격리를 한 번 확인한다: `scripts/check_llm_isolation.sh`

## 3. 맥북 → 미니 PC 옮기기
맥북에서 서비스를 먼저 내리고(DB가 쓰이는 중이면 안 된다), 개인 자료를 미니 PC로 복사한다.
```sh
# 맥북
cd outsourcing-ax-v2
uv run oax service uninstall
rsync -av data .env eval 사용자@미니PC:~/outsourcing-ax-v2/
```
- `data/`에는 DB · 사실 그래프 · 포트폴리오 · 템플릿 · 쿠키 · 화면 기록이 있다. `eval/`에는 정답셋 · 기준선이 있다. 모두 git에 없는 개인 자료다.

이어서 미니 PC에서 올린다.
```sh
# 미니 PC
cd ~/outsourcing-ax-v2
uv run oax service install             # systemd 사용자 서비스
sudo loginctl enable-linger "$USER"    # 로그인하지 않아도 켜지자마자 돌게 한다(한 번만)
journalctl --user -u oax.service -f    # 기록 보기
```

## 4. 맥북에서 미니 PC 결재 화면 열기
```sh
ssh -N -L 8765:127.0.0.1:8765 사용자@미니PC
```
- 터널을 연 채로 맥북 브라우저에서 http://127.0.0.1:8765 를 연다. 디스코드 알림의 주소도 그대로 열린다.
- 매번 치기 싫으면 `~/.ssh/config`에 적는다.
  ```
  Host oax
    HostName 미니PC주소
    User 사용자
    LocalForward 8765 127.0.0.1:8765
  ```
  이제 `ssh -N oax`로 연다.
- 맥북에서 `oax serve`가 아직 돌고 있으면 8765 포트가 겹친다. 옮긴 뒤 맥북 서비스는 내려 둔다.

## 5. 고친 코드 올리기
```sh
git pull && uv sync && uv run oax service install   # 서비스 파일을 다시 쓰고 다시 띄운다
```

## 아직 안 되는 것
- **윈도우 미니 PC**: 잠금 코드가 유닉스 기능(`fcntl`)을 써서 돌지 않는다. 윈도우면 알려 주면 고친다. WSL2 안에서는 리눅스처럼 돈다.
- **휴대폰에서 결재**: SSH 터널이 필요해서 불편하다. Tailscale 같은 사설망을 쓰려면 허용 호스트를 넓혀야 한다. 따로 정한다.
