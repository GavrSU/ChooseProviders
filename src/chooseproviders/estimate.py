"""Оценка стоимости сессии у провайдера.

Сценарий работы: модель стартует с пустым контекстом, отвечает, контекст растёт до
предела, происходит компактизация (контекст сжимается до доли `keep`), затем он снова
заполняется — и так `cycles` раз.

Из этого получается главное: каждый следующий запрос отправляет весь накопленный
контекст, поэтому суммарный вход растёт квадратично, а с префиксным кэшем большая его
часть оплачивается по цене кэша. Поэтому «хороший» сценарий (кэш работает) и «плохой»
(кэш не работает) дают разные цены у одного и того же провайдера.

Все цены — ₽ за 1M токенов, результат нормируется на 1M обработанных токенов,
чтобы провайдеров можно было сравнивать между собой.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .models import ProviderQuote

MILLION = 1_000_000.0


def fmt_int(value: float) -> str:
    return f"{round(value):,}".replace(",", " ")


def parse_size(text: str | None) -> int | None:
    """«1M» -> 1 000 000, «393K» -> 393 000, «380 000» -> 380000."""
    if not text:
        return None
    cleaned = (
        str(text).strip().lower().replace(" ", "").replace("\u00a0", "").replace(",", ".")
    )
    match = re.match(r"^([\d.]+)\s*([kmgt]?)", cleaned)
    if not match:
        return None
    try:
        value = float(match.group(1))
    except ValueError:
        return None
    factor = {"": 1, "k": 1_000, "m": 1_000_000, "g": 1_000_000_000, "t": 10**12}
    return int(value * factor[match.group(2)])


def fmt_money(value: float) -> str:
    text = f"{value:,.2f}".replace(",", " ").replace(".", ",")
    return f"{text} ₽"


def fmt_num(value: float, digits: int = 2) -> str:
    return f"{value:,.{digits}f}".replace(",", " ").replace(".", ",")


def plural_ru(value: int, one: str, few: str, many: str) -> str:
    """5 окон, 2 окна, 1 окно."""
    number = abs(int(value))
    if number % 10 == 1 and number % 100 != 11:
        return one
    if 2 <= number % 10 <= 4 and not 12 <= number % 100 <= 14:
        return few
    return many


@dataclass(frozen=True)
class Workload:
    """Параметры сессии: сколько контекста, сколько пишет модель, сколько циклов."""

    context: int = 316_000
    output: int = 1_024
    cycles: int = 3
    keep: float = 0.15

    @property
    def kept(self) -> float:
        """Сколько контекста остаётся после компактизации."""
        return self.context * self.keep

    def is_valid(self) -> bool:
        return self.context > 0 and self.output > 0 and self.cycles >= 1 and 0 <= self.keep < 0.9


DEFAULT_CONTEXT = 128_000
TYPICAL_OUTPUT = 1_024
FILL_TARGET = 1_000_000
# Первый запрос каждого окна контекста считается холодным: кэш ещё не содержит
# новый префикс. Дальше работает сценарий (70/97/99 %).
COLD_HIT = 0.0


def workload_from_limits(
    config_context: int | None,
    config_output: int | None,
    page_context: int | None,
    page_output: int | None,
) -> tuple[Workload, str]:
    """Собрать условия сессии из конфига OpenCode или характеристик страницы.

    Контекст — это предел, после которого начинается компактизация; поэтому из
    него вычитается резерв на ответ. Средний ответ — типичный, а не лимит выхода.
    """
    known_output = config_output or page_output

    if config_context:
        context = max(1_000, config_context - (known_output or 0))
        context_origin = "конфиг − резерв" if known_output else "конфиг"
    elif page_context:
        context = max(1_000, page_context - (known_output or 0))
        context_origin = "страница − резерв" if known_output else "страница"
    else:
        context, context_origin = DEFAULT_CONTEXT, "по умолчанию"

    if known_output and known_output < TYPICAL_OUTPUT:
        output = known_output
        output_origin = "конфиг" if config_output else "страница"
    else:
        output, output_origin = TYPICAL_OUTPUT, "типичный"

    source = (
        f"C {fmt_int(context)} — {context_origin} · "
        f"O {fmt_int(output)} — {output_origin}"
    )
    return Workload(context=context, output=output, cycles=3, keep=0.15), source


@dataclass(frozen=True)
class TargetPoint:
    """Точка графика для конкретного объёма нового контекста."""

    target: float
    new_context: float
    cost: float
    total_tokens: float
    per_million: float
    fill_per_million: float
    windows: int
    compactions: int


@dataclass(frozen=True)
class SimulationPoint:
    """Событие симуляции: сколько контекста и сколько денег накоплено."""

    new_context: float
    context: float
    request_cost: float
    cumulative_cost: float


def target_estimate(
    quote: ProviderQuote,
    workload: Workload,
    scenario: Scenario,
    target: float,
    growth: float | None = None,
) -> TargetPoint:
    """Цена для конкретного объёма новых токенов контекста."""
    context = float(workload.context)
    kept = workload.kept
    step = float(growth if growth is not None else workload.output)
    output = float(workload.output)
    windows = _fill_windows(context, kept, step, output, target)
    totals = _totals(quote, windows, scenario)
    new_context = sum(window.growth for window in windows)
    per_million = (
        totals.cost / totals.total_tokens * MILLION
        if totals.total_tokens > 0
        else 0.0
    )
    fill_per_million = (
        totals.cost / new_context * MILLION if new_context > 0 else 0.0
    )
    return TargetPoint(
        target=float(target),
        new_context=new_context,
        cost=totals.cost,
        total_tokens=totals.total_tokens,
        per_million=per_million,
        fill_per_million=fill_per_million,
        windows=len(windows),
        compactions=sum(1 for window in windows if window.compaction_read > 0),
    )


def _request_cost(
    quote: ProviderQuote,
    scenario: Scenario,
    prompt: float,
    output: float,
    cold_prompt: float,
) -> float:
    input_price = quote.input_rub
    cache_price = quote.cache_read_rub if quote.cache_read_rub is not None else input_price
    cold_price = quote.cache_write_rub if quote.cache_write_rub is not None else input_price
    cold = max(0.0, min(prompt, cold_prompt))
    hot = max(0.0, prompt - cold)
    cached = hot * scenario.cache_hit
    missed = hot * (1.0 - scenario.cache_hit)
    return (
        cold * cold_price
        + cached * cache_price
        + missed * input_price
        + max(0.0, output) * quote.output_rub
    ) / MILLION


@dataclass(frozen=True)
class FillEvent:
    """Один шаг заполнения: запрос модели или компактизация окна."""

    new_context: float
    context: float
    prompt: float
    output: float
    cold: float
    compaction: bool = False


def _fill_events(
    workload: Workload, target: float, growth: float | None = None
) -> list[FillEvent]:
    """События заполнения контекста без цен.

    Одинаковы для всех провайдеров: зависят только от лимита `context`,
    доли `keep`, шага роста и цели.
    """
    context = float(workload.context)
    kept = workload.kept
    step = float(growth if growth is not None else workload.output)
    output = float(workload.output)
    windows = _fill_windows(context, kept, step, output, target)
    events: list[FillEvent] = []
    new_context = 0.0
    for window in windows:
        requests = max(1, int(round(window.steps)))
        growth_per_request = window.growth / requests
        for index in range(requests):
            prompt = window.start + growth_per_request * index
            cold = window.start if index == 0 else 0.0
            new_context += growth_per_request
            events.append(
                FillEvent(
                    new_context=new_context,
                    context=min(window.end, prompt + growth_per_request),
                    prompt=prompt,
                    output=output,
                    cold=cold,
                )
            )
        if window.compaction_read > 0:
            events.append(
                FillEvent(
                    new_context=new_context,
                    context=kept,
                    prompt=window.compaction_read,
                    output=window.compaction_write,
                    cold=0.0,
                    compaction=True,
                )
            )
    return events


def fill_events(
    workload: Workload, target: float = FILL_TARGET, growth: float | None = None
) -> list[tuple[float, float]]:
    """Заполненность окна: (накопленный новый контекст, контекст в окне).

    Не зависит от провайдера — на графике достаточно одной линии.
    """
    return [
        (event.new_context, event.context)
        for event in _fill_events(workload, target, growth)
    ]


def simulation(
    quote: ProviderQuote,
    workload: Workload,
    scenario: Scenario,
    target: float = FILL_TARGET,
    growth: float | None = None,
) -> list[SimulationPoint]:
    """События заполнения контекста и накопления стоимости.

    X — накопленный новый контекст, а не время. Компактизация добавляет
    отдельную точку с тем же X и сброшенным контекстом.
    """
    started = SimulationPoint(0.0, 0.0, 0.0, 0.0)
    points = [started]
    if quote.input_rub <= 0 or quote.output_rub <= 0:
        return points
    cumulative = 0.0
    for event in _fill_events(workload, target, growth):
        cost = _request_cost(quote, scenario, event.prompt, event.output, event.cold)
        cumulative += cost
        points.append(
            SimulationPoint(
                new_context=event.new_context,
                context=event.context,
                request_cost=cost,
                cumulative_cost=cumulative,
            )
        )
    return points


@dataclass(frozen=True)
class Scenario:
    key: str
    title: str
    cache_hit: float
    note: str


SCENARIOS = (
    Scenario(
        "bad",
        "Плохой",
        0.70,
        "короткая сессия или слабый кэш — из кэша приходит ~70 % входа",
    ),
    Scenario(
        "normal",
        "Нормальный",
        0.97,
        "длинная сессия — из кэша приходит ~97 % входа",
    ),
    Scenario(
        "good",
        "Хороший",
        0.99,
        "долгая сессия — префикс почти целиком из кэша",
    ),
)

SCENARIO_BY_KEY = {scenario.key: scenario for scenario in SCENARIOS}


def effective_input_price(quote: ProviderQuote, cache_hit: float) -> float:
    """Средняя цена входа с учётом кэша, ₽ за 1M токенов.

    Именно она определяет счёт в долгой сессии: при 95–99 % кэша вход почти
    весь оплачивается по цене кэша, а не по обычной цене входа.
    """
    cache_price = quote.cache_read_rub if quote.cache_read_rub is not None else quote.input_rub
    return quote.input_rub * (1 - cache_hit) + cache_price * cache_hit


def warmup_cost(quote: ProviderQuote, tokens: int) -> float:
    """Сколько стоит разово прогреть кэш на `tokens` токенов, ₽.

    Если API дал отдельную цену записи в кэш — используем её. Иначе считаем
    по обычной цене входа.
    """
    price = quote.cache_write_rub
    if price is None:
        price = quote.input_rub
    return max(0, tokens) * price / MILLION


@dataclass
class Estimate:
    scenario: Scenario
    provider: str
    workload: Workload

    # геометрия одного «полного» цикла (после компактизации)
    steps: float = 0.0
    cycle_prompt: float = 0.0
    cycle_output: float = 0.0

    # вся сессия
    total_prompt: float = 0.0
    total_output: float = 0.0
    compaction_reads: float = 0.0
    compaction_writes: float = 0.0
    requests: float = 0.0

    cached_tokens: float = 0.0
    full_tokens: float = 0.0
    total_tokens: float = 0.0

    # новые токены контекста и цена именно за них
    new_context: float = 0.0
    cold_tokens: float = 0.0
    hot_tokens: float = 0.0
    cost_per_new_million: float = 0.0

    # отдельная метрика «заполнить 1M нового контекста»
    fill_cost: float = 0.0
    fill_per_million: float = 0.0
    fill_new_context: float = 0.0
    fill_windows: int = 0
    fill_compactions: int = 0
    fill_requests: float = 0.0
    fill_total_tokens: float = 0.0
    fill_cold_tokens: float = 0.0
    fill_hot_tokens: float = 0.0

    cost_cached: float = 0.0
    cost_full: float = 0.0
    cost_output: float = 0.0
    session_cost: float = 0.0
    cost_per_million: float = 0.0
    cost_without_cache: float = 0.0

    input_price: float = 0.0
    output_price: float = 0.0
    cache_price: float = 0.0

    @property
    def has_cache(self) -> bool:
        return self.cache_price < self.input_price

    @property
    def average_context(self) -> float:
        """Средний вход одного запроса."""
        return self.total_prompt / self.requests if self.requests else 0.0


@dataclass(frozen=True)
class Window:
    """Одно окно контекста: от `start` до `end` с шагом `step`."""

    start: float
    end: float
    steps: float
    prompt: float
    growth: float
    output: float
    compaction_read: float = 0.0
    compaction_write: float = 0.0

    @property
    def cold_prompt(self) -> float:
        """Первый запрос окна: кэша на новый префикс ещё нет."""
        return self.start if self.steps > 0 else 0.0

    @property
    def hot_prompt(self) -> float:
        return max(0.0, self.prompt - self.cold_prompt)


@dataclass
class _Totals:
    cold: float
    hot: float
    cached: float
    missed: float
    full: float
    comp_read: float
    comp_write: float
    output: float
    prompt: float
    requests: float
    total_tokens: float
    cost: float
    cost_without_cache: float


def _window(
    start: float,
    end: float,
    step: float,
    output: float,
    compaction_read: float = 0.0,
    compaction_write: float = 0.0,
) -> Window:
    start = max(0.0, start)
    end = max(start, end)
    if step <= 0:
        steps = 1.0
        prompt = start
    else:
        steps = max(1.0, (end - start) / step)
        prompt = steps * start + step * steps * (steps - 1) / 2
    return Window(
        start=start,
        end=end,
        steps=steps,
        prompt=prompt,
        growth=end - start,
        output=steps * max(0.0, output),
        compaction_read=compaction_read,
        compaction_write=compaction_write,
    )


def _cycle_windows(
    context: float, kept: float, step: float, output: float, cycles: int
) -> list[Window]:
    """Полные циклы сессии: с нуля до C, затем от C0 до C."""
    windows: list[Window] = []
    for index in range(max(1, cycles)):
        start = 0.0 if index == 0 else kept
        last = index == max(1, cycles) - 1
        windows.append(
            _window(
                start,
                context,
                step,
                output,
                0.0 if last else context,
                0.0 if last else kept,
            )
        )
    return windows


def _fill_windows(
    context: float, kept: float, step: float, output: float, target: float
) -> list[Window]:
    """Окна, которые в сумме дают ровно `target` новых токенов.

    Последнее окно обрезается точно по цели, поэтому метрика не зависит от
    округления до целого числа циклов.
    """
    windows: list[Window] = []
    remaining = max(0.0, target)
    start = 0.0
    guard = 0
    while remaining > 1e-9 and guard < 100_000:
        guard += 1
        capacity = context - start
        if capacity <= 0:
            break
        take = min(remaining, capacity)
        end = start + take
        remaining -= take
        compact = remaining > 1e-9
        windows.append(
            _window(
                start,
                end,
                step,
                output,
                context if compact else 0.0,
                kept if compact else 0.0,
            )
        )
        start = kept
    return windows


def _totals(quote: ProviderQuote, windows: list[Window], scenario: Scenario) -> _Totals:
    input_price = quote.input_rub
    cache_price = (
        quote.cache_read_rub if quote.cache_read_rub is not None else input_price
    )
    # Холодный токен — это новая запись в кэш. Если отдельной цены записи нет,
    # он стоит как обычный вход.
    cold_price = (
        quote.cache_write_rub if quote.cache_write_rub is not None else input_price
    )

    forced = sum(window.cold_prompt for window in windows)
    # Компактизация читает уже существующий контекст, поэтому её чтение идёт
    # по кэш-сценарию. Холодным считается только первый запрос окна.
    comp_read = sum(window.compaction_read for window in windows)
    cold = forced
    hot = sum(window.hot_prompt for window in windows) + comp_read
    cached = hot * scenario.cache_hit
    missed = hot * (1.0 - scenario.cache_hit)
    full = cold + missed
    comp_write = sum(window.compaction_write for window in windows)
    output = sum(window.output for window in windows)
    prompt = sum(window.prompt for window in windows)
    requests = sum(window.steps for window in windows)
    billable = cold + hot
    total_tokens = billable + output + comp_write

    cost = (
        cold * cold_price
        + cached * cache_price
        + missed * input_price
        + (output + comp_write) * quote.output_rub
    ) / MILLION
    cost_without_cache = (
        billable * input_price + (output + comp_write) * quote.output_rub
    ) / MILLION
    return _Totals(
        cold=cold,
        hot=hot,
        cached=cached,
        missed=missed,
        full=full,
        comp_read=comp_read,
        comp_write=comp_write,
        output=output,
        prompt=prompt,
        requests=requests,
        total_tokens=total_tokens,
        cost=cost,
        cost_without_cache=cost_without_cache,
    )


def estimate(
    quote: ProviderQuote,
    workload: Workload,
    scenario: Scenario,
    growth: float | None = None,
) -> Estimate:
    """Стоимость описанной сессии у одного провайдера.

    `growth` — сколько новых токенов контекста добавляет один запрос
    (пользователь + ответ модели). По умолчанию равно `workload.output`, чтобы
    сохранить прежнюю модель; для статистики можно передать фактическое среднее.

    Считаются две величины:
    * обычная цена за 1M всех обработанных токенов;
    * цена заполнения 1M новых токенов контекста при лимите `context`.
    """
    result = Estimate(scenario=scenario, provider=quote.provider, workload=workload)

    input_price = quote.input_rub
    output_price = quote.output_rub
    cache_price = quote.cache_read_rub if quote.cache_read_rub is not None else input_price

    result.input_price = input_price
    result.output_price = output_price
    result.cache_price = cache_price

    context = float(workload.context)
    kept = workload.kept
    step = float(growth if growth is not None else workload.output)
    output = float(workload.output)

    windows = _cycle_windows(context, kept, step, output, workload.cycles)
    steady = _window(kept, context, step, output)
    result.steps = steady.steps
    result.cycle_prompt = steady.prompt
    result.cycle_output = steady.growth
    totals = _totals(quote, windows, scenario)

    result.total_prompt = totals.prompt
    result.total_output = totals.output
    result.compaction_reads = totals.comp_read
    result.compaction_writes = totals.comp_write
    result.requests = totals.requests
    result.cached_tokens = totals.cached
    result.full_tokens = totals.full
    result.cold_tokens = totals.cold
    result.hot_tokens = totals.hot
    result.total_tokens = totals.total_tokens
    result.new_context = sum(window.growth for window in windows)

    result.cost_cached = totals.cached * cache_price / MILLION
    result.cost_full = (
        totals.cold * (quote.cache_write_rub if quote.cache_write_rub is not None else input_price)
        + totals.missed * input_price
    ) / MILLION
    result.cost_output = (totals.output + totals.comp_write) * output_price / MILLION
    result.session_cost = totals.cost
    if result.total_tokens > 0:
        result.cost_per_million = result.session_cost / result.total_tokens * MILLION
        result.cost_without_cache = totals.cost_without_cache / totals.total_tokens * MILLION
    if result.new_context > 0:
        result.cost_per_new_million = result.session_cost / result.new_context * MILLION

    fill = _fill_windows(context, kept, step, output, FILL_TARGET)
    fill_totals = _totals(quote, fill, scenario)
    result.fill_cost = fill_totals.cost
    result.fill_new_context = sum(window.growth for window in fill)
    result.fill_windows = len(fill)
    result.fill_compactions = sum(1 for window in fill if window.compaction_read > 0)
    result.fill_requests = fill_totals.requests
    result.fill_total_tokens = fill_totals.total_tokens
    result.fill_cold_tokens = fill_totals.cold
    result.fill_hot_tokens = fill_totals.hot
    if result.fill_new_context > 0:
        result.fill_per_million = result.fill_cost / result.fill_new_context * MILLION
    return result


def rank(
    quotes: list[ProviderQuote],
    workload: Workload,
    scenario: Scenario,
) -> list[Estimate]:
    """Все провайдеры по возрастанию цены за 1M токенов."""
    estimates = [
        estimate(quote, workload, scenario)
        for quote in quotes
        if quote.input_rub > 0 and quote.output_rub > 0
    ]
    estimates.sort(key=lambda item: (item.cost_per_million, item.provider))
    return estimates


def best(
    quotes: list[ProviderQuote],
    workload: Workload,
    scenario: Scenario,
    allowed: set[str] | None = None,
) -> Estimate | None:
    pool = quotes if allowed is None else [q for q in quotes if q.provider in allowed]
    estimates = rank(pool, workload, scenario)
    return estimates[0] if estimates else None


def formula_lines(item: Estimate, quote: ProviderQuote) -> list[str]:
    """Человекочитаемый вывод формулы с подставленными числами."""
    workload = item.workload
    hit_percent = round(item.scenario.cache_hit * 100)
    input_effective = effective_input_price(quote, item.scenario.cache_hit)
    actual_effective = (
        (item.cost_cached + item.cost_full)
        / (item.cached_tokens + item.full_tokens)
        * MILLION
        if (item.cached_tokens + item.full_tokens) > 0
        else input_effective
    )
    lines = [
        "Итог",
        f"  {quote.provider}: {fmt_money(item.cost_per_million)} за 1M токенов "
        f"(сценарий «{item.scenario.title}»)",
        f"  заполнить 1M нового контекста: {fmt_money(item.fill_cost)} "
        f"({item.fill_windows} "
        f"{plural_ru(item.fill_windows, 'окно', 'окна', 'окон')}, "
        f"{item.fill_compactions} "
        f"{plural_ru(item.fill_compactions, 'компактизация', 'компактизации', 'компактизаций')})",
        f"  это {fmt_money(item.fill_per_million)} за 1M новых токенов",
        f"  сессия ≈ {fmt_money(item.session_cost)} · {fmt_int(item.total_tokens)} токенов",
        f"  прогрев кэша: {fmt_int(workload.context)} × "
        f"{fmt_num(quote.cache_write_rub if quote.cache_write_rub is not None else quote.input_rub)} = "
        f"{fmt_money(warmup_cost(quote, workload.context))} (разово, по цене записи)",
        f"  средняя цена входа с учётом кэша: {fmt_num(actual_effective)} ₽ за 1M",
        f"  без кэша было бы: {fmt_money(item.cost_without_cache)} за 1M "
        f"(экономия {fmt_money(item.cost_without_cache - item.cost_per_million)})",
        "",
        f"Цена {quote.provider} (вход {fmt_num(item.input_price)} · "
        f"выход {fmt_num(item.output_price)} · кэш {fmt_num(item.cache_price)} ₽ за 1M)",
        f"  вход без кэша  {fmt_int(item.full_tokens)} токенов = "
        f"{fmt_money(item.cost_full)}",
        f"  вход из кэша   {fmt_int(item.cached_tokens)} × {fmt_num(item.cache_price)} = "
        f"{fmt_money(item.cost_cached)}",
        f"  выход          {fmt_int(item.total_output + item.compaction_writes)} × "
        f"{fmt_num(item.output_price)} = {fmt_money(item.cost_output)}",
        f"  ₽ за 1M = {fmt_money(item.session_cost)} / {fmt_int(item.total_tokens)} × 1M = "
        f"{fmt_money(item.cost_per_million)}",
        "",
        "Заполнить 1M нового контекста",
        f"  окон: {item.fill_windows} · компактизаций: {item.fill_compactions} · "
        f"запросов ≈ {fmt_int(item.fill_requests)}",
        f"  новых токенов: {fmt_int(item.fill_new_context)} · "
        f"всего токенов: {fmt_int(item.fill_total_tokens)}",
        f"  холодный вход: {fmt_int(item.fill_cold_tokens)} · "
        f"горячий вход: {fmt_int(item.fill_hot_tokens)}",
        f"  стоимость: {fmt_money(item.fill_cost)} = "
        f"{fmt_money(item.fill_per_million)} за 1M новых",
        "",
        "Условия",
        f"  C = {fmt_int(workload.context)} токенов контекста, "
        f"O = {fmt_int(workload.output)} токенов на ответ",
        f"  C₀ = {fmt_num(workload.keep * 100, 0)} % от C = {fmt_int(workload.kept)} — "
        "остаётся после компактизации",
        f"  K = {workload.cycles} цикла; кэш-хит сценария «{item.scenario.title}» = "
        f"{hit_percent} % ({item.scenario.note})",
        "  первый запрос каждого окна — холодный (0 % кэша), "
        "остальной вход — по сценарию",
        "",
        "Один полный цикл (со второго)",
        f"  S = (C − C₀) / O = ({fmt_int(workload.context)} − {fmt_int(workload.kept)}) / "
        f"{fmt_int(workload.output)} = {fmt_num(item.steps, 1)} шага",
        f"  вход  ≈ S·C₀ + O·S·(S−1)/2 = {fmt_int(item.cycle_prompt)} токенов",
        f"  выход = C − C₀ = {fmt_int(item.cycle_output)} токенов",
        f"  компактизация: читаем C = {fmt_int(workload.context)}, "
        f"пишем C₀ = {fmt_int(workload.kept)}",
        "",
        "Сессия целиком",
        f"  запросов ≈ {fmt_int(item.requests)} "
        f"({fmt_num(item.steps, 0)} на цикл), средний вход ≈ {fmt_int(item.average_context)}",
        f"  вход (все циклы + компактизации) = {fmt_int(item.total_prompt + item.compaction_reads)}",
        f"  выход (ответы + сводки) = {fmt_int(item.total_output + item.compaction_writes)}",
        f"  всего токенов = {fmt_int(item.total_tokens)}",
    ]
    return lines
