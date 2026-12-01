from __future__ import annotations

from dataclasses import replace

import pytest

from chooseproviders.estimate import (
    FILL_TARGET,
    SCENARIO_BY_KEY,
    SCENARIOS,
    Workload,
    best,
    effective_input_price,
    estimate,
    fmt_int,
    fmt_money,
    formula_lines,
    parse_size,
    rank,
    simulation,
    target_estimate,
    warmup_cost,
    workload_from_limits,
)
from chooseproviders.models import ProviderQuote


def quote(provider="A", input_rub=10.0, output_rub=20.0, cache_rub=1.0) -> ProviderQuote:
    return ProviderQuote(
        provider=provider, input_rub=input_rub, output_rub=output_rub, cache_read_rub=cache_rub
    )


def test_single_cycle_without_cache():
    # C=1000, O=100: первый цикл с нуля — вход 0+100+...+900 = 4500, выход 1000
    workload = Workload(context=1000, output=100, cycles=1, keep=0.1)
    no_cache = replace(SCENARIO_BY_KEY["bad"], cache_hit=0.0)
    result = estimate(quote(), workload, no_cache)
    # «полный» цикл (со второго) начинается с C0=100: 9 шагов
    assert result.steps == 9
    assert result.cycle_prompt == 4500
    assert result.total_prompt == 4500
    assert result.total_output == 1000
    assert result.total_tokens == 5500
    # (4500*10 + 1000*20) / 5500 = 11.818...
    assert round(result.cost_per_million, 2) == 11.82
    assert round(result.session_cost, 4) == 0.065


def test_single_cycle_full_cache():
    workload = Workload(context=1000, output=100, cycles=1, keep=0.1)
    result = estimate(quote(), workload, SCENARIO_BY_KEY["good"])
    # 99 % входа по 1 ₽, 1 % по 10 ₽: (4455*1 + 45*10 + 1000*20) / 5500
    assert round(result.cost_per_million, 2) == 4.53
    assert result.cached_tokens == 4500 * 0.99
    assert result.full_tokens == pytest.approx(4500 * 0.01)


def test_workload_from_limits_reserves_output_from_page():
    workload, source = workload_from_limits(None, None, 1_000_000, 393_000)
    assert workload.context == 607_000
    assert workload.output == 1_024
    assert "резерв" in source


def test_workload_from_limits_prefers_config_and_small_output():
    workload, source = workload_from_limits(380_000, 64_000, 1_000_000, 393_000)
    assert workload.context == 316_000
    assert workload.output == 1_024
    assert "конфиг" in source

    workload, _ = workload_from_limits(200_000, 512, None, None)
    assert workload.context == 199_488
    assert workload.output == 512


def test_cache_savings_are_positive_with_cheap_cache():
    workload = Workload(context=1000, output=100, cycles=1, keep=0.1)
    result = estimate(quote(), workload, SCENARIO_BY_KEY["good"])
    assert result.cost_without_cache > result.cost_per_million
    assert round(result.cost_without_cache, 2) == 11.82


def test_scenarios_are_calibrated_by_real_data():
    hits = {scenario.key: scenario.cache_hit for scenario in SCENARIOS}
    assert hits == {"bad": 0.70, "normal": 0.97, "good": 0.99}


def test_effective_input_price():
    # 95 % входа из кэша по 1 ₽, остальное по 10 ₽
    assert round(effective_input_price(quote(), 0.95), 3) == 1.45
    # кэш не указан — цена входа не меняется
    assert effective_input_price(quote(cache_rub=None), 0.95) == 10.0
    assert effective_input_price(quote(), 0.0) == 10.0


def test_warmup_cost_is_absolute_not_per_million():
    assert round(warmup_cost(quote(input_rub=4.24), 316_000), 2) == 1.34
    # 1M токенов по 4,24 ₽ — ровно цена входа за 1M
    assert warmup_cost(quote(input_rub=4.24), 1_000_000) == 4.24
    assert warmup_cost(quote(input_rub=4.24), 0) == 0.0


def test_cache_missing_equals_no_cache():
    workload = Workload(context=1000, output=100, cycles=1, keep=0.1)
    no_cache_provider = quote(cache_rub=None)
    bad = estimate(no_cache_provider, workload, SCENARIO_BY_KEY["bad"])
    good = estimate(no_cache_provider, workload, SCENARIO_BY_KEY["good"])
    assert bad.cost_per_million == good.cost_per_million
    assert not good.has_cache


def test_free_cache_stays_free():
    workload = Workload(context=1000, output=100, cycles=1, keep=0.1)
    result = estimate(quote(cache_rub=0.0), workload, SCENARIO_BY_KEY["good"])
    assert result.cache_price == 0.0
    assert result.cost_cached == 0.0
    assert result.has_cache


def test_compaction_adds_reads_and_writes():
    workload = Workload(context=1000, output=100, cycles=3, keep=0.1)
    result = estimate(quote(), workload, SCENARIO_BY_KEY["normal"])
    # две компактизации по C вход / C0 выход
    assert result.compaction_reads == 2000
    assert result.compaction_writes == 200
    # первый цикл с нуля + два полных цикла с C0=100 (по 9 шагов)
    assert result.total_prompt == 4500 + 2 * 4500
    assert result.total_output == 1000 + 2 * 900


def test_more_cycles_converge():
    workload_one = Workload(context=1000, output=100, cycles=1, keep=0.1)
    workload_five = Workload(context=1000, output=100, cycles=5, keep=0.1)
    workload_ten = Workload(context=1000, output=100, cycles=10, keep=0.1)
    workload_twenty = Workload(context=1000, output=100, cycles=20, keep=0.1)
    one = estimate(quote(), workload_one, SCENARIO_BY_KEY["normal"])
    five = estimate(quote(), workload_five, SCENARIO_BY_KEY["normal"])
    ten = estimate(quote(), workload_ten, SCENARIO_BY_KEY["normal"])
    twenty = estimate(quote(), workload_twenty, SCENARIO_BY_KEY["normal"])
    # первый цикл дороже на токен, затем цена стабилизируется
    assert five.cost_per_million < one.cost_per_million
    assert twenty.cost_per_million <= ten.cost_per_million
    assert abs(twenty.cost_per_million - ten.cost_per_million) < 0.1


def test_first_request_of_each_cycle_is_cold():
    workload = Workload(context=1000, output=100, cycles=3, keep=0.1)
    result = estimate(quote(), workload, SCENARIO_BY_KEY["normal"])
    # первый цикл стартует с нуля, два следующих — с C0=100
    assert result.cold_tokens == pytest.approx(200)
    assert result.hot_tokens == pytest.approx(result.total_prompt - 200 + 2000)


def test_growth_can_differ_from_output():
    workload = Workload(context=100_000, output=1_000, cycles=1, keep=0.15)
    result = estimate(quote(), workload, SCENARIO_BY_KEY["normal"], growth=2_000)
    # контекст растёт по 2000, но ответов всё равно по 1000
    assert result.requests == pytest.approx(50)
    assert result.new_context == pytest.approx(100_000)
    assert result.total_output == pytest.approx(50_000)


def test_target_estimate_matches_main_fill_metric():
    workload = Workload(context=100_000, output=1_000, cycles=3, keep=0.15)
    result = estimate(quote(), workload, SCENARIO_BY_KEY["normal"])
    point = target_estimate(
        quote(), workload, SCENARIO_BY_KEY["normal"], FILL_TARGET
    )
    assert point.new_context == FILL_TARGET
    assert point.fill_per_million == pytest.approx(result.fill_per_million)
    assert point.cost == pytest.approx(result.fill_cost)


def test_simulation_accumulates_cost_and_context():
    workload = Workload(context=100_000, output=1_000, cycles=3, keep=0.15)
    events = simulation(quote(), workload, SCENARIO_BY_KEY["normal"])
    assert events[0].new_context == 0
    assert events[0].cumulative_cost == 0
    assert events[-1].new_context == pytest.approx(FILL_TARGET)
    assert events[-1].cumulative_cost > 0
    costs = [event.cumulative_cost for event in events]
    assert costs == sorted(costs)
    contexts = [event.context for event in events]
    assert max(contexts) <= workload.context + 1
    # после компактизации контекст падает
    assert any(contexts[i] < contexts[i - 1] for i in range(1, len(contexts)))


def test_fill_metric_exact_target_and_compactions():
    workload = Workload(context=1000, output=100, cycles=1, keep=0.1)
    result = estimate(quote(), workload, SCENARIO_BY_KEY["normal"])
    assert result.fill_new_context == FILL_TARGET
    assert result.fill_cost > 0
    assert result.fill_per_million == pytest.approx(
        result.fill_cost / FILL_TARGET * 1_000_000
    )
    # 1M при окне 1000 и C0=100: первое окно 1000, далее по 900
    assert result.fill_windows == 1 + (FILL_TARGET - 1000 + 899) // 900
    assert result.fill_compactions == result.fill_windows - 1


def test_fill_metric_includes_cache_write():
    cheap_write = ProviderQuote(
        provider="W",
        input_rub=10.0,
        output_rub=20.0,
        cache_read_rub=1.0,
        cache_write_rub=2.0,
    )
    no_write = ProviderQuote(
        provider="N", input_rub=10.0, output_rub=20.0, cache_read_rub=1.0
    )
    workload = Workload(context=1000, output=100, cycles=1, keep=0.1)
    with_write = estimate(cheap_write, workload, SCENARIO_BY_KEY["normal"])
    without = estimate(no_write, workload, SCENARIO_BY_KEY["normal"])
    assert with_write.fill_cost < without.fill_cost
    assert with_write.fill_cold_tokens == pytest.approx(without.fill_cold_tokens)


def test_output_bigger_than_context_is_one_step():
    workload = Workload(context=1000, output=5000, cycles=1, keep=0.1)
    result = estimate(quote(), workload, SCENARIO_BY_KEY["bad"])
    assert result.steps == 1
    assert result.total_prompt == 0
    # один запрос с ответом 5000 токенов, даже если контекст всего 1000
    assert result.total_output == 5000


def test_cheap_output_wins_rank():
    quotes = [
        quote("CheapIn", input_rub=1.0, output_rub=100.0, cache_rub=0.1),
        quote("CheapOut", input_rub=20.0, output_rub=2.0, cache_rub=20.0),
    ]
    workload = Workload(context=100_000, output=20_000, cycles=3, keep=0.1)
    order = [item.provider for item in rank(quotes, workload, SCENARIO_BY_KEY["bad"])]
    # при больших ответах выигрывает дешёвый выход, хотя вход в 20 раз дороже
    assert order[0] == "CheapOut"


def test_cheap_cache_wins_with_long_context():
    quotes = [
        quote("CheapIn", input_rub=1.0, output_rub=10.0, cache_rub=1.0),
        quote("CheapCache", input_rub=5.0, output_rub=10.0, cache_rub=0.05),
    ]
    workload = Workload(context=200_000, output=1_000, cycles=3, keep=0.1)
    order = [item.provider for item in rank(quotes, workload, SCENARIO_BY_KEY["good"])]
    # длинный контекст + много шагов: кэш важнее цены входа
    assert order[0] == "CheapCache"


def test_rank_is_sorted():
    quotes = [quote("B", 5, 5, 5), quote("A", 1, 1, 1), quote("C", 3, 3, 3)]
    workload = Workload()
    items = rank(quotes, workload, SCENARIO_BY_KEY["normal"])
    prices = [item.cost_per_million for item in items]
    assert prices == sorted(prices)
    assert items[0].provider == "A"


def test_invalid_quotes_are_skipped():
    quotes = [quote("Zero", 0, 0, 0), quote("Ok", 1, 1, 1)]
    assert [item.provider for item in rank(quotes, Workload(), SCENARIOS[0])] == ["Ok"]


def test_formula_has_numbers():
    workload = Workload(context=380_000, output=64_000, cycles=3, keep=0.1)
    item = estimate(quote("Sail"), workload, SCENARIO_BY_KEY["normal"])
    text = "\n".join(formula_lines(item, quote("Sail")))
    # итог идёт первым, чтобы его было видно без прокрутки
    assert text.startswith("Итог\n  Sail: ")
    assert "₽ за 1M токенов (сценарий «Нормальный»)" in text.splitlines()[1]
    assert "C = 380 000" in text
    assert "кэш-хит сценария «Нормальный» = 97 %" in text
    assert "запросов ≈" in text
    assert "₽ за 1M" in text
    assert "вход из кэша" in text
    assert "прогрев кэша: 380 000" in text


def test_requests_and_average_context():
    workload = Workload(context=1000, output=100, cycles=3, keep=0.1)
    result = estimate(quote(), workload, SCENARIO_BY_KEY["normal"])
    # первый цикл — 10 шагов с нуля, два следующих — по 9
    assert result.requests == 28
    assert round(result.average_context) == round(13500 / 28)


def test_best_respects_allowed():
    quotes = [quote("A", 1, 1, 1), quote("B", 2, 2, 2)]
    workload = Workload()
    assert best(quotes, workload, SCENARIO_BY_KEY["normal"]).provider == "A"
    assert best(quotes, workload, SCENARIO_BY_KEY["normal"], allowed={"B"}).provider == "B"
    assert best(quotes, workload, SCENARIO_BY_KEY["normal"], allowed=set()) is None


def test_formatting():
    assert fmt_int(1234567) == "1 234 567"
    assert fmt_money(12.345) == "12,35 ₽"


def test_parse_size():
    assert parse_size("1M") == 1_000_000
    assert parse_size("393K") == 393_000
    assert parse_size("380 000") == 380_000
    assert parse_size("1,5M") == 1_500_000
    assert parse_size(" 128k токенов") == 128_000
    assert parse_size(None) is None
    assert parse_size("") is None
    assert parse_size("много") is None
