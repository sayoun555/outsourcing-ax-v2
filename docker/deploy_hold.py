"""배포가 컨테이너를 바꿔 끼우는 동안 새 실행을 막는다(ADR-134). scripts/deploy.ps1이 따로 띄운
컨테이너(oax-deploy-hold)에서 돈다. 바꿔 끼우는 컨테이너 밖에 있어야 잠금이 끝까지 남는다.

쥐는 잠금(앱과 같은 파일, 볼륨 /var/lib/oax):
- oax-run.lock: 수집 · 마감 확인 · 처리(AI 초안) · 결재 화면의 "지금 수집/처리"
- oax-apply.lock: 자동 지원(결재 화면에서 "지원"). 쥐는 동안 새 지원은 브라우저를 열기 전에 기다린다
- oax-browser.lock: 수집 · 지원의 브라우저

셋을 한꺼번에 쥘 수 있을 때까지(= 돌던 일이 끝날 때까지) 2초마다 다시 해 본다. 쥐면 HELD 한 줄을
찍고, 컨테이너가 멈출 때까지 쥐고 있는다. 프로세스가 사라지면 운영체제가 잠금을 푼다(run_lock.py).
"""

import fcntl
import os
import time
from pathlib import Path

RUN_LOCK = Path(os.environ.get("OAX_RUN_LOCK_PATH", "/var/lib/oax/oax-run.lock"))
LOCKS = (RUN_LOCK, RUN_LOCK.with_name("oax-apply.lock"), RUN_LOCK.with_name("oax-browser.lock"))
RETRY_SECONDS = 2.0
REPORT_EVERY_SECONDS = 30.0


def try_hold_all() -> tuple[list[int], Path | None]:
    """셋을 모두 쥐면 (기술자들, None), 하나라도 바쁘면 쥔 것을 놓고 ([], 바쁜 잠금)."""
    held: list[int] = []
    for path in LOCKS:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(descriptor)
            for other in held:
                os.close(other)  # 닫으면 그 잠금이 풀린다
            return [], path
        held.append(descriptor)
    return held, None


def main() -> None:
    started = time.monotonic()
    last_report = 0.0
    while True:
        held, busy = try_hold_all()
        if held:
            print(f"HELD {time.monotonic() - started:.0f}s", flush=True)
            break
        now = time.monotonic()
        if now - last_report >= REPORT_EVERY_SECONDS:
            print(f"WAITING {busy.name if busy else '?'} {now - started:.0f}s", flush=True)
            last_report = now
        time.sleep(RETRY_SECONDS)
    while True:  # 배포가 이 컨테이너를 지울 때까지 쥐고 있는다
        time.sleep(3600)


if __name__ == "__main__":
    main()
