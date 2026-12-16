# 트러블슈팅

문제 하나에 파일 하나다. 번호는 한 번 주면 바꾸지 않는다.

- 2026-12-04 전의 기록은 한 파일 `../troubleshooting.md`에 있다(1~17번). 나중에 이 폴더로 나눌 때도 같은 번호(T01~T17)를 쓴다.
- 그래서 새 항목은 T18부터 시작한다.

| 번호 | 한 줄 요약 | 파일 |
|---|---|---|
| T18 | 로그인 화면 시간 초과 한 번에 위시켓 수집이 약 30시간 멈췄다 → 화면 문제와 틀린 비밀번호를 나눔 | [T18-login-timeout-paused-site.md](T18-login-timeout-paused-site.md) |
| T19 | 운영에서 최종 지원자 수가 0건 — 30일 넘은 모집 중 칸에서 목록 넘기기가 멈춰 마감 구역에 닿지 못함 | [T19-final-applicants-never-filled.md](T19-final-applicants-never-filled.md) |
| T20 | 포트폴리오 체크를 풀어도 AI 추천으로 초안이 나옴 — 제안서 칸 위 "초안 다시 만들기"가 체크박스를 보내지 않음 | [T20-redraft-ignored-unchecked-portfolios.md](T20-redraft-ignored-unchecked-portfolios.md) |
| T21 | Jenkins #14가 프리모아 "사람이 제출" 시험 하나로 실패 — 가짜 사람이 0.7초 고정 시간에 눌러 느린 실행에서 순서가 뒤집힘 | [T21-flaky-manual-submit-test.md](T21-flaky-manual-submit-test.md) |
| T22 | 고른 포트폴리오로 초안을 만들어도 고르지 않은 프로젝트(출가씨앗 등) 경험이 본문에 들어감 — 근거 사실이 고른 포트폴리오를 보지 않음 | [T22-draft-cites-unchosen-portfolios.md](T22-draft-cites-unchosen-portfolios.md) |
| T23 | 초안이 템플릿의 꾸밈(목록 · 핵심 먼저)을 따르지 않고 줄글로 나옴 — 줄글 말투 본보기 3개가 템플릿보다 앞섬 | [T23-drafts-ignore-template-style.md](T23-drafts-ignore-template-style.md) |
| T24 | 금액 없이 지원 결정 → 자동 지원 실패 → "지원" 상태에 갇힘(되돌릴 길 없음) | [T24-apply-stuck-without-bid.md](T24-apply-stuck-without-bid.md) |
| T25 | 제출됐는데 "지원 표시가 없다"로 실패 기록 — 제출 뒤 확인 화면(새 상세)이 로그인 안 된 화면, 확인 단계에 다시 로그인이 없었음 | [T25-false-apply-failure-logged-out-detail.md](T25-false-apply-failure-logged-out-detail.md) |
| T26 | "크롤러가 작동 안 했다" — 주말이라 위시켓에 새 공고가 없었음(최신 12-04 금), 마감 임박순 판은 마감된 월 단위가 "마감 20칸 연속"을 끊어 60쪽 상한까지 넘김 | [T26-weekend-zero-and-deadline-pass-cap.md](T26-weekend-zero-and-deadline-pass-cap.md) |
| T27 | 자동 지원 "제출 버튼을 누르지 못했다(TimeoutError)" — 위시켓 "희망 근무 시작일 등록" 안내 창이 화면을 덮음 | [T27-apply-blocked-by-term-popup.md](T27-apply-blocked-by-term-popup.md) |
| T28 | 디스코드용 Claude Code가 뜨지 않음 — 인증 값 숨기기(SCRUB)가 bubblewrap을 요구하고, Docker 기본 seccomp가 bubblewrap 네임스페이스를 막음 | [T28-env-scrub-needs-bubblewrap.md](T28-env-scrub-needs-bubblewrap.md) |
| T29 | SSH로 서버에서 `docker build`가 바탕 이미지를 받지 못함("A specified logon session does not exist") → 서버에 있는 바탕 이미지로 바꿈 | [T29-ssh-docker-build-credentials.md](T29-ssh-docker-build-credentials.md) |
| T30 | 디스코드 Claude Code가 `--permission-mode auto` · 설정 `defaultMode`를 줘도 Manual로 뜸 → 뜬 뒤 화면을 보며 Shift+Tab으로 자동 모드로 바꿈 | [T30-auto-mode-flag-ignored.md](T30-auto-mode-flag-ignored.md) |
| T31 | 외주 사이트 접속 오류 — Windows 업데이트 재부팅(12-10 · 12-12 05:30) 뒤 아무도 로그인하지 않아 Docker Desktop · Jenkins가 안 떴다 → 자동 로그인 + 잠금(ADR-171) | [T31-windows-update-reboot-no-logon.md](T31-windows-update-reboot-no-logon.md) |
| T32 | 디스코드 Claude가 다시 뜬 뒤 수동 모드로 남음 — 새 판(2.1.340)의 안내 창이 자동 모드 전환 30초를 가림 → 살아 있는 동안 계속 지킴 | [T32-claude-update-dialog-blocks-auto-mode.md](T32-claude-update-dialog-blocks-auto-mode.md) |
| T33 | 위시켓 포트폴리오 플러스 칸이 조용히 버려짐 — 프로젝트 배경 299자는 저장 안 되고 345자는 저장됨 | [T33-wishket-plus-background-min-length.md](T33-wishket-plus-background-min-length.md) |
