package ru.chooseproviders;

import org.json.JSONArray;
import org.json.JSONObject;
import org.jsoup.Jsoup;
import org.jsoup.nodes.Document;
import org.jsoup.nodes.Element;
import org.jsoup.select.Elements;

import java.math.BigDecimal;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Разбор страницы routerai на телефоне: те же поля и тот же id снимка, что у
 * десктопного парсера, поэтому телефон и компьютер схлопывают одинаковые цены
 * в один снимок, а не плодят дубликаты.
 */
public final class PriceParser {
    public static final String PARSER_ID = "routerai";
    public static final String PARSER_VERSION = "android-2";

    private static final Pattern NUMBER = Pattern.compile("-?\\d+(?:[.,]\\d+)?");
    private static final Map<String, Integer> MONTHS = new HashMap<>();

    static {
        String[] names = {
                "января", "февраля", "марта", "апреля", "мая", "июня",
                "июля", "августа", "сентября", "октября", "ноября", "декабря"
        };
        for (int i = 0; i < names.length; i++) {
            MONTHS.put(names[i], i + 1);
        }
    }

    private PriceParser() {
    }

    private static final class Quote {
        String provider;
        String endpointId;
        Double inputRub;
        Double outputRub;
        Double cacheRub;
        Double cacheWriteRub;
        Double cacheWrite1hRub;
        String providerTag;
        String context;
        String quant;
    }

    public static boolean supports(String url) {
        try {
            URI uri = URI.create(url);
            String host = uri.getHost() == null ? "" : uri.getHost().toLowerCase(Locale.ROOT);
            String path = uri.getPath() == null ? "" : uri.getPath();
            return host.endsWith("routerai.ru") && path.startsWith("/models/")
                    && path.chars().filter(ch -> ch == '/').count() >= 3;
        } catch (Exception exc) {
            return false;
        }
    }

    /** Модель из URL: /models/&lt;author&gt;/&lt;slug&gt;. */
    public static String keyForUrl(String url) {
        try {
            String[] parts = URI.create(url).getPath().split("/");
            List<String> clean = new ArrayList<>();
            for (String part : parts) {
                if (!part.isEmpty()) {
                    clean.add(part);
                }
            }
            if (clean.size() >= 3 && "models".equals(clean.get(0))) {
                return "routerai:" + clean.get(1) + "/" + clean.get(2);
            }
            return "routerai:" + (URI.create(url).getPath() == null ? "" : URI.create(url).getPath());
        } catch (Exception exc) {
            return "routerai:" + url;
        }
    }

    public static JSONObject parse(String html, String url, String author) throws Exception {
        Document doc = Jsoup.parse(html, url);

        Element titleNode = doc.selectFirst("h1.model-hero__title");
        if (titleNode == null) {
            throw new IllegalArgumentException(
                    "Не найдена карточка модели (h1.model-hero__title)");
        }
        String title = text(titleNode);
        String modelId = text(doc.selectFirst("code.model-hero__id"));
        String modelKey = modelId.isEmpty() ? keyForUrl(url) : "routerai:" + modelId;

        Map<String, String> facts = new HashMap<>();
        for (Element fact : doc.select(".model-hero__fact")) {
            String label = text(fact.selectFirst(".model-hero__fact-label"))
                    .replaceAll(":$", "").trim();
            Element valueNode = fact.selectFirst(".model-hero__fact-value");
            if (!label.isEmpty() && valueNode != null) {
                facts.put(label, text(valueNode));
            }
        }

        String released = null;
        Element timeNode = doc.selectFirst(".model-hero__fact time[datetime]");
        if (timeNode != null) {
            released = timeNode.attr("datetime");
            if (released.isEmpty()) {
                released = null;
            }
        }
        if (released == null && facts.containsKey("Релиз")) {
            released = parseRelease(facts.get("Релиз"));
        }

        String contextWindow = null;
        String outputLimit = null;
        Double speedTps = null;
        Double ttftS = null;
        for (Element cardNode : doc.select(".model-specs__card")) {
            String cardTitle = text(cardNode.selectFirst(".model-specs__card-title"))
                    .toLowerCase(Locale.ROOT);
            Map<String, String> rows = new HashMap<>();
            for (Element row : cardNode.select(".model-specs__row")) {
                String label = text(row.selectFirst(".model-specs__row-label"))
                        .toLowerCase(Locale.ROOT);
                String number = text(row.selectFirst(".model-specs__row-number"));
                if (number.isEmpty()) {
                    number = text(row.selectFirst(".model-specs__row-value"));
                }
                if (!label.isEmpty()) {
                    rows.put(label, number);
                }
            }
            if (cardTitle.contains("контекст")) {
                contextWindow = emptyToNull(rows.get("всего"));
                outputLimit = emptyToNull(rows.get("на выход"));
            } else if (cardTitle.contains("скорость")) {
                speedTps = parseCompact(rows.get("генерация"));
                ttftS = parseCompact(rows.get("отклик"));
            }
        }

        List<String> modalitiesIn = texts(doc.select(".model-specs__badge_input"));
        List<String> modalitiesOut = texts(doc.select(".model-specs__badge_output"));
        List<String> features = texts(doc.select(".model-specs__chip"));

        List<Quote> quotes = parseProviders(doc);
        if (quotes.isEmpty()) {
            throw new IllegalArgumentException(
                    "Таблица провайдеров пуста — вероятно, изменилась разметка страницы");
        }

        JSONObject meta = new JSONObject();
        meta.put("key", modelKey);
        meta.put("title", title);
        putNullable(meta, "developer", emptyToNull(facts.get("Разработчик")));
        meta.put("url", url);
        putNullable(meta, "model_id", emptyToNull(modelId));
        putNullable(meta, "released", released);
        putNullable(meta, "context_window", contextWindow);
        putNullable(meta, "output_limit", outputLimit);
        putNullable(meta, "speed_tps", speedTps);
        putNullable(meta, "ttft_s", ttftS);
        meta.put("features", new JSONArray(features));
        meta.put("modalities_in", new JSONArray(modalitiesIn));
        meta.put("modalities_out", new JSONArray(modalitiesOut));

        JSONObject snapshot = new JSONObject();
        snapshot.put("id", canonicalId(modelKey, quotes));
        snapshot.put("model_key", modelKey);
        snapshot.put("source", PARSER_ID);
        snapshot.put("url", url);
        snapshot.put("fetched_at", SnapshotCache.iso(System.currentTimeMillis()));
        snapshot.put("parser_version", PARSER_VERSION);
        snapshot.put("author", author);
        snapshot.put("meta", meta);
        snapshot.put("quotes", quotesJson(quotes));
        snapshot.put("suspicious", new JSONArray());
        return snapshot;
    }

    private static List<Quote> parseProviders(Document doc) {
        List<Quote> quotes = new ArrayList<>();
        for (Element row : doc.select("tr.model-providers__row")) {
            String name = text(row.selectFirst(".model-providers__provider-name"));
            if (name.isEmpty()) {
                continue;
            }
            List<String> values = texts(row.select(".model-providers__value"));
            if (values.size() < 2) {
                continue;
            }
            Double input = parseRub(values.get(0));
            Double output = parseRub(values.get(1));
            if (input == null || output == null) {
                continue;
            }
            Quote quote = new Quote();
            quote.provider = name;
            quote.endpointId = emptyToNull(row.attr("data-endpoint-id"));
            quote.inputRub = input;
            quote.outputRub = output;
            quote.cacheRub = values.size() > 2 ? parseRub(values.get(2)) : null;
            quote.context = values.size() > 3 ? emptyToNull(values.get(3)) : null;
            quote.quant = emptyToNull(text(row.selectFirst(".model-providers__quant")));
            quotes.add(quote);
        }
        return quotes;
    }

    private static JSONArray quotesJson(List<Quote> quotes) throws Exception {
        JSONArray out = new JSONArray();
        for (Quote quote : quotes) {
            JSONObject item = new JSONObject();
            item.put("provider", quote.provider);
            putNullable(item, "endpoint_id", quote.endpointId);
            item.put("input_rub", quote.inputRub);
            item.put("output_rub", quote.outputRub);
            putNullable(item, "cache_read_rub", quote.cacheRub);
            putNullable(item, "cache_write_rub", quote.cacheWriteRub);
            putNullable(item, "cache_write_1h_rub", quote.cacheWrite1hRub);
            putNullable(item, "provider_tag", quote.providerTag);
            putNullable(item, "context", quote.context);
            putNullable(item, "quant", quote.quant);
            out.put(item);
        }
        return out;
    }

    // ------------------------------------------------------------ id как на ПК

    /**
     * Тот же id, что считает десктоп: sha256 от канонического JSON с ценами.
     * Порядок полей и формат чисел совпадают с Python json.dumps(sort_keys=True),
     * иначе одинаковые цены не схлопнутся в один снимок.
     */
    private static String canonicalId(String modelKey, List<Quote> quotes) throws Exception {
        List<Quote> sorted = new ArrayList<>(quotes);
        sorted.sort(Comparator.comparing((Quote quote) -> quote.provider)
                .thenComparing(quote -> quote.endpointId == null ? "" : quote.endpointId));
        StringBuilder blob = new StringBuilder();
        blob.append("{\"model\":").append(quote(modelKey)).append(",\"quotes\":[");
        for (int index = 0; index < sorted.size(); index++) {
            if (index > 0) {
                blob.append(',');
            }
            Quote quote = sorted.get(index);
            blob.append("{\"c\":").append(pyNumber(quote.cacheRub))
                    .append(",\"ctx\":").append(nullable(quote.context))
                    .append(",\"cw\":").append(pyNumber(quote.cacheWriteRub))
                    .append(",\"cw1\":").append(pyNumber(quote.cacheWrite1hRub))
                    .append(",\"e\":").append(nullable(quote.endpointId))
                    .append(",\"i\":").append(pyNumber(quote.inputRub))
                    .append(",\"o\":").append(pyNumber(quote.outputRub))
                    .append(",\"p\":").append(quote(quote.provider))
                    .append(",\"q\":").append(nullable(quote.quant))
                    .append(",\"t\":").append(nullable(quote.providerTag))
                    .append('}');
        }
        blob.append("]}");
        return sha256(blob.toString()).substring(0, 32);
    }

    /** Python repr(float) для цен: 29.0 → "29.0", 5.29 → "5.29". */
    static String pyNumber(Double value) {
        if (value == null) {
            return "null";
        }
        // round(x, 2) в Python — это округление двоичного double, поэтому
        // используем Math.rint, а не десятичный BigDecimal: иначе редкие
        // цены вида 2.675 дали бы другой id, чем на компьютере.
        double rounded = Math.rint(value * 100.0) / 100.0;
        BigDecimal text = BigDecimal.valueOf(rounded).stripTrailingZeros();
        String plain = text.toPlainString();
        return plain.contains(".") ? plain : plain + ".0";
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

    // ------------------------------------------------------------ числа и текст

    public static Double parseRub(String value) {
        if (value == null) {
            return null;
        }
        String cleaned = value
                .replace('\u00a0', ' ')
                .replace('\u202f', ' ')
                .replace('\u2009', ' ')
                .replace("₽", " ")
                .replace("руб.", " ")
                .replace("руб", " ");
        Matcher matcher = NUMBER.matcher(cleaned.replace(" ", ""));
        if (!matcher.find()) {
            return null;
        }
        try {
            double parsed = Double.parseDouble(matcher.group().replace(',', '.'));
            // round(..., 4) в Python округляет двоичное значение
            return Math.rint(parsed * 10_000.0) / 10_000.0;
        } catch (NumberFormatException exc) {
            return null;
        }
    }

    public static Double parseCompact(String value) {
        if (value == null) {
            return null;
        }
        Matcher matcher = NUMBER.matcher(value.replace(" ", ""));
        if (!matcher.find()) {
            return null;
        }
        try {
            return Double.parseDouble(matcher.group().replace(',', '.'));
        } catch (NumberFormatException exc) {
            return null;
        }
    }

    private static String parseRelease(String value) {
        Matcher matcher = Pattern.compile("(\\d{1,2})\\s+([а-яё]+)\\s+(\\d{4})")
                .matcher(value.trim().toLowerCase(Locale.ROOT));
        if (!matcher.find()) {
            return null;
        }
        Integer month = MONTHS.get(matcher.group(2));
        if (month == null) {
            return null;
        }
        try {
            return String.format(Locale.US, "%04d-%02d-%02d",
                    Integer.parseInt(matcher.group(3)), month, Integer.parseInt(matcher.group(1)));
        } catch (NumberFormatException exc) {
            return null;
        }
    }

    private static String text(Element node) {
        return node == null ? "" : node.text().trim();
    }

    private static List<String> texts(Elements nodes) {
        List<String> out = new ArrayList<>();
        for (Element node : nodes) {
            String value = text(node);
            if (!value.isEmpty()) {
                out.add(value);
            }
        }
        return out;
    }

    private static String emptyToNull(String value) {
        return value == null || value.trim().isEmpty() ? null : value.trim();
    }

    private static void putNullable(JSONObject target, String key, Object value) throws Exception {
        target.put(key, value == null ? JSONObject.NULL : value);
    }
}
