#!/usr/bin/env bash
# claude 격리 실측(설계 "현재 상태"의 사람 작업 3, ADR-014).
# 어댑터와 같은 옵션으로 실제 claude를 한 번 불러, 사용자 CLAUDE.md · 훅 · 플러그인 · 도구가 섞이지
# 않았는지 모델이 보고하게 한다. 구독 사용량을 조금 쓴다. 출력은 사람이 읽고 판정한다.
# 종료 코드: 0 보고 없음, 1 섞인 맥락이나 도구가 보고됨, 2 호출 실패.
set -euo pipefail

cd "$(dirname "$0")/.."
exec uv run python -m oax.infrastructure.llm.isolation_probe
