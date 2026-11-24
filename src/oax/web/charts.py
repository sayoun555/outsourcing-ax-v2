"""대시보드 차트의 기하(ADR-051): 집계 값 → 막대 · 선의 좌표. 템플릿은 이 값으로 SVG를 그린다.

차트 규칙은 dataviz 지침을 따른다: 막대 두께 24px 이하, 값 끝만 4px 둥글게(밑변은 각지게), 선 2px,
끝 점 지름 8px 이상, 눈금선은 1px 실선, 축 하나. 색은 CSS 변수(역할)로만 정한다.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from oax.domain.market import Count, WeekCounts

MAX_BAR_THICKNESS = 24
TICK_COUNT = 4


def nice_ticks(max_value: int) -> tuple[int, ...]:
    """0부터 max_value를 덮는 깔끔한 눈금(1 · 2 · 5 × 10ⁿ 간격)."""
    if max_value <= 0:
        return (0, 1)
    raw_step = max_value / TICK_COUNT
    magnitude = 10 ** math.floor(math.log10(raw_step)) if raw_step >= 1 else 1
    step = next(
        candidate * magnitude for candidate in (1, 2, 5, 10) if candidate * magnitude >= raw_step
    )
    step = max(1, int(step))
    top = step * math.ceil(max_value / step)
    return tuple(range(0, top + 1, step))


@dataclass(frozen=True)
class Tick:
    value: int
    y: float


@dataclass(frozen=True)
class Column:
    label: str
    value: int
    x: float
    y: float
    width: float
    height: float
    center: float


@dataclass(frozen=True)
class ColumnChart:
    width: int
    height: int
    left: int
    right: float
    top: int
    baseline: float
    ticks: tuple[Tick, ...]
    columns: tuple[Column, ...]


def column_chart(counts: Sequence[Count], *, width: int = 560, height: int = 240) -> ColumnChart:
    left, right_pad, top, bottom = 40, 8, 16, 36
    baseline = height - bottom
    plot_width = width - left - right_pad
    ticks = nice_ticks(max((count.count for count in counts), default=0))
    scale = (baseline - top) / ticks[-1]
    slot = plot_width / max(len(counts), 1)
    thickness = min(MAX_BAR_THICKNESS, slot * 0.6)
    columns = []
    for index, count in enumerate(counts):
        center = left + slot * index + slot / 2
        bar_height = count.count * scale
        columns.append(
            Column(
                label=count.label,
                value=count.count,
                x=center - thickness / 2,
                y=baseline - bar_height,
                width=thickness,
                height=bar_height,
                center=center,
            )
        )
    return ColumnChart(
        width=width,
        height=height,
        left=left,
        right=width - right_pad,
        top=top,
        baseline=baseline,
        ticks=tuple(Tick(value, baseline - value * scale) for value in ticks),
        columns=tuple(columns),
    )


def column_path(column: Column, radius: float = 4) -> str:
    """값 끝(위)만 둥근 막대. 0인 막대는 그리지 않는다(빈 경로)."""
    if column.height <= 0:
        return ""
    r = min(radius, column.width / 2, column.height)
    x, y, w, h = column.x, column.y, column.width, column.height
    return (
        f"M{x:.1f},{y + h:.1f} V{y + r:.1f} Q{x:.1f},{y:.1f} {x + r:.1f},{y:.1f} "
        f"H{x + w - r:.1f} Q{x + w:.1f},{y:.1f} {x + w:.1f},{y + r:.1f} V{y + h:.1f} Z"
    )


@dataclass(frozen=True)
class LinePoint:
    x: float
    y: float
    value: int


@dataclass(frozen=True)
class LineSeries:
    key: str
    label: str
    color_var: str
    points: tuple[LinePoint, ...]

    @property
    def path(self) -> str:
        return " ".join(
            f"{'M' if index == 0 else 'L'}{point.x:.1f},{point.y:.1f}"
            for index, point in enumerate(self.points)
        )


@dataclass(frozen=True)
class WeekColumn:
    """십자선이 붙는 주 하나의 칸(마우스 · 키보드 대상)."""

    x: float
    hit_x: float
    hit_width: float
    label: str
    values: tuple[tuple[str, str, int], ...]
    """(사이트 이름, 색 변수, 건수)."""

    @property
    def tip_rows(self) -> list[dict[str, str]]:
        """툴팁: 첫 줄은 주, 다음 줄부터 사이트마다 건수(값이 먼저, 이름이 뒤)."""
        return [{"value": f"{self.label} 주", "label": ""}] + [
            {"value": f"{value:,}건", "label": name, "key": color}
            for name, color, value in self.values
        ]


@dataclass(frozen=True)
class LineChart:
    width: int
    height: int
    left: int
    right: float
    top: int
    baseline: float
    ticks: tuple[Tick, ...]
    series: tuple[LineSeries, ...]
    weeks: tuple[WeekColumn, ...]
    x_labels: tuple[tuple[float, str], ...]


def week_label(week: WeekCounts) -> str:
    return f"{week.week_start.month}/{week.week_start.day}"


def line_chart(
    weeks: Sequence[WeekCounts],
    site_labels: Mapping[str, str],
    color_vars: Mapping[str, str],
    *,
    width: int = 560,
    height: int = 240,
) -> LineChart:
    left, right_pad, top, bottom = 40, 16, 16, 36
    baseline = height - bottom
    right = width - right_pad
    sites = list(site_labels)
    peak = max((week.by_site.get(site, 0) for week in weeks for site in sites), default=0)
    ticks = nice_ticks(peak)
    scale = (baseline - top) / ticks[-1]
    step = (right - left) / max(len(weeks) - 1, 1)

    def x_of(index: int) -> float:
        return left + step * index if len(weeks) > 1 else (left + right) / 2

    series = tuple(
        LineSeries(
            key=site,
            label=site_labels[site],
            color_var=color_vars[site],
            points=tuple(
                LinePoint(
                    x_of(i), baseline - week.by_site.get(site, 0) * scale, week.by_site.get(site, 0)
                )
                for i, week in enumerate(weeks)
            ),
        )
        for site in sites
    )
    hit = step if len(weeks) > 1 else right - left
    columns = tuple(
        WeekColumn(
            x=x_of(i),
            hit_x=max(left, x_of(i) - hit / 2),
            hit_width=min(hit, right - max(left, x_of(i) - hit / 2)),
            label=week_label(week),
            values=tuple((site_labels[s], color_vars[s], week.by_site.get(s, 0)) for s in sites),
        )
        for i, week in enumerate(weeks)
    )
    every = max(1, math.ceil(len(weeks) / 8))
    labels = tuple((x_of(i), week_label(week)) for i, week in enumerate(weeks) if i % every == 0)
    return LineChart(
        width=width,
        height=height,
        left=left,
        right=right,
        top=top,
        baseline=baseline,
        ticks=tuple(Tick(value, baseline - value * scale) for value in ticks),
        series=series,
        weeks=columns,
        x_labels=labels,
    )


def bar_share(value: int, largest: int) -> float:
    """가로 막대의 길이(가장 큰 값 = 100%)."""
    return 0.0 if largest <= 0 else round(value / largest * 100, 1)


def format_won(won: int | None) -> str:
    """금액을 만 원 · 억 원 단위로. 없으면 "-"."""
    if won is None:
        return "-"
    if won >= 100_000_000:
        eok = won / 100_000_000
        text = f"{eok:.1f}".rstrip("0").rstrip(".")
        return f"{text}억 원"
    return f"{won // 10_000:,}만 원"
