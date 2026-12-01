package ru.chooseproviders;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileReader;
import java.io.FileWriter;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * Локальный склад снимков цен: 30 дней, дедупликация по id/содержимому.
 * Именно эти снимки телефон отдаёт другим устройствам.
 */
public final class SnapshotCache {
    private static final long KEEP_MS = 30L * 24 * 60 * 60 * 1000;
    private static final int MAX_ITEMS = 8000;

    private final File file;
    private final LinkedHashMap<String, JSONObject> items = new LinkedHashMap<>();

    public SnapshotCache(File dir) {
        file = new File(dir, "snapshots.json");
        load();
    }

    public synchronized int merge(JSONArray incoming) {
        return mergeReturning(incoming).length();
    }

    /** То же, но возвращает именно добавленные снимки — их нужно отдать в облако. */
    public synchronized JSONArray mergeReturning(JSONArray incoming) {
        JSONArray addedItems = new JSONArray();
        if (incoming == null) {
            return addedItems;
        }
        int added = 0;
        long now = System.currentTimeMillis();
        for (int i = 0; i < incoming.length(); i++) {
            JSONObject item = incoming.optJSONObject(i);
            if (item == null) {
                continue;
            }
            if (item.optString("model_key", "").isEmpty()) {
                continue;
            }
            JSONArray quotes = item.optJSONArray("quotes");
            if (quotes == null || quotes.length() == 0) {
                continue;
            }
            String key = keyOf(item);
            long fetched = parseTime(item.optString("fetched_at", ""));
            if (fetched > 0 && now - fetched > KEEP_MS) {
                continue;
            }
            if (!items.containsKey(key)) {
                items.put(key, item);
                addedItems.put(item);
                added++;
            }
        }
        if (added > 0) {
            prune(now);
            save();
        }
        return addedItems;
    }

    public synchronized JSONArray since(long sinceMs, int limit) {
        JSONArray out = new JSONArray();
        long from = Math.max(0, sinceMs);
        for (JSONObject item : items.values()) {
            long fetched = parseTime(item.optString("fetched_at", ""));
            if (fetched >= from) {
                out.put(item);
                if (out.length() >= limit) {
                    break;
                }
            }
        }
        return out;
    }

    public synchronized JSONArray all() {
        JSONArray out = new JSONArray();
        for (JSONObject item : items.values()) {
            out.put(item);
        }
        return out;
    }

    public synchronized int size() {
        return items.size();
    }

    public synchronized long newest() {
        long best = 0;
        for (JSONObject item : items.values()) {
            best = Math.max(best, parseTime(item.optString("fetched_at", "")));
        }
        return best;
    }

    public synchronized void clear() {
        items.clear();
        save();
    }

    private void prune(long now) {
        Iterator<Map.Entry<String, JSONObject>> iterator = items.entrySet().iterator();
        while (iterator.hasNext()) {
            Map.Entry<String, JSONObject> entry = iterator.next();
            long fetched = parseTime(entry.getValue().optString("fetched_at", ""));
            if (fetched > 0 && now - fetched > KEEP_MS) {
                iterator.remove();
            }
        }
        while (items.size() > MAX_ITEMS) {
            Iterator<String> first = items.keySet().iterator();
            if (!first.hasNext()) {
                break;
            }
            first.next();
            first.remove();
        }
    }

    private void load() {
        if (!file.exists()) {
            return;
        }
        try (BufferedReader reader = new BufferedReader(new FileReader(file))) {
            StringBuilder text = new StringBuilder();
            String line;
            while ((line = reader.readLine()) != null) {
                text.append(line);
            }
            JSONArray array = new JSONArray(text.toString());
            for (int i = 0; i < array.length(); i++) {
                JSONObject item = array.optJSONObject(i);
                if (item != null && !item.optString("model_key", "").isEmpty()) {
                    items.put(keyOf(item), item);
                }
            }
        } catch (Exception ignored) {
            // повреждённый кэш просто начинаем заново
        }
    }

    private void save() {
        JSONArray array = new JSONArray();
        for (JSONObject item : items.values()) {
            array.put(item);
        }
        try {
            File tmp = new File(file.getParentFile(), file.getName() + ".tmp");
            try (FileWriter writer = new FileWriter(tmp)) {
                writer.write(array.toString());
            }
            if (!tmp.renameTo(file)) {
                try (FileWriter writer = new FileWriter(file)) {
                    writer.write(array.toString());
                }
                //noinspection ResultOfMethodCallIgnored
                tmp.delete();
            }
        } catch (Exception ignored) {
            // не критично: снимки придут при следующей синхронизации
        }
    }

    private static String keyOf(JSONObject item) {
        String id = item.optString("id", "");
        if (!id.isEmpty()) {
            return id;
        }
        return hash(item.toString());
    }

    private static String hash(String value) {
        try {
            MessageDigest digest = MessageDigest.getInstance("MD5");
            byte[] bytes = digest.digest(value.getBytes(StandardCharsets.UTF_8));
            StringBuilder out = new StringBuilder();
            for (byte b : bytes) {
                out.append(String.format("%02x", b));
            }
            return out.toString();
        } catch (Exception exc) {
            return "h" + value.hashCode();
        }
    }

    public static long parseTime(String iso) {
        if (iso == null || iso.trim().isEmpty()) {
            return 0;
        }
        String value = iso.trim();
        try {
            return OffsetDateTime.parse(value).toInstant().toEpochMilli();
        } catch (Exception ignored) {
            // пробуем другие варианты ниже
        }
        try {
            return Instant.parse(value).toEpochMilli();
        } catch (Exception ignored) {
            // и ещё один
        }
        for (String pattern : new String[]{
                "yyyy-MM-dd'T'HH:mm:ss.SSSSSS", "yyyy-MM-dd'T'HH:mm:ss", "yyyy-MM-dd HH:mm:ss"
        }) {
            try {
                DateTimeFormatter formatter = DateTimeFormatter.ofPattern(pattern);
                return java.time.LocalDateTime.parse(value, formatter)
                        .toInstant(ZoneOffset.UTC).toEpochMilli();
            } catch (Exception ignored) {
                // следующий шаблон
            }
        }
        return 0;
    }

    public static String iso(long epochMs) {
        return OffsetDateTime.ofInstant(Instant.ofEpochMilli(epochMs), ZoneOffset.UTC).toString();
    }
}
