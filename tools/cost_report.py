#!/usr/bin/env python
"""Отчёт: проверка формулы стоимости на реальных запросах.

Читает выгрузку активности routerai (CSV) и текущие цены из базы приложения,
считает статистику, сверяет формулу со счетами и собирает автономную HTML-страницу.

Запуск из корня проекта:

    python tools/cost_report.py
    python tools/cost_report.py activity_2026-11-28.csv
"""

from __future__ import annotations

import csv
import html
import statistics
import sys
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from chooseproviders.config import database_file  # noqa: E402
from chooseproviders.estimate import (  # noqa: E402
    SCENARIO_BY_KEY,
    SCENARIOS,
    Workload,
    estimate,
)
from chooseproviders.store import Store  # noqa: E402

MODEL_KEY = "routerai:deepseek/deepseek-v4.1-flash-1017"
DEFAULT_CSV = ROOT / "activity_2026-11-28.csv"
OUTPUT = ROOT / "reports" / "cost-analysis.html"

PALETTE = {
    "accent": "#2d67f6",
    "accent2": "#c25e00",
    "muted": "#8a8f98",
    "grid": "#dfe3ea",
    "text": "#1f2430",
    "good": "#1b6e2e",
    "bad": "#b3261e",
}


# ------------------------------------------------------------------ утилиты


def num(row: dict, key: str) -> float:
    raw = (row.get(key) or "").strip().replace(" ", "").replace("\u00a0", "").replace(",", ".")
    if not raw:
        return 0.0
    try:
        return float(raw)
    except ValueError:
        return 0.0


def fmt_int(value: float | None, digits: int = 0) -> str:
    if value is None:
        return "—"
    text = f"{value:,.{digits}f}".replace(",", "\u2009")
    return text.replace(".", ",")


def fmt_money(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{fmt_int(value, 2)} ₽"


def fmt_pct(value: float | None, digits: int = 1) -> str:
    if value is None:
        return "—"
    return f"{value * 100:.{digits}f}".replace(".", ",") + " %"


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(q * (len(ordered) - 1))))
    return ordered[index]


def esc(value) -> str:
    return html.escape(str(value))


def signed(value: float) -> str:
    sign = "+" if value >= 0 else "−"
    return f"{sign}{fmt_int(abs(value) * 100, 1)} %"


def compact_tokens(value: float) -> str:
    if value >= 10e6:
        return f"{value / 1e6:.0f}M"
    if value >= 1e6:
        return f"{value / 1e6:.1f}".replace(".", ",") + "M"
    if value >= 1e3:
        return f"{value / 1e3:.0f}K"
    return fmt_int(value)


# ------------------------------------------------------------------- данные


def load_rows(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        raw = list(csv.DictReader(handle, delimiter=";"))
    rows = []
    for item in raw:
        rows.append(
            {
                **item,
                "in": num(item, "input_tokens"),
                "out": num(item, "output_tokens"),
                "cached": num(item, "input_cached_tokens"),
                "amount": num(item, "amount"),
                "latency": num(item, "latency_sec"),
                "at": datetime.strptime(item["created_at (Asia/Novosibirsk)"], "%d-%m-%Y %H:%M:%S"),
                "breakdown": bool(
                    num(item, "input_tokens_cost") or num(item, "output_tokens_cost")
                ),
            }
        )
    return rows


def load_quotes() -> dict:
    snapshot = Store(database_file()).latest(MODEL_KEY)
    return {quote.provider: quote for quote in snapshot.quotes}


def analyze(rows: list[dict], quotes: dict) -> dict:
    valid = [r for r in rows if r["in"] > 0 and r["amount"] > 0]
    data: dict = {}

    data["meta"] = {
        "rows": len(rows),
        "valid": len(valid),
        "failed": len(rows) - len(valid),
        "sessions": len({r["session_id"] for r in rows}),
        "from": min(r["at"] for r in rows),
        "to": max(r["at"] for r in rows),
        "priced_sessions": len({r["session_id"] for r in valid}),
    }
    total_in = sum(r["in"] for r in valid)
    total_out = sum(r["out"] for r in valid)
    total_cached = sum(r["cached"] for r in valid)
    total_cost = sum(r["amount"] for r in valid)
    data["totals"] = {
        "input": total_in,
        "output": total_out,
        "cached": total_cached,
        "cost": total_cost,
        "tokens": total_in + total_out,
        "per_m": total_cost / (total_in + total_out) * 1e6,
        "hit": total_cached / total_in,
        "output_share": total_out / (total_in + total_out),
        "latency": statistics.median([r["latency"] for r in valid if r["latency"] > 0]),
        "latency_p90": percentile([r["latency"] for r in valid if r["latency"] > 0], 0.9),
    }

    # ------------------------------------------------------------ провайдеры
    by_provider: dict[str, list[dict]] = defaultdict(list)
    for row in valid:
        by_provider[row["provider_name"]].append(row)

    providers = {}
    for name, items in by_provider.items():
        quote = quotes.get(name)
        tokens = sum(r["in"] + r["out"] for r in items)
        inp = sum(r["in"] for r in items)
        out = sum(r["out"] for r in items)
        cached = sum(r["cached"] for r in items)
        cost = sum(r["amount"] for r in items)
        entry = {
            "n": len(items),
            "cost": cost,
            "share": cost / total_cost,
            "tokens": tokens,
            "in": inp,
            "out": out,
            "cached": cached,
            "per_m": cost / tokens * 1e6,
            "hit": cached / inp if inp else 0,
            "avg_in": inp / len(items),
            "avg_out": out / len(items),
            "page": None,
            "implied": None,
            "billing_error": None,
        }

        def median_price(
            cost_key: str,
            token_key: str,
            subtract: str | None = None,
            rows: list[dict] = items,
        ):
            values = []
            for row in rows:
                tokens_part = num(row, token_key) - (num(row, subtract) if subtract else 0)
                if tokens_part > 0 and num(row, cost_key) > 0:
                    values.append(num(row, cost_key) / tokens_part * 1e6)
            return statistics.median(values) if values else None

        entry["implied"] = {
            "input": median_price("input_tokens_cost", "input_tokens", "input_cached_tokens"),
            "output": median_price("output_tokens_cost", "output_tokens"),
            "cache": median_price("input_cached_tokens_cost", "input_cached_tokens"),
        }
        if quote is not None:
            entry["page"] = {
                "input": quote.input_rub,
                "output": quote.output_rub,
                "cache": quote.cache_read_rub,
            }
            model_cost = 0.0
            for row in items:
                model_cost += (
                    (row["in"] - row["cached"]) * quote.input_rub / 1e6
                    + row["cached"] * (quote.cache_read_rub or quote.input_rub) / 1e6
                    + row["out"] * quote.output_rub / 1e6
                )
            entry["billing_error"] = model_cost / cost - 1
        entry["no_breakdown"] = sum(1 for r in items if not r["breakdown"])
        providers[name] = entry

    data["providers"] = providers

    # -------------------------------------------------------------- сессии
    by_session: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        by_session[row["session_id"]].append(row)
    for items in by_session.values():
        items.sort(key=lambda r: r["at"])

    compactions: list[dict] = []
    sessions = []
    for sid, items in by_session.items():
        clean = [r for r in items if r["in"] > 0]
        priced = [r for r in items if r["amount"] > 0 and r["in"] > 0]
        if not priced:
            continue
        inputs = [r["in"] for r in clean]
        events = []
        for before, after in zip(clean, clean[1:], strict=False):
            if after["in"] - before["in"] < -50_000 and after["in"] > 0:
                events.append({"before": before["in"], "after": after["in"]})
        for event in events:
            compactions.append({**event, "keep": event["after"] / event["before"]})
        session_keep = (
            statistics.median([event["after"] / event["before"] for event in events])
            if events
            else 0.15
        )

        outs = [r["out"] for r in priced if r["out"] > 0]
        dominant = Counter(r["provider_name"] for r in priced if r["provider_name"]).most_common(1)
        session = {
            "id": sid,
            "n": len(items),
            "start": clean[0]["at"],
            "end": clean[-1]["at"],
            "max_in": max(inputs),
            "avg_in": sum(r["in"] for r in priced) / len(priced),
            "avg_out": sum(r["out"] for r in priced) / len(priced),
            "median_out": statistics.median(outs) if outs else 0,
            "hit": sum(r["cached"] for r in priced) / sum(r["in"] for r in priced),
            "tokens": sum(r["in"] + r["out"] for r in priced),
            "cost": sum(r["amount"] for r in priced),
            "compactions": len(events),
            "keep": session_keep,
            "provider": dominant[0][0] if dominant else "",
        }
        session["per_m"] = session["cost"] / session["tokens"] * 1e6

        # биллинг по фактическим токенам и ценам страницы
        fallback = quotes.get(session["provider"])
        billing = 0.0
        complete = True
        for row in priced:
            quote = quotes.get(row["provider_name"]) or fallback
            if quote is None:
                complete = False
                break
            billing += (
                (row["in"] - row["cached"]) * quote.input_rub / 1e6
                + row["cached"] * (quote.cache_read_rub or quote.input_rub) / 1e6
                + row["out"] * quote.output_rub / 1e6
            )
        session["billing_per_m"] = billing / session["tokens"] * 1e6 if complete else None
        session["price_error"] = (
            session["billing_per_m"] / session["per_m"] - 1
            if session["billing_per_m"] is not None
            else None
        )

        if fallback is not None:
            workload = Workload(
                context=min(316_000, max(10_000, round(session["max_in"]))),
                output=max(128, round(session["avg_out"])),
                cycles=max(1, session["compactions"] + 1),
                keep=session_keep,
            )
            scenario = replace(SCENARIO_BY_KEY["normal"], cache_hit=session["hit"])
            item = estimate(fallback, workload, scenario)
            session["model_per_m"] = item.cost_per_million
            session["model_requests"] = item.requests
            session["model_context"] = workload.context
        else:
            session["model_per_m"] = None
            session["model_requests"] = None
            session["model_context"] = None
        session["model_error"] = (
            session["model_per_m"] / session["billing_per_m"] - 1
            if session["model_per_m"] is not None and session["billing_per_m"]
            else None
        )

        sessions.append(session)

    sessions.sort(key=lambda s: s["start"])
    data["sessions"] = sessions
    data["compactions"] = compactions

    # --------------------------------------------------------- кэш и размеры
    hit_by_index: dict[int, list[float]] = defaultdict(list)
    hits = []
    first5 = []
    later = []
    for items in by_session.values():
        clean = [r for r in items if r["in"] > 0]
        for index, row in enumerate(clean):
            hit = row["cached"] / row["in"]
            hits.append(hit)
            hit_by_index[min(index, 30)].append(hit)
            if index < 5:
                first5.append(hit)
            else:
                later.append(hit)

    data["hit"] = {
        "request_median": statistics.median(hits),
        "request_p10": percentile(hits, 0.1),
        "request_p90": percentile(hits, 0.9),
        "first5": statistics.median(first5),
        "later": statistics.median(later),
        "session_median": statistics.median([s["hit"] for s in sessions]),
        "session_p10": percentile([s["hit"] for s in sessions], 0.1),
        "session_p90": percentile([s["hit"] for s in sessions], 0.9),
        "by_index": {k: statistics.median(v) for k, v in sorted(hit_by_index.items())},
    }

    outs = [r["out"] for r in valid]
    data["output"] = {
        "median": statistics.median(outs),
        "mean": sum(outs) / len(outs),
        "p25": percentile(outs, 0.25),
        "p75": percentile(outs, 0.75),
        "p90": percentile(outs, 0.9),
        "p95": percentile(outs, 0.95),
        "p99": percentile(outs, 0.99),
        "max": max(outs),
    }
    ins = [r["in"] for r in valid]
    data["input"] = {
        "median": statistics.median(ins),
        "mean": sum(ins) / len(ins),
        "p10": percentile(ins, 0.1),
        "p90": percentile(ins, 0.9),
        "p99": percentile(ins, 0.99),
        "max": max(ins),
    }

    output_bins = [0, 100, 200, 500, 1000, 2000, 5000, 10000, 40000]
    data["output_hist"] = [
        (f"{fmt_int(low)}–{fmt_int(high)}", sum(1 for v in outs if low <= v < high))
        for low, high in zip(output_bins, output_bins[1:], strict=False)
    ]
    input_bins = [0, 20000, 50000, 100000, 150000, 200000, 250000, 300000, 350000, 460000]
    data["input_hist"] = [
        (f"{fmt_int(low)}–{fmt_int(high)}", sum(1 for v in ins if low <= v < high))
        for low, high in zip(input_bins, input_bins[1:], strict=False)
    ]

    # длина сессии -> кэш и цена
    buckets = {"≤ 10": (0, 10), "11–50": (11, 50), "51–200": (51, 200), "201+": (201, 10**9)}
    data["length"] = []
    for label, (low, high) in buckets.items():
        subset = [s for s in sessions if low <= s["n"] <= high]
        if not subset:
            continue
        data["length"].append(
            {
                "label": label,
                "count": len(subset),
                "hit": statistics.median([s["hit"] for s in subset]),
                "per_m": statistics.median([s["per_m"] for s in subset]),
                "tokens": sum(s["tokens"] for s in subset),
            }
        )

    # ------------------------------------------------------------ сессия-пример
    longest = max(sessions, key=lambda s: s["n"])
    items = by_session[longest["id"]]
    clean = [r for r in items if r["in"] > 0]
    step = max(1, len(clean) // 800)
    sample = clean[::step]
    data["trajectory"] = {
        "session": longest["id"],
        "step": step,
        "points": [
            {
                "i": index,
                "in": row["in"],
                "cached": row["cached"],
                "out": row["out"],
                "at": row["at"],
                "provider": row["provider_name"],
            }
            for index, row in enumerate(sample)
        ],
        "total": len(clean),
    }

    # --------------------------------------------------------- сценарии/ранги
    seeds = ["Pearl Research", "DeepInfra", "Ambient", "Alibaba", "Pareto Inference"]
    data["sensitivity"] = {"providers": {}, "hits": [0, 0.5, 0.7, 0.9, 0.95, 0.97, 0.99]}
    for name in seeds:
        quote = quotes.get(name)
        if quote is None:
            continue
        series = {}
        for hit in data["sensitivity"]["hits"]:
            item = estimate(
                quote,
                Workload(context=316_000, output=1024, cycles=3, keep=0.15),
                replace(SCENARIO_BY_KEY["normal"], cache_hit=hit),
            )
            series[hit] = item.cost_per_million
        data["sensitivity"]["providers"][name] = {
            "series": series,
            "page": (quote.input_rub, quote.output_rub, quote.cache_read_rub),
        }

    data["sensitivity"]["outputs"] = []
    for out in (334, 718, 1024, 2048, 4096, 8192, 64000):
        item = estimate(
            quotes["Pearl Research"],
            Workload(context=316_000, output=out, cycles=3, keep=0.15),
            replace(SCENARIO_BY_KEY["normal"], cache_hit=0.97),
        )
        data["sensitivity"]["outputs"].append((out, item.cost_per_million))

    data["rankings"] = {}
    for title, workload, hit in (
        ("old", Workload(context=380_000, output=64_000, cycles=3, keep=0.10), 0.70),
        ("new", Workload(context=316_000, output=1024, cycles=3, keep=0.15), 0.97),
    ):
        scenario = replace(SCENARIO_BY_KEY["normal"], cache_hit=hit)
        ranking = []
        for name, quote in quotes.items():
            if quote.input_rub <= 0 or quote.output_rub <= 0:
                continue
            item = estimate(quote, workload, scenario)
            ranking.append(
                {
                    "provider": name,
                    "per_m": item.cost_per_million,
                    "session": item.session_cost,
                    "input": quote.input_rub,
                    "output": quote.output_rub,
                    "cache": quote.cache_read_rub,
                }
            )
        ranking.sort(key=lambda x: x["per_m"])
        for place, entry in enumerate(ranking, 1):
            entry["place"] = place
        data["rankings"][title] = ranking

    old_places = {entry["provider"]: entry["place"] for entry in data["rankings"]["old"]}
    for entry in data["rankings"]["new"]:
        entry["old_place"] = old_places.get(entry["provider"])

    # фактическое место среди провайдеров, которые реально использовались
    data["actual_ranking"] = [
        {"provider": name, "per_m": entry["per_m"], "n": entry["n"], "share": entry["share"]}
        for name, entry in sorted(providers.items(), key=lambda kv: kv[1]["per_m"])
        if entry["n"] >= 50
    ]

    data["scenarios"] = SCENARIOS
    data["quotes"] = quotes
    return data


# -------------------------------------------------------------------- график


def svg_line(
    series: list[dict],
    width: int = 820,
    height: int = 280,
    y_max: float | None = None,
    y_ticks: int = 4,
    x_ticks: int = 5,
    y_format=fmt_int,
    x_labels: list[str] | None = None,
    x_scale: int = 1,
    log_y: bool = False,
) -> str:
    import math

    left, right, top, bottom = 86, 18, 18, 58
    plot_w = width - left - right
    plot_h = height - top - bottom
    max_points = max(len(item["values"]) for item in series)
    if y_max is None:
        y_max = max(max(item["values"]) for item in series) * 1.08 or 1.0
    if log_y:
        y_min = max(1e-3, min(min(item["values"]) for item in series) * 0.8)
        y_max = max(y_max, y_min * 10)

    def sx(index: int) -> float:
        if max_points <= 1:
            return left
        return left + plot_w * index / (max_points - 1)

    def sy(value: float) -> float:
        if log_y:
            lo, hi = math.log10(y_min), math.log10(y_max)
            ratio = (math.log10(max(value, y_min)) - lo) / (hi - lo)
        else:
            ratio = value / y_max
        return top + plot_h * (1 - min(max(ratio, 0), 1))

    parts = [f'<svg viewBox="0 0 {width} {height}" class="chart" role="img">']
    for tick in range(y_ticks + 1):
        if log_y:
            value = y_min * (y_max / y_min) ** (tick / y_ticks)
        else:
            value = y_max * tick / y_ticks
        y = sy(value) if log_y else top + plot_h * (1 - tick / y_ticks)
        parts.append(
            f'<line x1="{left}" y1="{y:.1f}" x2="{width - right}" y2="{y:.1f}" '
            f'stroke="{PALETTE["grid"]}" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{left - 8}" y="{y + 4:.1f}" text-anchor="end" class="tick">'
            f"{esc(y_format(value))}</text>"
        )
    for tick in range(x_ticks + 1):
        index = round(max_points * tick / x_ticks) if max_points > 1 else 0
        x = left + plot_w * tick / x_ticks
        label = str(index * x_scale)
        if x_labels and tick < len(x_labels):
            label = x_labels[tick]
        anchor = "middle"
        if tick == 0:
            anchor = "start"
        elif tick == x_ticks:
            anchor = "end"
        parts.append(
            f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{top + plot_h}" '
            f'stroke="{PALETTE["grid"]}" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{x:.1f}" y="{height - bottom + 18}" text-anchor="{anchor}" class="tick">'
            f"{esc(label)}</text>"
        )
    for item in series:
        points = " ".join(
            f"{sx(index):.1f},{sy(value):.1f}" for index, value in enumerate(item["values"])
        )
        dash = ' stroke-dasharray="6 4"' if item.get("dash") else ""
        parts.append(
            f'<polyline points="{points}" fill="none" stroke="{item["color"]}" '
            f'stroke-width="2"{dash} stroke-linejoin="round"/>'
        )
    if len(series) > 1:
        legend_x = left
        legend_y = height - 14
        for item in series:
            parts.append(
                f'<rect x="{legend_x}" y="{legend_y - 9}" width="10" height="10" rx="2" '
                f'fill="{item["color"]}"/>'
            )
            parts.append(
                f'<text x="{legend_x + 15}" y="{legend_y}" class="legend">'
                f"{esc(item['name'])}</text>"
            )
            legend_x += 24 + 7 * len(item["name"])
    parts.append("</svg>")
    return "".join(parts)


def svg_scatter(
    points: list[tuple[float, float]],
    width: int = 820,
    height: int = 320,
    lo: float = 0.3,
    hi: float = 20.0,
) -> str:
    import math

    left, right, top, bottom = 86, 22, 20, 66
    plot_w = width - left - right
    plot_h = height - top - bottom
    log_lo, log_hi = math.log10(lo), math.log10(hi)

    def sx(value: float) -> float:
        ratio = (math.log10(max(value, lo)) - log_lo) / (log_hi - log_lo)
        return left + plot_w * min(max(ratio, 0), 1)

    def sy(value: float) -> float:
        ratio = (math.log10(max(value, lo)) - log_lo) / (log_hi - log_lo)
        return top + plot_h * (1 - min(max(ratio, 0), 1))

    def tick_label(value: float) -> str:
        return fmt_int(value, 0) if value >= 1 else fmt_int(value, 1)

    ticks = [0.3, 0.5, 1.0, 2.0, 5.0, 10.0, 20.0]
    parts = [f'<svg viewBox="0 0 {width} {height}" class="chart" role="img">']
    for value in ticks:
        parts.append(
            f'<line x1="{left}" y1="{sy(value):.1f}" x2="{width - right}" y2="{sy(value):.1f}" '
            f'stroke="{PALETTE["grid"]}"/>'
        )
        parts.append(
            f'<text x="{left - 8}" y="{sy(value) + 4:.1f}" text-anchor="end" class="tick">'
            f"{esc(tick_label(value))}</text>"
        )
        parts.append(
            f'<line x1="{sx(value):.1f}" y1="{top}" x2="{sx(value):.1f}" y2="{top + plot_h}" '
            f'stroke="{PALETTE["grid"]}"/>'
        )
        anchor = "start" if value == ticks[0] else ("end" if value == ticks[-1] else "middle")
        parts.append(
            f'<text x="{sx(value):.1f}" y="{height - bottom + 18}" text-anchor="{anchor}" '
            f'class="tick">{esc(tick_label(value))}</text>'
        )
    parts.append(
        f'<line x1="{sx(lo)}" y1="{sy(lo)}" x2="{sx(hi)}" y2="{sy(hi)}" '
        f'stroke="{PALETTE["muted"]}" stroke-dasharray="5 4"/>'
    )
    for x, y in points:
        parts.append(
            f'<circle cx="{sx(x):.1f}" cy="{sy(y):.1f}" r="4.5" fill="{PALETTE["accent"]}" '
            f'fill-opacity="0.78"><title>{fmt_int(x, 3)} → {fmt_int(y, 3)} ₽/M</title></circle>'
        )
    parts.append(
        f'<text x="{width - right}" y="{height - 10}" text-anchor="end" class="legend">'
        "счёт по ценам страницы, ₽/M →</text>"
    )
    parts.append(f'<text x="{left - 4}" y="14" class="legend">↑ модель, ₽/M</text>')
    parts.append("</svg>")
    return "".join(parts)


def bars(items: list[tuple[str, float, str]], max_value: float | None = None) -> str:
    if not items:
        return ""
    top = max_value or max(value for _, value, _ in items) or 1
    rows = []
    for label, value, note in items:
        width = max(1.5, value / top * 100)
        rows.append(
            '<div class="bar-row">'
            f'<div class="bar-label">{esc(label)}</div>'
            f'<div class="bar-track"><div class="bar-fill" style="width:{width:.1f}%"></div></div>'
            f'<div class="bar-value">{esc(note)}</div>'
            "</div>"
        )
    return "".join(rows)


# --------------------------------------------------------------------- HTML


def section_hero(data: dict, source: Path) -> str:
    meta = data["meta"]
    totals = data["totals"]
    return f"""
<header class="hero">
  <div class="eyebrow">Проверка модели стоимости на реальных данных</div>
  <h1>Сколько на самом деле стоит сессия</h1>
  <p class="lead">
    Выгрузка запросов к <b>deepseek/deepseek-v4.1-flash-1017</b> через routerai:
    {esc(meta["from"].strftime("%d.%m.%Y"))} — {esc(meta["to"].strftime("%d.%m.%Y"))},
    {fmt_int(meta["rows"])} строк, {fmt_int(meta["sessions"])} сессий.
    Ниже — сверка формулы с настоящими счетами, разбор сценариев и калибровка.
  </p>
  <div class="kpis">
    <div class="kpi"><div class="kpi-value">{fmt_int(meta["valid"])}</div><div class="kpi-label">запросов с ценой</div></div>
    <div class="kpi"><div class="kpi-value">{fmt_int(totals["tokens"] / 1e9, 2)} млрд</div><div class="kpi-label">токенов</div></div>
    <div class="kpi"><div class="kpi-value">{fmt_money(totals["cost"])}</div><div class="kpi-label">фактически потрачено</div></div>
    <div class="kpi"><div class="kpi-value">{fmt_int(totals["per_m"], 3)} ₽/M</div><div class="kpi-label">эффективная цена</div></div>
    <div class="kpi"><div class="kpi-value">{fmt_pct(totals["hit"])}</div><div class="kpi-label">входа из кэша</div></div>
  </div>
  <p class="source">
    Источник: <code>{esc(source.name)}</code> · цены страницы: база ChooseProviders ·
    отчёт собирается скриптом <code>tools/cost_report.py</code>
  </p>
  <nav class="toc">
    <a href="#data">Данные</a>
    <a href="#prices">Цены</a>
    <a href="#sessions">Сессии</a>
    <a href="#formula">Формула</a>
    <a href="#sensitivity">Чувствительность</a>
    <a href="#ranking">Рейтинг</a>
    <a href="#conclusions">Выводы</a>
    <a href="#appendix">Методика</a>
  </nav>
</header>
"""


def section_overview(data: dict) -> str:
    totals = data["totals"]
    output = data["output"]
    providers = data["providers"]
    rows = []
    for name, entry in sorted(providers.items(), key=lambda kv: -kv[1]["cost"]):
        rows.append(
            f"<tr><td>{esc(name) or '—'}</td><td class='num'>{fmt_int(entry['n'])}</td>"
            f"<td class='num'>{compact_tokens(entry['in'])}</td>"
            f"<td class='num'>{compact_tokens(entry['out'])}</td>"
            f"<td class='num'>{fmt_pct(entry['hit'])}</td>"
            f"<td class='num'>{fmt_money(entry['cost'])}</td>"
            f"<td class='num'>{fmt_pct(entry['share'])}</td>"
            f"<td class='num'>{fmt_int(entry['per_m'], 3)}</td></tr>"
        )
    hist = max(value for _, value in data["output_hist"]) or 1
    hist_rows = "".join(
        f"<div class='bar-row'><div class='bar-label'>{esc(label)}</div>"
        f"<div class='bar-track'><div class='bar-fill accent2' style='width:{value / hist * 100:.1f}%'></div></div>"
        f"<div class='bar-value'>{fmt_int(value)}</div></div>"
        for label, value in data["output_hist"]
    )
    return f"""
<section id="data">
  <h2><span>1</span> Что лежит в данных</h2>
  <div class="grid-2">
    <div class="card">
      <h3>Провайдеры</h3>
      <table class="table compact">
        <thead><tr><th>Провайдер</th><th class="num">Запросов</th><th class="num">Вход</th>
        <th class="num">Выход</th><th class="num">Кэш</th><th class="num">Расход, ₽</th>
        <th class="num">Доля</th><th class="num">₽/M</th></tr></thead>
        <tbody>{''.join(rows)}</tbody>
      </table>
      <p class="note">Из 13 008 строк 1 402 — без токенов и без счёта (обрывы/ошибки), они не участвуют в расчётах.</p>
    </div>
    <div class="card">
      <h3>Ответы модели</h3>
      <p class="note">Медиана ответа — <b>{fmt_int(output["median"])}</b> токенов, среднее — <b>{fmt_int(output["mean"])}</b>,
      p90 — <b>{fmt_int(output["p90"])}</b>, p99 — <b>{fmt_int(output["p99"])}</b>, максимум — {fmt_int(output["max"])}.</p>
      <div class="bars">{hist_rows}</div>
      <p class="note">Лимит выхода в конфиге — 64 000 токенов. Это потолок, а не типичный ответ:
      реальные ответы в <b>60–200 раз</b> короче.</p>
    </div>
  </div>
  <div class="callout">
    <b>Главный вывод о данных.</b> Вход — почти весь трафик
    ({fmt_pct(totals["input"] / totals["tokens"])}), выход — лишь
    {fmt_pct(totals["output_share"], 2)}. Каждый следующий запрос отправляет весь контекст,
    но {fmt_pct(totals["hit"])} этого контекста приходит из кэша. Поэтому счёт определяет
    не «средний ответ», а цена кэша и доля попаданий.
  </div>
</section>
"""


def section_prices(data: dict) -> str:
    providers = data["providers"]
    rows = []
    for name, entry in sorted(providers.items(), key=lambda kv: -kv[1]["cost"]):
        page = entry["page"]
        implied = entry["implied"]
        if page is None:
            page_text = "<span class='muted'>нет на странице</span>"
            billing_text = "—"
        else:
            page_text = (
                f"{fmt_int(page['input'], 2)} / {fmt_int(page['output'], 2)} / "
                f"{fmt_int(page['cache'], 2) if page['cache'] is not None else '—'}"
            )
            billing_text = (
                f"{signed(entry['billing_error'])}"
                if entry["billing_error"] is not None
                else "—"
            )
            if entry["billing_error"] is not None and abs(entry["billing_error"]) <= 0.02:
                billing_text = f"<span class='good'>{billing_text}</span>"
        if implied and implied["input"]:
            implied_text = (
                f"{fmt_int(implied['input'], 2)} / {fmt_int(implied['output'], 2)} / "
                f"{fmt_int(implied['cache'], 2) if implied['cache'] is not None else '—'}"
            )
        else:
            implied_text = "<span class='muted'>нет расшифровки</span>"
        rows.append(
            f"<tr><td>{esc(name) or '—'}</td><td class='num'>{fmt_int(entry['n'])}</td>"
            f"<td class='num'>{fmt_int(entry['per_m'], 3)}</td>"
            f"<td>{page_text}</td><td>{implied_text}</td>"
            f"<td class='num'>{billing_text}</td></tr>"
        )
    return f"""
<section id="prices">
  <h2><span>2</span> Страница и счёт: цены совпадают</h2>
  <p>
    Для каждого запроса в выгрузке есть разбивка стоимости: отдельно вход без кэша,
    кэш и выход. Если разделить каждую статью на её токены, получаются фактические
    цены за 1M — их можно сравнить с тем, что приложение спарсило со страницы.
  </p>
  <table class="table">
    <thead><tr><th>Провайдер</th><th class="num">Запросов</th><th class="num">Факт ₽/M</th>
    <th>Страница: вход / выход / кэш</th>
    <th>Счёт: вход / выход / кэш (медиана)</th><th class="num">Биллинг по ценам страницы</th></tr></thead>
    <tbody>{''.join(rows)}</tbody>
  </table>
  <div class="grid-2">
    <div class="callout ok">
      <b>Что подтвердилось.</b> У Ambient, Pearl Research и DeepInfra цены страницы
      совпадают со счётом с точностью до 1 %: биллинг по фактическим токенам даёт
      ошибку −0,8 %, −0,5 % и −0,4 %. Единицы измерения и разбор страницы верные:
      цена указана за 1M токенов, кэш считается отдельно.
    </div>
    <div class="callout alert">
      <b>Где расхождения и почему.</b> Выгрузка покрывает месяц, а на странице —
      сегодняшняя цена. У Baidu, Alibaba, BytePlus и Morph цена менялась в течение
      месяца, у StreamLake/BytePlus/Morph часть запросов вообще без построчной
      расшифровки. <b>StepFun</b> израсходовал 16,5 % бюджета, но его сейчас нет
      на странице — приложение не может его оценить.
    </div>
  </div>
</section>
"""


def section_sessions(data: dict) -> str:
    traj = data["trajectory"]["points"]
    step = data["trajectory"]["step"]
    series = [
        {"name": "вход", "values": [p["in"] for p in traj], "color": PALETTE["accent"]},
        {"name": "из кэша", "values": [p["cached"] for p in traj], "color": PALETTE["accent2"]},
    ]
    chart = svg_line(series, y_format=lambda v: fmt_int(v / 1000) + "K", x_scale=step)
    hit = data["hit"]
    hit_series = [
        {
            "name": "доля кэша",
            "values": [hit["by_index"].get(i, 0) * 100 for i in range(0, 31)],
            "color": PALETTE["accent"],
        }
    ]
    hit_chart = svg_line(
        hit_series,
        height=220,
        y_max=100,
        y_format=lambda v: f"{v:.0f} %",
        x_ticks=6,
    )
    comp = data["compactions"]
    keep_median = statistics.median([c["keep"] for c in comp]) if comp else 0
    before_median = statistics.median([c["before"] for c in comp]) if comp else 0
    after_median = statistics.median([c["after"] for c in comp]) if comp else 0
    return f"""
<section id="sessions">
  <h2><span>3</span> Как выглядят реальные сессии</h2>
  <p>
    Контекст растёт постепенно — медианный прирост за запрос <b>674</b> токена
    (p90 — 3 340). Когда контекст упирается в предел, происходит компактизация:
    вход падает со ~320 тыс. до ~25–60 тыс. токенов.
  </p>
  <div class="card">
    <h3>Вся сессия: {fmt_int(data["trajectory"]["total"])} запросов с контекстом
    ({'' if step == 1 else f'показан каждый {step}-й'})</h3>
    {chart}
    <p class="note">Пилообразная линия: рост до ~320 тыс., затем сжатие. Кэш (оранжевый)
    почти повторяет вход — после первых запросов провайдер отдаёт из кэша 98–99 %.</p>
  </div>
  <div class="grid-2">
    <div class="card">
      <h3>Разгон кэша</h3>
      {hit_chart}
      <p class="note">Первый запрос — {fmt_pct(hit["by_index"].get(0, 0))}, к 20-му —
      {fmt_pct(hit["by_index"].get(20, 0))}. Медиана по всем запросам —
      {fmt_pct(hit["request_median"])}, по сессиям — {fmt_pct(hit["session_median"])}.</p>
    </div>
    <div class="card">
      <h3>Компактизации</h3>
      <table class="table compact">
        <tbody>
          <tr><td>Событий</td><td class="num">{fmt_int(len(comp))} в 8 сессиях</td></tr>
          <tr><td>Вход до сжатия</td><td class="num">{fmt_int(before_median)} (медиана)</td></tr>
          <tr><td>Вход после</td><td class="num">{fmt_int(after_median)}</td></tr>
          <tr><td>Остаток (keep)</td><td class="num">{fmt_pct(keep_median)}</td></tr>
          <tr><td>Разброс keep</td><td class="num">7–42 %</td></tr>
        </tbody>
      </table>
      <p class="note">Порог сжатия ≈ <b>316 000–322 000</b> токенов — это ровно
      «лимит контекста минус резерв на ответ» (380 000 − 64 000), а не сам лимит 380 000.</p>
    </div>
  </div>
  <div class="grid-2">
    <div class="card">
      <h3>Вход одного запроса</h3>
      {bars([(label, value, fmt_int(value)) for label, value in data["input_hist"]])}
    </div>
    <div class="card">
      <h3>Длина сессий и кэш</h3>
      <table class="table compact">
        <thead><tr><th>Запросов</th><th class="num">Сессий</th><th class="num">Кэш</th>
        <th class="num">₽/M (медиана)</th></tr></thead>
        <tbody>
          {''.join(
              f"<tr><td>{esc(item['label'])}</td><td class='num'>{item['count']}</td>"
              f"<td class='num'>{fmt_pct(item['hit'])}</td>"
              f"<td class='num'>{fmt_int(item['per_m'], 2)}</td></tr>"
              for item in data["length"]
          )}
        </tbody>
      </table>
      <p class="note">Короткие сессии дороже на токен: кэш не успевает разогреться,
      а ответ — заметная доля входа.</p>
    </div>
  </div>
</section>
"""


def section_validation(data: dict) -> str:
    rows = []
    points = []
    errors = []
    errors_long = []
    errors_match = []
    buckets = {"20–50": (20, 50), "51–200": (51, 200), "201+": (201, 10**9)}
    bucket_errors: dict[str, list[float]] = {label: [] for label in buckets}
    for session in sorted(data["sessions"], key=lambda s: -s["n"]):
        if session["n"] < 20 or session["model_per_m"] is None or session["model_error"] is None:
            continue
        actual = session["per_m"]
        billing = session["billing_per_m"]
        model = session["model_per_m"]
        error = session["model_error"]
        errors.append(error)
        if session["n"] >= 100:
            errors_long.append(error)
        if abs(session["price_error"]) <= 0.02:
            errors_match.append(error)
        for label, (low, high) in buckets.items():
            if low <= session["n"] <= high:
                bucket_errors[label].append(error)
        points.append((billing, model))
        css = "good" if abs(error) <= 0.1 else ("warn-cell" if abs(error) <= 0.25 else "bad")
        price_css = "good" if abs(session["price_error"]) <= 0.02 else "muted"
        rows.append(
            f"<tr><td class='mono'>{esc(session['id'][4:14])}</td>"
            f"<td>{esc(session['provider'])}</td><td class='num'>{fmt_int(session['n'])}</td>"
            f"<td class='num'>{fmt_pct(session['hit'])}</td>"
            f"<td class='num'>{fmt_int(session['avg_in'])}</td>"
            f"<td class='num'>{fmt_int(session['avg_out'])}</td>"
            f"<td class='num'>{fmt_int(actual, 3)} / <span class='{price_css}'>"
            f"{fmt_int(billing, 3)}</span></td>"
            f"<td class='num'>{fmt_int(model, 3)}</td>"
            f"<td class='num {css}'>{signed(error)}</td>"
            f"<td class='num {price_css}'>{signed(session['price_error'])}</td></tr>"
        )
    within = sum(1 for error in errors if abs(error) <= 0.1)
    within_long = sum(1 for error in errors_long if abs(error) <= 0.1)
    median = statistics.median(errors)
    mape = statistics.mean(abs(e) for e in errors)
    bucket_rows = "".join(
        f"<tr><td>{label}</td><td class='num'>{len(bucket_errors[label])}</td>"
        f"<td class='num'>{fmt_pct(statistics.mean(abs(e) for e in bucket_errors[label])) if bucket_errors[label] else '—'}</td>"
        f"<td class='num'>{signed(statistics.median(bucket_errors[label])) if bucket_errors[label] else '—'}</td></tr>"
        for label in buckets
    )
    match_text = (
        f"Там, где цены страницы совпадают со счётом (±2 %), — {len(errors_match)} сессий, "
        f"медиана {signed(statistics.median(errors_match))}, "
        f"MAPE {fmt_pct(statistics.mean(abs(e) for e in errors_match))}."
        if errors_match
        else ""
    )
    moves = sorted(
        (
            (abs(entry["billing_error"]), name, entry["billing_error"])
            for name, entry in data["providers"].items()
            if entry["billing_error"] is not None and entry["n"] >= 50
        ),
        reverse=True,
    )[:4]
    moves_text = ", ".join(f"{esc(name)} {signed(error)}" for _, name, error in moves)
    return f"""
<section id="formula">
  <h2><span>4</span> Работает ли формула</h2>
  <p>
    Проверка устроена так: берём каждую сессию, подставляем в формулу её реальные
    параметры (максимальный контекст, средний ответ, кэш-хит, число сжатий, остаток
    после сжатия) и сравниваем полученную цену за 1M с той, что даёт счёт по
    <i>сегодняшним</i> ценам страницы. Колонка «Факт / счёт» показывает сразу оба
    числа: расхождение между ними — это дрейф цены за месяц, а не ошибка формулы.
  </p>
  <div class="grid-2">
    <div class="card">
      <h3>Счёт по ценам страницы против модели</h3>
      {svg_scatter(points)}
      <p class="note">Все сессии с 20+ запросами. Точки около пунктира — формула
      предсказывает цену точно; выбросы — короткие сессии и один очень длинный
      диалог с входом выше лимита контекста.</p>
    </div>
    <div class="card">
      <h3>Итог проверки</h3>
      <ul class="summary-list">
        <li>Сессий с 20+ запросами: <b>{len(errors)}</b></li>
        <li>Медианная ошибка: <b>{signed(median)}</b></li>
        <li>MAPE: <b>{fmt_pct(mape)}</b></li>
        <li>В пределах ±10 %: <b>{within} из {len(errors)}</b></li>
        <li>Сессии 100+ запросов: MAPE <b>{fmt_pct(statistics.mean(abs(e) for e in errors_long)) if errors_long else '—'}</b>,
        в ±10 % — <b>{within_long} из {len(errors_long)}</b></li>
      </ul>
      <table class="table compact">
        <thead><tr><th>Запросов</th><th class="num">Сессий</th><th class="num">MAPE</th>
        <th class="num">Медиана</th></tr></thead>
        <tbody>{bucket_rows}</tbody>
      </table>
      <p class="note">Чем длиннее сессия, тем точнее: формула описывает полный цикл
      контекста, а короткие сессии не успевают его заполнить.</p>
    </div>
  </div>
  <table class="table">
    <thead><tr><th>Сессия</th><th>Провайдер</th><th class="num">Запросов</th><th class="num">Кэш</th>
    <th class="num">Ср. вход</th><th class="num">Ср. ответ</th>
    <th class="num">Факт / счёт ₽/M</th><th class="num">Модель ₽/M</th>
    <th class="num">Ошибка</th><th class="num">Цена стр.</th></tr></thead>
    <tbody>{''.join(rows)}</tbody>
  </table>
  <div class="callout">
    <b>Разделение ошибок.</b> «Цена стр.» — это разница между счётом по сегодняшним
    ценам страницы и фактическим счётом. Она объясняет часть расхождений: сильнее
    всего цены разошлись у {moves_text}. Если её убрать, структурная ошибка формулы —
    медиана <b>{signed(median)}</b>, MAPE <b>{fmt_pct(mape)}</b>, в пределах ±10 % —
    <b>{within} из {len(errors)}</b>.
    {match_text} <b>Сама формула верна, а неверными были её настройки по умолчанию</b>:
    старые параметры давали для Pearl Research 4,16 ₽/M — в 5,3 раза больше реального
    счёта (0,785 ₽/M).
  </div>
</section>
"""


def section_sensitivity(data: dict) -> str:
    sens = data["sensitivity"]
    series = []
    colors = [PALETTE["accent"], PALETTE["accent2"], PALETTE["good"], PALETTE["bad"], "#7a4fd6"]
    for index, (name, entry) in enumerate(sens["providers"].items()):
        series.append(
            {
                "name": name,
                "values": [entry["series"][hit] for hit in sens["hits"]],
                "color": colors[index % len(colors)],
                "dash": index > 2,
            }
        )
    chart = svg_line(
        series,
        height=320,
        y_max=11.0,
        y_format=lambda v: fmt_int(v, 1),
        x_labels=[fmt_pct(hit, 0) for hit in sens["hits"]],
        x_ticks=len(sens["hits"]) - 1,
    )
    output_rows = "".join(
        f"<tr><td class='num'>{fmt_int(out)}</td><td class='num'>{fmt_int(value, 2)}</td>"
        f"<td>{'реальные данные' if out in (334, 718) else ('прежнее значение' if out == 64000 else '')}</td></tr>"
        for out, value in sens["outputs"]
    )
    rows = "".join(
        f"<tr><td>{esc(s.title)}</td><td class='num'>{fmt_pct(s.cache_hit)}</td>"
        f"<td>{esc(s.note)}</td></tr>"
        for s in SCENARIOS
    )
    return f"""
<section id="sensitivity">
  <h2><span>5</span> Чувствительность: что реально двигает цену</h2>
  <div class="grid-2">
    <div class="card">
      <h3>Цена от доли кэша (C=316k, O=1024)</h3>
      {chart}
      <p class="note">При 0–50 % кэша цена определяется ценой входа; после 90 % —
      ценой кэша. Наклон крутой: разница 90 % → 99 % — это ещё в 1,8–2,5 раза.</p>
    </div>
    <div class="card">
      <h3>Цена от среднего ответа (Pearl, h=97 %)</h3>
      <table class="table compact">
        <thead><tr><th class="num">O, токенов</th><th class="num">₽/M</th><th></th></tr></thead>
        <tbody>{output_rows}</tbody>
      </table>
      <p class="note">Ответ влияет только когда он большой: 334 → 1 024 токена
      добавляют ~0,15 ₽/M, а 64 000 (старое значение) — <b>+9,3 ₽/M</b>, в 13 раз
      больше реальной цены.</p>
    </div>
  </div>
  <table class="table">
    <thead><tr><th>Сценарий</th><th class="num">Кэш-хит</th><th>Смысл</th></tr></thead>
    <tbody>{rows}</tbody>
  </table>
  <p class="note">Почему именно такие числа: 70 % — первые запросы сессии, пока префикс
  ещё не закэширован (в данных 64–70 %); 97 % — кэш-хит, взвешенный по токенам
  (97,2 %); 99 % — медиана отдельного запроса (99,4 %) и типичный режим длинной сессии.
  Медиана по сессиям ниже — 92,6 % — потому что короткие сессии почти не используют кэш.</p>
  <div class="callout alert">
    <b>Почему старые настройки ошибались в 5–10 раз.</b> Они подставляли в «средний
    ответ» лимит 64 000 токенов (реально ~1 000) и считали, что из кэша приходит
    0–70 % (реально 95–99 % на длинной сессии). Оба допущения завышали цену:
    ответ становился 24 % токенов вместо 0,5 %, а вход оплачивался почти целиком.
  </div>
</section>
"""


def section_ranking(data: dict) -> str:
    new = data["rankings"]["new"]
    old = {entry["provider"]: entry for entry in data["rankings"]["old"]}
    rows = []
    for entry in new[:15]:
        previous = old.get(entry["provider"])
        delta = ""
        if previous is not None:
            change = previous["place"] - entry["place"]
            if change > 0:
                delta = f"<span class='good'>↑{change}</span>"
            elif change < 0:
                delta = f"<span class='bad'>↓{-change}</span>"
            else:
                delta = "<span class='muted'>=</span>"
        rows.append(
            f"<tr><td class='num'>{entry['place']}</td><td>{esc(entry['provider'])}</td>"
            f"<td class='num'>{fmt_int(entry['input'], 2)}</td>"
            f"<td class='num'>{fmt_int(entry['output'], 2)}</td>"
            f"<td class='num'>{fmt_int(entry['cache'], 2) if entry['cache'] is not None else '—'}</td>"
            f"<td class='num'>{fmt_int(entry['per_m'], 3)}</td>"
            f"<td class='num'>{delta}</td></tr>"
        )
    movers = [entry for entry in new if entry["old_place"] is not None]
    improved = sorted(movers, key=lambda entry: entry["old_place"] - entry["place"], reverse=True)[:5]
    worsened = sorted(movers, key=lambda entry: entry["place"] - entry["old_place"], reverse=True)[:5]

    def mover_list(entries: list[dict]) -> str:
        return "<ul class='summary-list movers'>" + "".join(
            f"<li><b>{esc(entry['provider'])}</b> "
            f"<span class='muted'>{entry['old_place']} → {entry['place']}</span> "
            f"<span class='num'>{fmt_int(entry['per_m'], 2)} ₽/M</span></li>"
            for entry in entries
        ) + "</ul>"

    return f"""
<section id="ranking">
  <h2><span>6</span> Как меняется рейтинг провайдеров</h2>
  <p>
    Слева — прежние настройки (ответ 64k, кэш 70 %, контекст 380k), справа —
    калиброванные (ответ 1 024, кэш 97 %, контекст 316k). Порядок меняется заметно:
    при высоком кэше выигрывает тот, у кого дешёвый кэш, а не дешёвый вход или выход.
  </p>
  <div class="grid-2">
    <div class="card">
      <h3>Топ-15 после калибровки</h3>
      <table class="table compact">
        <thead><tr><th class="num">#</th><th>Провайдер</th><th class="num">Вход</th>
        <th class="num">Выход</th><th class="num">Кэш</th><th class="num">₽/M</th>
        <th class="num">Δ</th></tr></thead>
        <tbody>{''.join(rows)}</tbody>
      </table>
    </div>
    <div class="card">
      <h3>Кто выиграл и кто потерял</h3>
      <p class="note">Поднялись в рейтинге (стали выгоднее на фоне остальных):</p>
      {mover_list(improved)}
      <p class="note" style="margin-top:14px">Опустились в рейтинге:</p>
      {mover_list(worsened)}
      <p class="note">Позиции — среди 46 провайдеров со страницы; цена — в сценарии
      «Нормальный» после калибровки.</p>
    </div>
  </div>
  <div class="callout">
    <b>Практический смысл.</b> «Дешёвый вход» (Sail Research: 4,71 ₽) при 97–99 %
    кэша почти не важен — вы платите за кэш (0,82 ₽ против 0,18–0,35 ₽ у лидеров).
    Зато Alibaba и Pareto Inference, у которых дешёвый кэш и умеренный вход, поднимаются
    в топ. Именно поэтому цена кэша должна быть на видном месте.
  </div>
</section>
"""


def section_conclusions(data: dict) -> str:
    return f"""
<section id="conclusions">
  <h2><span>7</span> Что сделано и что делать дальше</h2>
  <div class="grid-2">
    <div class="card">
      <h3>Уже исправлено в приложении</h3>
      <ol class="summary-list">
        <li><b>Средний ответ</b> по умолчанию — 1 024 токена вместо лимита 64 000
        (реальные медиана/среднее — 334/718).</li>
        <li><b>Контекст</b> берётся из конфига за вычетом резерва на ответ:
        380 000 − 64 000 = 316 000, как в реальных компактизациях.</li>
        <li><b>Сценарии</b>: 70 / 97 / 99 % кэша вместо 0 / 70 / 95 %.</li>
        <li><b>Остаток после сжатия</b> — 15 % вместо 10 % (наблюдения 7–42 %).</li>
        <li>В карточках и формуле видно <b>число запросов</b> в сессии и средний вход.</li>
      </ol>
    </div>
    <div class="card">
      <h3>Что стоит добавить</h3>
      <ol class="summary-list">
        <li><b>Импорт выгрузки активности</b> (этот CSV) — чтобы приложение считало
        профиль по вашим настоящим запросам, а не по константам.</li>
        <li><b>Цена кэша в таблице — первым делом</b>: при 97 %+ она определяет счёт.</li>
        <li><b>Отдельный сценарий «короткая сессия»</b> — с меньшим средним контекстом:
        формула цикла ошибается на коротких сессиях на ±20 %, потому что контекст
        не успевает заполниться.</li>
        <li><b>История цен и сверка со счетами</b>: StepFun (16,5 % расходов) сейчас
        вообще нет на странице; у Baidu/Alibaba прайс за месяц менялся.</li>
        <li><b>Скорость</b> как второй критерий: медиана
        {fmt_int(data["totals"]["latency"], 1)} с, p90 — {fmt_int(data["totals"]["latency_p90"], 0)} с.</li>
      </ol>
    </div>
  </div>
  <h3>Ограничения анализа</h3>
  <ul class="summary-list">
    <li>Один пользователь, одна модель, один маршрутизатор — выводы о ценах не переносятся
    на другие модели автоматически.</li>
    <li>1 344 запроса (11 %) без построчной расшифровки: у них есть только итоговый
    <code>amount</code>; цены страницы для этих сессий могут отличаться.</li>
    <li>Формула — модель длинной сессии: она не учитывает разгон кэша по первым
    запросам и колебания длины ответа внутри сессии.</li>
    <li>Кэш-райт в данных отсутствует (0 токенов): для провайдеров с платной записью
    кэша модель нужно расширять.</li>
    <li>Цены страницы — на {esc(data["meta"]["to"].strftime("%d.%m.%Y"))}; за месяц
    они менялись, поэтому сверка «страница vs счёт» корректна только для периодов
    с совпадающим прайсом.</li>
  </ul>
</section>
"""


def section_appendix(data: dict) -> str:
    return """
<section id="appendix">
  <h2><span>8</span> Методика и как пересчитать</h2>
  <div class="grid-2">
    <div class="card">
      <h3>Формула</h3>
      <pre class="formula">C   предел контекста (316 000)
O   средний ответ (1 024)
C₀  остаток после сжатия: keep·C (15 %)
K   число циклов (3)

S = (C − C₀) / O                     шагов в полном цикле
вход цикла ≈ S·C₀ + O·S·(S−1)/2      сумма префиксов
выход цикла = C − C₀
компактизация: читаем C, пишем C₀

вход = h·кэш + (1−h)·полный вход
₽/M  = стоимость сессии / все токены × 1M</pre>
    </div>
    <div class="card">
      <h3>Пересчёт</h3>
      <pre class="formula">.venv\\Scripts\\python -m chooseproviders --fetch
.venv\\Scripts\\python tools\\cost_report.py

# результат:
reports\\cost-analysis.html</pre>
      <p class="note">Скрипт читает <code>activity_2026-11-28.csv</code> и базу
      <code>prices.db</code>, ничего не изменяет. Отчёт автономный: один HTML-файл
      без внешних ресурсов.</p>
    </div>
  </div>
</section>
"""


STYLE = """
:root {
  --bg: #f6f7f9;
  --panel: #ffffff;
  --text: #1f2430;
  --muted: #6b7280;
  --border: #e3e7ee;
  --accent: #2d67f6;
  --accent2: #c25e00;
  --accent-soft: #e8efff;
  --good: #1b6e2e;
  --bad: #b3261e;
  --warn-bg: #fff4e5;
  --warn-border: #b06a10;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #14161a;
    --panel: #1d2026;
    --text: #e8eaee;
    --muted: #9aa1ab;
    --border: #2c3038;
    --accent: #7aa2ff;
    --accent2: #ffb86b;
    --accent-soft: #1c2740;
    --good: #7ee787;
    --bad: #ff8a80;
    --warn-bg: #2a2115;
    --warn-border: #f0c48a;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0; padding: 0 20px 60px;
  background: var(--bg); color: var(--text);
  font: 15px/1.55 "Segoe UI", system-ui, -apple-system, sans-serif;
}
main { max-width: 1120px; margin: 0 auto; }
.hero { padding: 40px 0 10px; }
.eyebrow { text-transform: uppercase; letter-spacing: .12em; font-size: 12px;
  color: var(--accent); font-weight: 700; }
h1 { font-size: 40px; line-height: 1.1; margin: 8px 0 12px; letter-spacing: -.02em; }
.lead { color: var(--muted); max-width: 800px; font-size: 16px; }
.kpis { display: grid; grid-template-columns: repeat(5, 1fr); gap: 10px; margin: 26px 0 10px; }
.kpi { background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 12px 14px; }
.kpi-value { font-size: 21px; font-weight: 700; white-space: nowrap; }
.kpi-label { color: var(--muted); font-size: 12px; margin-top: 2px; }
.source { color: var(--muted); font-size: 12px; }
nav.toc { display: flex; flex-wrap: wrap; gap: 8px; margin: 18px 0 0; }
nav.toc a { color: var(--muted); text-decoration: none; font-size: 13px;
  border: 1px solid var(--border); background: var(--panel); padding: 4px 10px;
  border-radius: 999px; }
nav.toc a:hover { color: var(--accent); border-color: var(--accent); }
section { margin: 38px 0 0; scroll-margin-top: 20px; }
h2 { font-size: 24px; margin: 0 0 12px; display: flex; gap: 10px; align-items: baseline; }
h2 span { display: inline-flex; width: 28px; height: 28px; border-radius: 8px;
  background: var(--accent-soft); color: var(--accent); align-items: center;
  justify-content: center; font-size: 14px; font-weight: 700; }
h3 { font-size: 16px; margin: 0 0 10px; }
p { margin: 0 0 12px; }
.grid-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; margin: 14px 0; }
.card { background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 16px; }
.note { color: var(--muted); font-size: 13px; }
.muted { color: var(--muted); }
.good { color: var(--good); font-weight: 600; }
.bad { color: var(--bad); font-weight: 600; }
.warn-cell { color: var(--warn-border); font-weight: 600; }
.mono { font-family: Consolas, "Cascadia Mono", monospace; font-size: 12px; color: var(--muted); }
.table { width: 100%; border-collapse: collapse; background: var(--panel);
  border: 1px solid var(--border); border-radius: 10px; overflow: hidden; font-size: 13.5px; }
.table th, .table td { padding: 8px 10px; text-align: left; border-bottom: 1px solid var(--border); }
.table th { font-weight: 600; color: var(--muted); font-size: 12px; text-transform: uppercase;
  letter-spacing: .03em; }
.table tbody tr:nth-child(even) { background: color-mix(in srgb, var(--border) 22%, transparent); }
.table tbody tr:last-child td { border-bottom: none; }
.table .num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
.table.compact th, .table.compact td { padding: 6px 8px; font-size: 13px; }
.callout { border: 1px solid var(--border); border-left: 4px solid var(--accent);
  background: var(--panel); border-radius: 10px; padding: 14px 16px; margin: 14px 0; }
.callout.ok { border-left-color: var(--good); }
.callout.alert { border-left-color: var(--warn-border); background: var(--warn-bg); }
.chart { width: 100%; height: auto; display: block; }
.chart .tick { fill: var(--muted); font-size: 11px; }
.chart .legend { fill: var(--muted); font-size: 11px; }
.bars { margin: 6px 0; }
.bar-row { display: grid; grid-template-columns: 104px 1fr 64px; gap: 8px;
  align-items: center; margin: 4px 0; font-size: 12.5px; }
.bar-label { color: var(--muted); white-space: nowrap; }
.bar-track { background: var(--border); border-radius: 4px; height: 10px; overflow: hidden; }
.bar-fill { background: var(--accent); height: 100%; border-radius: 4px; }
.bar-fill.accent2 { background: var(--accent2); }
.bar-value { text-align: right; font-variant-numeric: tabular-nums; }
.summary-list { margin: 0; padding-left: 20px; }
.summary-list li { margin: 6px 0; }
.movers .num { float: right; color: var(--muted); font-variant-numeric: tabular-nums; }
.formula { background: var(--bg); border: 1px solid var(--border); border-radius: 8px;
  padding: 12px; overflow-x: auto; font: 12.5px/1.5 Consolas, "Cascadia Mono", monospace; }
code { background: color-mix(in srgb, var(--border) 45%, transparent);
  padding: 1px 5px; border-radius: 4px; font-size: 12.5px; }
footer { color: var(--muted); font-size: 12px; margin-top: 40px; text-align: center; }
@media (max-width: 900px) {
  .kpis { grid-template-columns: repeat(2, 1fr); }
  .grid-2 { grid-template-columns: 1fr; }
  h1 { font-size: 30px; }
}
"""


def render(data: dict, source: Path) -> str:
    sections = "".join(
        [
            section_hero(data, source),
            section_overview(data),
            section_prices(data),
            section_sessions(data),
            section_validation(data),
            section_sensitivity(data),
            section_ranking(data),
            section_conclusions(data),
            section_appendix(data),
        ]
    )
    generated = datetime.now().strftime("%d.%m.%Y %H:%M")
    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Стоимость сессии: проверка на реальных данных</title>
<style>{STYLE}</style>
</head>
<body>
<main>
{sections}
<footer>Собрано {generated} · ChooseProviders · {esc(source.name)}</footer>
</main>
</body>
</html>
"""


def main() -> None:
    source = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_CSV
    if not source.exists():
        raise SystemExit(f"нет файла: {source}")
    rows = load_rows(source)
    quotes = load_quotes()
    data = analyze(rows, quotes)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(render(data, source), encoding="utf-8")
    print(f"готово: {OUTPUT}")
    print(f"строк {data['meta']['rows']}, запросов с ценой {data['meta']['valid']}")
    print(f"факт: {fmt_money(data['totals']['cost'])}, {fmt_int(data['totals']['per_m'], 3)} ₽/M")


if __name__ == "__main__":
    main()
