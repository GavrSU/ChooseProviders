package ru.chooseproviders;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;

/** Последние цены одной модели (свежайший снимок). */
public final class ModelPrices {
    public String key = "";
    public String title = "";
    public String developer = "";
    public long fetchedAt;
    public String author = "";
    public final List<Quote> quotes = new ArrayList<>();

    public static ModelPrices fromSnapshot(JSONObject item) {
        String key = item.optString("model_key", "");
        JSONObject meta = item.optJSONObject("meta");
        if (key.isEmpty() || meta == null) {
            return null;
        }
        ModelPrices model = new ModelPrices();
        model.key = key;
        model.title = meta.optString("title", key);
        model.developer = meta.optString("developer", "");
        model.fetchedAt = SnapshotCache.parseTime(item.optString("fetched_at", ""));
        model.author = item.optString("author", "");
        JSONArray quotes = item.optJSONArray("quotes");
        if (quotes != null) {
            for (int i = 0; i < quotes.length(); i++) {
                JSONObject raw = quotes.optJSONObject(i);
                if (raw != null) {
                    model.quotes.add(Quote.fromJson(raw));
                }
            }
        }
        return model;
    }

    public String fetchedLabel() {
        return Format.agoOr(fetchedAt, "—");
    }
}
