"""템플릿 환경(D2): 라우터들이 함께 쓰는 Jinja2 설정과 필터."""

import hashlib
from datetime import UTC, datetime
from functools import cache
from pathlib import Path

from fastapi.templating import Jinja2Templates

from oax.domain.proposal_text import body_text, paragraphs_of
from oax.web import charts
from oax.web.posting_view import posting_blocks

SITE_LABELS = {"wishket": "위시켓", "freemoa": "프리모아"}

STATIC_DIR = Path(__file__).parent / "static"
VERSION_PARAMETER = "v"


@cache
def asset(path: str) -> str:
    """정적 파일 주소에 내용 해시를 붙인다(ADR-094): `/static/app.css?v=1a2b3c4d5e`.
    파일이 바뀌면 주소가 바뀌어 Cloudflare · 브라우저에 남은 옛 사본을 쓰지 않는다.
    파일은 실행 중에 바뀌지 않아 한 번만 잰다."""
    digest = hashlib.sha256((STATIC_DIR / path).read_bytes()).hexdigest()[:10]
    return f"/static/{path}?{VERSION_PARAMETER}={digest}"


templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.globals["asset"] = asset
templates.env.filters["won"] = charts.format_won


def local_time(moment: datetime | None, pattern: str = "%Y-%m-%d %H:%M") -> str:
    """DB 시각(UTC, 시간대 표시 없음)을 이 기계의 시각(컨테이너는 Asia/Seoul) 글로."""
    if moment is None:
        return ""
    return moment.replace(tzinfo=UTC).astimezone().strftime(pattern)


templates.env.filters["local_time"] = local_time
templates.env.globals["column_path"] = charts.column_path
templates.env.globals["bar_share"] = charts.bar_share
templates.env.globals["site_labels"] = SITE_LABELS
templates.env.globals["paragraphs_of"] = paragraphs_of
templates.env.globals["body_text"] = body_text
templates.env.globals["posting_blocks"] = posting_blocks
