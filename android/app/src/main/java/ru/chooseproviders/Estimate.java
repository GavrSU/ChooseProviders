package ru.chooseproviders;

import java.util.ArrayList;
import java.util.List;

/**
 * Нормальная цена за 1M токенов и цена заполнения 1M нового контекста.
 *
 * Сессия: контекст растёт до C, затем сжимается до keep·C, и так cycles раз.
 * Каждый запрос отправляет весь накопленный контекст, поэтому вход растёт
 * квадратично. Первый запрос каждого окна считается холодным: кэша на новый
 * префикс ещё нет, остальной вход идёт по сценарию (70/97/99 %).
 */
public final class Estimate {
    public static final double MILLION = 1_000_000.0;
    public static final double FILL_TARGET = 1_000_000.0;

    public static final class Params {
        public final int context;
        public final int output;
        public final int cycles;
        public final double keep;
        public final String scenario;

        public Params(int context, int output, int cycles, double keep, String scenario) {
            this.context = context;
            this.output = output;
            this.cycles = cycles;
            this.keep = keep;
            this.scenario = scenario;
        }

        public double cacheHit() {
            if ("bad".equals(scenario)) {
                return 0.70;
            }
            if ("good".equals(scenario)) {
                return 0.99;
            }
            return 0.97;
        }

        public String scenarioTitle() {
            if ("bad".equals(scenario)) {
                return "Плохой";
            }
            if ("good".equals(scenario)) {
                return "Хороший";
            }
            return "Нормальный";
        }

        public double kept() {
            return context * keep;
        }

        public boolean valid() {
            return context > 0 && output > 0 && cycles >= 1 && keep >= 0 && keep < 0.9;
        }

        public Params withContext(int value) {
            return new Params(value, output, cycles, keep, scenario);
        }
    }

    public static final class Result {
        public double perMillion;
        public double sessionCost;
        public double totalTokens;
        public double averageInput;
        public double inputPrice;
        public double outputPrice;
        public double cachePrice;

        public double newContext;
        public double costPerNewMillion;
        public double coldTokens;
        public double cachedTokens;
        public double fullTokens;

        public double fillCost;
        public double fillPerMillion;
        public double fillNewContext;
        public double fillTotalTokens;
        public double fillRequests;
        public int fillWindows;
        public int fillCompactions;
    }

    public static final class TargetPoint {
        public double target;
        public double newContext;
        public double cost;
        public double totalTokens;
        public double perMillion;
        public double fillPerMillion;
        public int windows;
        public int compactions;
    }

    private static final class Window {
        final double start;
        final double end;
        final double steps;
        final double prompt;
        final double output;
        final double compactionRead;
        final double compactionWrite;

        Window(double start, double end, double steps, double prompt, double output,
               double compactionRead, double compactionWrite) {
            this.start = start;
            this.end = end;
            this.steps = steps;
            this.prompt = prompt;
            this.output = output;
            this.compactionRead = compactionRead;
            this.compactionWrite = compactionWrite;
        }

        double coldPrompt() {
            return steps > 0 ? start : 0;
        }

        double hotPrompt() {
            return Math.max(0, prompt - coldPrompt());
        }
    }

    private static final class Totals {
        double cold;
        double hot;
        double cached;
        double missed;
        double full;
        double compRead;
        double compWrite;
        double output;
        double prompt;
        double requests;
        double totalTokens;
        double cost;
        double costWithoutCache;
    }

    private Estimate() {
    }

    private static Window window(double start, double end, double step,
                                 double compactionRead, double compactionWrite) {
        start = Math.max(0, start);
        end = Math.max(start, end);
        double steps;
        double prompt;
        if (step <= 0) {
            steps = 1;
            prompt = start;
        } else {
            steps = Math.max(1.0, (end - start) / step);
            prompt = steps * start + step * steps * (steps - 1) / 2;
        }
        return new Window(start, end, steps, prompt, end - start,
                compactionRead, compactionWrite);
    }

    private static List<Window> cycleWindows(double context, double kept,
                                             double step, int cycles) {
        List<Window> windows = new ArrayList<>();
        int count = Math.max(1, cycles);
        for (int index = 0; index < count; index++) {
            double start = index == 0 ? 0 : kept;
            boolean last = index == count - 1;
            windows.add(window(start, context, step,
                    last ? 0 : context, last ? 0 : kept));
        }
        return windows;
    }

    private static List<Window> fillWindows(double context, double kept,
                                            double step, double target) {
        List<Window> windows = new ArrayList<>();
        double remaining = Math.max(0, target);
        double start = 0;
        int guard = 0;
        while (remaining > 1e-9 && guard < 100_000) {
            guard++;
            double capacity = context - start;
            if (capacity <= 0) {
                break;
            }
            double take = Math.min(remaining, capacity);
            double end = start + take;
            remaining -= take;
            boolean compact = remaining > 1e-9;
            windows.add(window(start, end, step,
                    compact ? context : 0, compact ? kept : 0));
            start = kept;
        }
        return windows;
    }

    private static Totals totals(Quote quote, List<Window> windows, Params params) {
        double inputPrice = quote.input;
        double cachePrice = quote.cache != null ? quote.cache : inputPrice;
        double coldPrice = quote.cacheWrite != null ? quote.cacheWrite : inputPrice;

        double forced = 0;
        double compRead = 0;
        double hot = 0;
        double compWrite = 0;
        double output = 0;
        double prompt = 0;
        double requests = 0;
        int compactions = 0;
        for (Window window : windows) {
            forced += window.coldPrompt();
            compRead += window.compactionRead;
            hot += window.hotPrompt();
            compWrite += window.compactionWrite;
            output += window.output;
            prompt += window.prompt;
            requests += window.steps;
            if (window.compactionRead > 0) {
                compactions++;
            }
        }
        double cold = forced + compRead;
        double cached = hot * params.cacheHit();
        double missed = hot * (1 - params.cacheHit());
        double full = cold + missed;
        double billable = cold + hot;

        Totals totals = new Totals();
        totals.cold = cold;
        totals.hot = hot;
        totals.cached = cached;
        totals.missed = missed;
        totals.full = full;
        totals.compRead = compRead;
        totals.compWrite = compWrite;
        totals.output = output;
        totals.prompt = prompt;
        totals.requests = requests;
        totals.totalTokens = billable + output + compWrite;
        totals.cost = (cold * coldPrice
                + cached * cachePrice
                + missed * inputPrice
                + (output + compWrite) * quote.output) / MILLION;
        totals.costWithoutCache = (billable * inputPrice
                + (output + compWrite) * quote.output) / MILLION;
        return totals;
    }

    public static Result of(Quote quote, Params params) {
        Result result = new Result();
        result.inputPrice = quote.input;
        result.outputPrice = quote.output;
        result.cachePrice = quote.cache != null ? quote.cache : quote.input;
        if (params == null || !params.valid() || quote.input <= 0 || quote.output <= 0) {
            return result;
        }

        double context = params.context;
        double kept = params.kept();
        double step = params.output;

        List<Window> windows = cycleWindows(context, kept, step, params.cycles);
        Totals totals = totals(quote, windows, params);
        result.sessionCost = totals.cost;
        result.totalTokens = totals.totalTokens;
        result.averageInput = totals.requests > 0 ? totals.prompt / totals.requests : 0;
        result.perMillion = totals.totalTokens > 0
                ? totals.cost / totals.totalTokens * MILLION : 0;
        result.newContext = sumOutput(windows);
        result.costPerNewMillion = result.newContext > 0
                ? totals.cost / result.newContext * MILLION : 0;
        result.coldTokens = totals.cold;
        result.cachedTokens = totals.cached;
        result.fullTokens = totals.full;

        List<Window> fill = fillWindows(context, kept, step, FILL_TARGET);
        Totals fillTotals = totals(quote, fill, params);
        result.fillCost = fillTotals.cost;
        result.fillNewContext = sumOutput(fill);
        result.fillPerMillion = result.fillNewContext > 0
                ? result.fillCost / result.fillNewContext * MILLION : 0;
        result.fillTotalTokens = fillTotals.totalTokens;
        result.fillRequests = fillTotals.requests;
        result.fillWindows = fill.size();
        result.fillCompactions = 0;
        for (Window window : fill) {
            if (window.compactionRead > 0) {
                result.fillCompactions++;
            }
        }
        return result;
    }

    public static TargetPoint target(Quote quote, Params params, double target) {
        TargetPoint point = new TargetPoint();
        point.target = target;
        if (params == null || !params.valid() || quote.input <= 0 || quote.output <= 0) {
            return point;
        }
        List<Window> windows = fillWindows(params.context, params.kept(), params.output, target);
        Totals totals = totals(quote, windows, params);
        double newContext = sumOutput(windows);
        point.newContext = newContext;
        point.cost = totals.cost;
        point.totalTokens = totals.totalTokens;
        point.perMillion = totals.totalTokens > 0
                ? totals.cost / totals.totalTokens * MILLION : 0;
        point.fillPerMillion = newContext > 0
                ? totals.cost / newContext * MILLION : 0;
        point.windows = windows.size();
        point.compactions = 0;
        for (Window window : windows) {
            if (window.compactionRead > 0) {
                point.compactions++;
            }
        }
        return point;
    }

    private static double sumOutput(List<Window> windows) {
        double total = 0;
        for (Window window : windows) {
            total += window.output;
        }
        return total;
    }
}
