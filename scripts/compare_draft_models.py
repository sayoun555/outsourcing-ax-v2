"""같은 공고로 초안 단계(포트폴리오 선택 · 제안서 · 커스텀 답변)를 agy 모델마다 돌려 비교한다(ADR-103).

운영 DB를 건드리지 않는다: DB를 /tmp로 복사해 그 사본에서 돌리고, 결과는 JSON 파일로만 남긴다.
`agy models`로 이름을 고른다. 한 모델에 1~5분, 구독 할당량을 쓴다.

    docker compose run --rm --no-deps -T -u root -v "$PWD:/src:ro" -v "<결과 폴더>:/out" oax \\
      sh -c "su oax -s /bin/sh -c 'HOME=/home/oax OUT=/out/compare.json \\
        python -I /src/scripts/compare_draft_models.py 6 claude-sonnet-5-5-medium,gemini-4-hydrogen-medium'"

볼 것: 오류(형식 · 길이 · 인용 규칙), 걸린 시간, 글자 수, 사실에 없는 경력을 지어냈는가,
공고가 요구한 항목(범위 · 단계안 · 확인 필요 사항)을 짚었는가, 없는 경험을 솔직히 썼는가.
"""

import json
import os
import shutil
import sqlite3
import sys
import time
from dataclasses import replace
from datetime import date
from pathlib import Path

sys.path.insert(0, "/src/src")  # 저장소의 지금 코드로 돈다(배포 전 확인용)

JOB_ID = int(sys.argv[1])
MODELS = sys.argv[2].split(",")
OUT = Path(os.environ.get("OUT", "/out/compare.json"))

source = sqlite3.connect("file:/var/lib/oax/oax.db?mode=ro", uri=True)
copy = sqlite3.connect("/tmp/oax.db")
source.backup(copy)
copy.close()
source.close()
if Path("/var/lib/oax/search.db").exists():
    shutil.copy("/var/lib/oax/search.db", "/tmp/search.db")
os.environ["OAX_DB_PATH"] = "/tmp/oax.db"
os.environ["OAX_SEARCH_DB_PATH"] = "/tmp/search.db"

import oax.application.pipeline_steps as steps  # noqa: E402
from oax.application.run_command import pipeline_context  # noqa: E402
from oax.infrastructure.db.engine import create_db_engine  # noqa: E402
from oax.infrastructure.db.migrate import upgrade_to_head  # noqa: E402
from oax.infrastructure.llm.agy_cli import AgyCliAdapter  # noqa: E402
from oax.infrastructure.llm.factory import DRAFT_PURPOSES  # noqa: E402
from oax.infrastructure.llm.run_log import LlmRunLog  # noqa: E402
from oax.settings import Settings  # noqa: E402

settings = Settings()
engine = create_db_engine(Path("/tmp/oax.db"))
upgrade_to_head(engine)
captured: dict[str, object] = {}


def capture(name: str, function):  # noqa: ANN001, ANN201 - 진단용
    def wrapped(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        result = function(*args, **kwargs)
        captured[name] = result
        return result

    return wrapped


steps.draft_proposal = capture("draft", steps.draft_proposal)
steps.choose_portfolios = capture("choice", steps.choose_portfolios)
steps.draft_custom_answers = capture("answers", steps.draft_custom_answers)

results = {}
for model in MODELS:
    captured.clear()
    adapter = AgyCliAdapter(
        settings.gemini_model,
        settings.agy_token_path,
        LlmRunLog(engine),
        purpose_models=dict.fromkeys(DRAFT_PURPOSES, model),
    )
    started = time.monotonic()
    error = None
    with pipeline_context(engine, settings, date.today()) as context:
        try:
            steps._draft_work(engine, JOB_ID, replace(context, adapter=adapter), steps.LlmBudget(adapter, 20))
        except Exception as caught:  # noqa: BLE001 - 모델마다 실패 이유를 남긴다
            error = f"{type(caught).__name__}: {caught}"
    draft = captured.get("draft")
    results[model] = {
        "seconds": round(time.monotonic() - started),
        "error": error,
        "chars": len(draft.text) if draft else 0,
        "claims": sum(str(s.kind) == "claim" for s in draft.sentences) if draft else 0,
        "body": draft.text if draft else None,
        "portfolios": [(c.portfolio.title, c.reason) for c in captured.get("choice") or []],
        "answers": [(a.question.label, a.text) for a in captured.get("answers") or []],
    }
    print(f"== {model}: {results[model]['seconds']}초 · {results[model]['chars']}자 · 오류 {error}", flush=True)
    OUT.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
