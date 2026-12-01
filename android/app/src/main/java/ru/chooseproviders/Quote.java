package ru.chooseproviders;

import org.json.JSONObject;

/** Цена одного провайдера за 1M токенов, в рублях. */
public final class Quote {
    public String provider = "?";
    public String endpointId = "";
    public double input;
    public double output;
    public Double cache;
    public Double cacheWrite;
    public Double cacheWrite1h;
    public String providerTag = "";
    public String context = "";
    public String quant = "";

    public static Quote fromJson(JSONObject raw) {
        Quote quote = new Quote();
        quote.provider = raw.optString("provider", "?");
        quote.endpointId = raw.optString("endpoint_id", "");
        quote.input = raw.optDouble("input_rub", 0);
        quote.output = raw.optDouble("output_rub", 0);
        if (raw.has("cache_read_rub") && !raw.isNull("cache_read_rub")) {
            quote.cache = raw.optDouble("cache_read_rub");
        }
        if (raw.has("cache_write_rub") && !raw.isNull("cache_write_rub")) {
            quote.cacheWrite = raw.optDouble("cache_write_rub");
        }
        if (raw.has("cache_write_1h_rub") && !raw.isNull("cache_write_1h_rub")) {
            quote.cacheWrite1h = raw.optDouble("cache_write_1h_rub");
        }
        quote.providerTag = raw.optString("provider_tag", "");
        quote.context = raw.optString("context", "");
        quote.quant = raw.optString("quant", "");
        return quote;
    }
}
