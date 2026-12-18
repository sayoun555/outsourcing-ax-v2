# 워크플로우

기능이 실제로 어떻게 도는지 사람이 빨리 이해하려고 읽는 문서다. 기능 하나에 파일 하나다. 만드는 기준은 `docs/design/`의 설계 문서다.

| 기능 | 한 줄 요약 | 파일 |
|---|---|---|
| 자동 수집 | 매일 20:00 로그인 → 목록 → 결재함 · 시장 원장, 로그인 실패 갈림길 | [scheduled-collection.md](scheduled-collection.md) |
| 공고 화면의 시장 비교 | 공고를 열면 비슷한 공고의 금액 · 최종 지원자를 보인다 | [job-market-comparison.md](job-market-comparison.md) |
| 고른 포트폴리오로 초안 | 체크한 포트폴리오로만 제안서를 다시 쓴다, 초안 단추 둘 다 같다 | [draft-with-portfolios.md](draft-with-portfolios.md) |
| 결재하고 지원하기 | 제안서 자동 저장 → 지원 결정 → 자동 지원, 실패하면 금액 · 기간 고쳐 다시 | [approve-and-apply.md](approve-and-apply.md) |
| 디스코드에서 Claude Code | "Ai" 채널 · DM에 쓰면 서버 격리 컨테이너의 Claude Code가 답한다, 권한은 자동 모드 | [discord-claude.md](discord-claude.md) |
| 협의 공고의 지원 금액 추천 | 적힌 금액이 먼저, 협의뿐이면 시장 + 난이도로 금액 칸을 채운다 | [bid-suggestion.md](bid-suggestion.md) |
