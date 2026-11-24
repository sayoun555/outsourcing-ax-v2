"""`python -m oax …`: 서비스(launchd · systemd)가 가상 환경의 파이썬으로 부르는 입구(ADR-077)."""

from oax.cli import main

raise SystemExit(main())
