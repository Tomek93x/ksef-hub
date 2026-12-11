"""Server-side SVG chart geometry (no JS chart library).

Two charts on the dashboard:

* sales vs purchases (net, PLN) per month: grouped columns, two series;
* VAT due per month (output − input VAT): one series that can go below zero (overpayment).

Mark specs follow the data-viz guidelines used for the project: columns at most 24 px wide with a
4 px rounded data end and a square baseline, a 2 px gap between neighbours, hairline gridlines,
round tick values, a legend for two series and a tooltip + table view for every value.
"""

import math
from dataclasses import dataclass
from decimal import Decimal

from ksef_hub.services.reporting import Month
from ksef_hub.web.templating import compact_money, money

WIDTH = 640
HEIGHT = 240
PAD_LEFT = 56
PAD_RIGHT = 12
PAD_TOP = 16
PAD_BOTTOM = 28
BAR_MAX = 24
GAP = 2
RADIUS = 4


@dataclass
class Tick:
    y: float
    label: str
    zero: bool


@dataclass
class Bar:
    x: float
    y: float
    width: float
    height: float
    path: str
    series: str
    tooltip: str


@dataclass
class Chart:
    width: int
    height: int
    plot_left: int
    plot_right: int
    ticks: list[Tick]
    bars: list[Bar]
    labels: list[tuple[float, str]]
    empty: bool


def nice_step(span: float, target_ticks: int = 4) -> float:
    raw = span / max(1, target_ticks)
    magnitude = 10 ** math.floor(math.log10(raw)) if raw > 0 else 1
    for factor in (1, 2, 2.5, 5, 10):
        if raw <= factor * magnitude:
            return factor * magnitude
    return 10 * magnitude


def _scale(values: list[float]) -> tuple[float, float, float]:
    """Domain [low, high] with round ticks; always includes zero."""
    low, high = min([0.0, *values]), max([0.0, *values])
    if low == high:
        high = 1000.0
    step = nice_step(high - low)
    return math.floor(low / step) * step, math.ceil(high / step) * step, step


def column_path(x: float, y_value: float, y_zero: float, width: float) -> str:
    """Column with a rounded data end and a square baseline (also for negative values)."""
    height = abs(y_zero - y_value)
    r = min(RADIUS, width / 2, height)
    if height < 0.5:
        return ""
    if y_value <= y_zero:  # positive: rounded top
        top, bottom = y_value, y_zero
        return (
            f"M{x:.1f},{bottom:.1f}V{top + r:.1f}Q{x:.1f},{top:.1f} {x + r:.1f},{top:.1f}"
            f"H{x + width - r:.1f}Q{x + width:.1f},{top:.1f} {x + width:.1f},{top + r:.1f}"
            f"V{bottom:.1f}Z"
        )
    top, bottom = y_zero, y_value  # negative: rounded bottom
    return (
        f"M{x:.1f},{top:.1f}V{bottom - r:.1f}Q{x:.1f},{bottom:.1f} {x + r:.1f},{bottom:.1f}"
        f"H{x + width - r:.1f}Q{x + width:.1f},{bottom:.1f} {x + width:.1f},{bottom - r:.1f}"
        f"V{top:.1f}Z"
    )


def _chart(
    months: list[Month], series: list[tuple[str, str, list[Decimal]]], width: int = WIDTH
) -> Chart:
    values = [float(v) for _, _, data in series for v in data]
    low, high, step = _scale(values)
    plot_h = HEIGHT - PAD_TOP - PAD_BOTTOM
    plot_w = width - PAD_LEFT - PAD_RIGHT

    def y(value: float) -> float:
        return PAD_TOP + (high - value) / (high - low) * plot_h

    ticks = []
    value = low
    while value <= high + step / 2:
        ticks.append(Tick(y(value), compact_money(value), abs(value) < 1e-9))
        value += step
    band = plot_w / max(1, len(months))
    bar_w = min(BAR_MAX, (band * 0.7 - GAP * (len(series) - 1)) / len(series))
    group_w = bar_w * len(series) + GAP * (len(series) - 1)
    bars: list[Bar] = []
    labels: list[tuple[float, str]] = []
    for i, month in enumerate(months):
        center = PAD_LEFT + band * i + band / 2
        labels.append((center, month.label))
        for s, (key, name, data) in enumerate(series):
            x = center - group_w / 2 + s * (bar_w + GAP)
            amount = float(data[i])
            path = column_path(x, y(amount), y(0), bar_w)
            bars.append(
                Bar(
                    x=x,
                    y=min(y(amount), y(0)),
                    width=bar_w,
                    height=abs(y(0) - y(amount)),
                    path=path,
                    series=key,
                    tooltip=f"{month.long_label} · {name}: {money(data[i], 'zł')}",
                )
            )
    return Chart(
        width=width,
        height=HEIGHT,
        plot_left=PAD_LEFT,
        plot_right=width - PAD_RIGHT,
        ticks=ticks,
        bars=bars,
        labels=labels,
        empty=not any(values),
    )


def sales_purchases_chart(months: list[Month]) -> Chart:
    return _chart(
        months,
        [
            ("sales", "sprzedaż netto", [m.sales_net for m in months]),
            ("purchases", "zakupy netto", [m.purchases_net for m in months]),
        ],
    )


def vat_chart(months: list[Month]) -> Chart:
    # Narrower card on the dashboard: its own viewBox keeps the text at the same size.
    return _chart(months, [("vat", "VAT do zapłaty", [m.vat_due for m in months])], width=420)
