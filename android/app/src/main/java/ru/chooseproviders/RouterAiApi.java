package ru.chooseproviders;

import org.json.JSONArray;
import org.json.JSONObject;

import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/**
 * Цены и провайдеры из открытого API RouterAI.
 *
 * HTML-страница остаётся нужна только для скорости: её в API нет. Снимок и
 * canonical-id совпадают с десктопом, поэтому телефон и компьютер схлопывают
 * одинаковые цены в один снимок.
 */
public final class RouterAiApi {
    public static final String PARSER_VERSION = "android-2-api";
    private static final double MILLION = 1_000_000.0;

    public static final class NotChatException extends Exception {
        public NotChatException(String message) {
            super(message);
        }
    }

    private static final class ApiQuote {
        String provider = "?";
        String tag;
        String endpointId;
        Double input;
        Double output;
        Double cacheRead;
        Double cacheWrite;
        Double cacheWrite1h;
        String context;
        Integer contextLength;
        String quant;
        int status;
        boolean preferred;
        Integer maxCompletion;
        Integer maxPrompt;
        List<String> supported = new ArrayList<>();
    }

    private RouterAiApi() {
    }

    /** author/model из URL страницы. */
    public static String modelId(String url) {
        try {
            String path = URI.create(url).getPath();
            String[] parts = path.split("/");
            List<String> clean = new ArrayList<>();
            for (String part : parts) {
                if (!part.isEmpty()) {
                    clean.add(part);
                }
            }
            if (clean.size() >= 3 && "models".equals(clean.get(0))) {
                return clean.get(1) + "/" + clean.get(2);
            }
        } catch (Exception ignored) {
            // ниже вернём пустую строку
        }
        return "";
    }

    public static JSONObject parse(String url, String html, String author) throws Exception {
        String modelId = modelId(url);
        if (modelId.isEmpty()) {
            throw new IllegalArgumentException("Не удалось определить ID модели из URL");
        }
        String base = "https://routerai.ru/api/v1";
        JSONObject payload = Net.getJson(
                base + "/models/" + modelId + "/endpoints",
                "", "", "", 25_000);
        JSONObject data = payload.optJSONObject("data");
        if (data == null) {
            throw new IllegalArgumentException("API вернул ответ без data");
        }

        JSONObject architecture = data.optJSONObject("architecture");
        JSONArray outputs = architecture == null
                ? null : architecture.optJSONArray("output_modalities");
        if (outputs != null && outputs.length() > 0
                && !(outputs.length() == 1 && "text".equals(outputs.optString(0)))) {
            throw new NotChatException(
                    "Модель не является текстовой чат-моделью (выход: "
                            + join(outputs) + ").");
        }

        // HTML нужен только для скорости и endpoint_id. Ошибки здесь не критичны.
        JSONObject htmlSnapshot = null;
        if (html != null && !html.isEmpty()) {
            try {
                htmlSnapshot = PriceParser.parse(html, url, author);
            } catch (Exception ignored) {
                htmlSnapshot = null;
            }
        }
        JSONObject htmlMeta = htmlSnapshot == null
                ? null : htmlSnapshot.optJSONObject("meta");
        JSONArray htmlQuotes = htmlSnapshot == null
                ? null : htmlSnapshot.optJSONArray("quotes");

        JSONArray endpoints = data.optJSONArray("endpoints");
        List<ApiQuote> quotes = new ArrayList<>();
        if (endpoints != null) {
            for (int index = 0; index < endpoints.length(); index++) {
                JSONObject endpoint = endpoints.optJSONObject(index);
                if (endpoint == null) {
                    continue;
                }
                int status = endpoint.optInt("status", 0);
                if (status < 0) {
                    // API помечает endpoint как временно деприоритизированный.
                    continue;
                }
                JSONObject pricing = endpoint.optJSONObject("pricing");
                JSONObject units = endpoint.optJSONObject("pricing_units");
                if (pricing == null || units == null) {
                    continue;
                }
                Double input = perMillion(pricing, units, "prompt");
                Double output = perMillion(pricing, units, "completion");
                if (input == null || output == null) {
                    continue;
                }
                ApiQuote quote = new ApiQuote();
                quote.provider = endpoint.optString("provider_name",
                        endpoint.optString("tag", "?"));
                quote.tag = emptyToNull(endpoint.optString("tag", ""));
                quote.input = input;
                quote.output = output;
                quote.cacheRead = perMillion(pricing, units, "input_cache_read");
                quote.cacheWrite = perMillion(pricing, units, "input_cache_write");
                quote.cacheWrite1h = perMillion(pricing, units, "input_cache_write_1h");
                quote.contextLength = nullableInt(endpoint, "context_length");
                quote.context = formatSize(quote.contextLength);
                quote.maxCompletion = nullableInt(endpoint, "max_completion_tokens");
                quote.maxPrompt = nullableInt(endpoint, "max_prompt_tokens");
                quote.quant = emptyToNull(endpoint.optString("quantization", ""));
                if ("unknown".equalsIgnoreCase(quote.quant)) {
                    quote.quant = null;
                }
                quote.status = status;
                quote.preferred = endpoint.optBoolean("preferred", false);
                quote.supported = strings(endpoint.optJSONArray("supported_parameters"));
                quotes.add(quote);
            }
        }
        if (quotes.isEmpty()) {
            throw new IllegalArgumentException("API не дал ни одной цены за токены");
        }

        matchEndpointIds(quotes, htmlQuotes);
        dedupeProviderNames(quotes);

        ApiQuote preferred = quotes.get(0);
        for (ApiQuote quote : quotes) {
            if (quote.preferred) {
                preferred = quote;
                break;
            }
        }

        String apiName = data.optString("name", modelId);
        String developer = null;
        String title = apiName;
        int split = apiName.indexOf(": ");
        if (split > 0) {
            developer = apiName.substring(0, split);
            title = apiName.substring(split + 2);
        }

        String released = null;
        long created = data.optLong("created", 0);
        if (created > 0) {
            released = Instant.ofEpochSecond(created).atZone(ZoneOffset.UTC)
                    .toLocalDate().toString();
        }

        List<String> features = new ArrayList<>();
        if (preferred.supported.contains("reasoning")
                || preferred.supported.contains("include_reasoning")) {
            features.add("Режим рассуждений");
        }
        if (preferred.supported.contains("tools")) {
            features.add("Вызов инструментов");
        }
        if (preferred.supported.contains("structured_outputs")
                || preferred.supported.contains("response_format")) {
            features.add("Структурированный вывод");
        }
        JSONObject firstEndpoint = endpoints == null || endpoints.length() == 0
                ? null : endpoints.optJSONObject(0);
        JSONObject firstPricing = firstEndpoint == null
                ? null : firstEndpoint.optJSONObject("pricing");
        if (firstPricing != null && firstPricing.has("input_cache_read")) {
            features.add("Кэш промпта");
        }
        if (firstPricing != null && firstPricing.has("web_search")) {
            features.add("Веб-поиск");
        }

        JSONObject meta = new JSONObject();
        meta.put("key", "routerai:" + modelId);
        meta.put("title", title.isEmpty() ? modelId : title);
        putNullable(meta, "developer", developer);
        meta.put("url", url);
        putNullable(meta, "model_id", modelId);
        putNullable(meta, "released", released);
        putNullable(meta, "context_window", preferred.context);
        putNullable(meta, "output_limit", formatSize(preferred.maxCompletion));
        putNullable(meta, "speed_tps", doubleOrNull(htmlMeta, "speed_tps"));
        putNullable(meta, "ttft_s", doubleOrNull(htmlMeta, "ttft_s"));
        meta.put("features", new JSONArray(unique(features)));
        meta.put("modalities_in", architecture == null
                ? new JSONArray()
                : copyArray(architecture.optJSONArray("input_modalities")));
        meta.put("modalities_out", copyArray(outputs));

        JSONObject snapshot = new JSONObject();
        snapshot.put("id", canonicalId("routerai:" + modelId, quotes));
        snapshot.put("model_key", "routerai:" + modelId);
        snapshot.put("source", "routerai");
        snapshot.put("url", url);
        snapshot.put("fetched_at", SnapshotCache.iso(System.currentTimeMillis()));
        snapshot.put("parser_version", PARSER_VERSION);
        snapshot.put("author", author);
        snapshot.put("meta", meta);
        snapshot.put("quotes", quotesJson(quotes));
        snapshot.put("suspicious", new JSONArray());
        return snapshot;
    }

    // ------------------------------------------------------------- цены

    private static Double perMillion(JSONObject pricing, JSONObject units, String key) {
        if (!pricing.has(key) || pricing.isNull(key)) {
            return null;
        }
        if (!"token".equals(units.optString(key, ""))) {
            return null;
        }
        double value = pricing.optDouble(key, Double.NaN);
        if (Double.isNaN(value)) {
            return null;
        }
        return round4(value * MILLION);
    }

    private static double round4(double value) {
        return Math.rint(value * 10_000.0) / 10_000.0;
    }

    private static String formatSize(Integer value) {
        if (value == null || value <= 0) {
            return null;
        }
        if (value >= (int) MILLION) {
            String text = String.format(Locale.US, "%.2f", value / MILLION);
            while (text.endsWith("0")) {
                text = text.substring(0, text.length() - 1);
            }
            if (text.endsWith(".")) {
                text = text.substring(0, text.length() - 1);
            }
            return text + "M";
        }
        if (value >= 1000) {
            return Math.round(value / 1000.0) + "K";
        }
        return String.valueOf(value);
    }

    // ------------------------------------------------------------- провайдеры

    private static void matchEndpointIds(List<ApiQuote> quotes, JSONArray htmlQuotes) {
        if (htmlQuotes == null) {
            return;
        }
        List<JSONObject> remaining = new ArrayList<>();
        for (int index = 0; index < htmlQuotes.length(); index++) {
            JSONObject item = htmlQuotes.optJSONObject(index);
            if (item != null) {
                remaining.add(item);
            }
        }
        for (ApiQuote quote : quotes) {
            List<JSONObject> candidates = new ArrayList<>();
            for (JSONObject item : remaining) {
                if (quote.provider.equals(item.optString("provider", ""))) {
                    candidates.add(item);
                }
            }
            if (candidates.isEmpty()) {
                continue;
            }
            JSONObject best = null;
            double bestScore = Double.MAX_VALUE;
            for (JSONObject item : candidates) {
                double distance = Math.abs(item.optDouble("input_rub", 0) - quote.input)
                        + Math.abs(item.optDouble("output_rub", 0) - quote.output);
                String htmlQuant = item.optString("quant", "");
                if (quote.quant != null && !quote.quant.isEmpty()
                        && quote.quant.equalsIgnoreCase(htmlQuant)) {
                    distance -= 100.0;
                }
                if (distance < bestScore) {
                    bestScore = distance;
                    best = item;
                }
            }
            if (best != null) {
                quote.endpointId = emptyToNull(best.optString("endpoint_id", ""));
                remaining.remove(best);
            }
        }
    }

    private static void dedupeProviderNames(List<ApiQuote> quotes) {
        Map<String, Integer> counts = new HashMap<>();
        for (ApiQuote quote : quotes) {
            counts.put(quote.provider, counts.getOrDefault(quote.provider, 0) + 1);
        }
        for (ApiQuote quote : quotes) {
            if (counts.getOrDefault(quote.provider, 0) <= 1) {
                continue;
            }
            String tag = quote.tag == null ? "" : quote.tag;
            int slash = tag.indexOf('/');
            if (slash >= 0 && slash + 1 < tag.length()) {
                quote.provider = quote.provider + " · " + tag.substring(slash + 1);
            }
        }
    }

    // ------------------------------------------------------------- JSON

    private static JSONArray quotesJson(List<ApiQuote> quotes) throws Exception {
        JSONArray out = new JSONArray();
        for (ApiQuote quote : quotes) {
            JSONObject item = new JSONObject();
            item.put("provider", quote.provider);
            putNullable(item, "provider_tag", quote.tag);
            putNullable(item, "endpoint_id", quote.endpointId);
            item.put("input_rub", quote.input);
            item.put("output_rub", quote.output);
            putNullable(item, "cache_read_rub", quote.cacheRead);
            putNullable(item, "cache_write_rub", quote.cacheWrite);
            putNullable(item, "cache_write_1h_rub", quote.cacheWrite1h);
            putNullable(item, "context", quote.context);
            putNullable(item, "context_length", quote.contextLength);
            putNullable(item, "quant", quote.quant);
            item.put("status", quote.status);
            item.put("preferred", quote.preferred);
            putNullable(item, "max_completion_tokens", quote.maxCompletion);
            putNullable(item, "max_prompt_tokens", quote.maxPrompt);
            item.put("supported_parameters", new JSONArray(quote.supported));
            out.put(item);
        }
        return out;
    }

    private static String canonicalId(String modelKey, List<ApiQuote> quotes) throws Exception {
        List<ApiQuote> sorted = new ArrayList<>(quotes);
        sorted.sort(Comparator
                .comparing((ApiQuote quote) -> quote.tag == null ? quote.provider : quote.tag)
                .thenComparing(quote -> quote.endpointId == null ? "" : quote.endpointId));
        StringBuilder blob = new StringBuilder();
        blob.append("{\"model\":").append(quote(modelKey)).append(",\"quotes\":[");
        for (int index = 0; index < sorted.size(); index++) {
            if (index > 0) {
                blob.append(',');
            }
            ApiQuote quote = sorted.get(index);
            // Ключи в алфавитном порядке, как json.dumps(sort_keys=True) на ПК.
            blob.append("{\"c\":").append(PriceParser.pyNumber(quote.cacheRead))
                    .append(",\"ctx\":").append(nullable(quote.context))
                    .append(",\"cw\":").append(PriceParser.pyNumber(quote.cacheWrite))
                    .append(",\"cw1\":").append(PriceParser.pyNumber(quote.cacheWrite1h))
                    .append(",\"e\":").append(nullable(quote.endpointId))
                    .append(",\"i\":").append(PriceParser.pyNumber(quote.input))
                    .append(",\"o\":").append(PriceParser.pyNumber(quote.output))
                    .append(",\"p\":").append(quote(quote.provider))
                    .append(",\"q\":").append(nullable(quote.quant))
                    .append(",\"t\":").append(nullable(quote.tag))
                    .append('}');
        }
        blob.append("]}");
        return sha256(blob.toString()).substring(0, 32);
    }

    // ------------------------------------------------------------- helpers

    private static Integer nullableInt(JSONObject source, String key) {
        if (source == null || !source.has(key) || source.isNull(key)) {
            return null;
        }
        int value = source.optInt(key, 0);
        return value > 0 ? value : null;
    }

    private static Double doubleOrNull(JSONObject source, String key) {
        if (source == null || !source.has(key) || source.isNull(key)) {
            return null;
        }
        double value = source.optDouble(key, Double.NaN);
        return Double.isNaN(value) ? null : value;
    }

    private static List<String> strings(JSONArray array) {
        List<String> out = new ArrayList<>();
        if (array == null) {
            return out;
        }
        for (int index = 0; index < array.length(); index++) {
            String value = array.optString(index, "").trim();
            if (!value.isEmpty() && !out.contains(value)) {
                out.add(value);
            }
        }
        return out;
    }

    private static JSONArray copyArray(JSONArray source) {
        JSONArray out = new JSONArray();
        if (source != null) {
            for (int index = 0; index < source.length(); index++) {
                out.put(source.opt(index));
            }
        }
        return out;
    }

    private static List<String> unique(List<String> values) {
        List<String> out = new ArrayList<>();
        for (String value : values) {
            if (!out.contains(value)) {
                out.add(value);
            }
        }
        return out;
    }

    private static String join(JSONArray array) {
        List<String> values = new ArrayList<>();
        for (int index = 0; index < array.length(); index++) {
            values.add(array.optString(index, ""));
        }
        return String.join(", ", values);
    }

    private static String nullable(String value) {
        return value == null ? "null" : quote(value);
    }

    private static String quote(String value) {
        StringBuilder out = new StringBuilder("\"");
        for (int index = 0; index < value.length(); index++) {
            char ch = value.charAt(index);
            switch (ch) {
                case '"':
                    out.append("\\\"");
                    break;
                case '\\':
                    out.append("\\\\");
                    break;
                case '\n':
                    out.append("\\n");
                    break;
                case '\r':
                    out.append("\\r");
                    break;
                case '\t':
                    out.append("\\t");
                    break;
                case '\b':
                    out.append("\\b");
                    break;
                case '\f':
                    out.append("\\f");
                    break;
                default:
                    if (ch < 0x20) {
                        out.append(String.format("\\u%04x", (int) ch));
                    } else {
                        out.append(ch);
                    }
            }
        }
        return out.append('"').toString();
    }

    private static String sha256(String text) throws Exception {
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        byte[] bytes = digest.digest(text.getBytes(StandardCharsets.UTF_8));
        StringBuilder out = new StringBuilder();
        for (byte item : bytes) {
            out.append(String.format("%02x", item));
        }
        return out.toString();
    }

    private static String emptyToNull(String value) {
        return value == null || value.trim().isEmpty() ? null : value.trim();
    }

    private static void putNullable(JSONObject target, String key, Object value) throws Exception {
        target.put(key, value == null ? JSONObject.NULL : value);
    }
}
