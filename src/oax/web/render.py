"""템플릿 환경(D2): 라우터들이 함께 쓰는 Jinja2 설정과 필터."""

from pathlib import Path

from fastapi.templating import Jinja2Templates

from oax.web import charts

SITE_LABELS = {"wishket": "위시켓", "freemoa": "프리모아"}

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.filters["won"] = charts.format_won
templates.env.globals["column_path"] = charts.column_path
templates.env.globals["bar_share"] = charts.bar_share
templates.env.globals["site_labels"] = SITE_LABELS
