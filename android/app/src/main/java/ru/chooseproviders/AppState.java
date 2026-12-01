package ru.chooseproviders;

import android.content.Context;
import android.content.SharedPreferences;
import android.os.Build;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;

/** Настройки и список устройств. Всё хранится локально в SharedPreferences. */
public final class AppState {
    public static final int[] INTERVALS = {30, 60, 300, 900, 1800, 3600};
    public static final String[] INTERVAL_LABELS = {
            "30 секунд (тест)", "1 минута", "5 минут", "15 минут", "30 минут", "1 час"
    };

    private final SharedPreferences prefs;

    public AppState(Context context) {
        prefs = context.getSharedPreferences("chooseproviders", Context.MODE_PRIVATE);
        migrateWatchlist();
    }

    /**
     * До версии 2.3 список моделей на телефоне автоматически собирался с
     * компьютеров. Теперь это отдельный выбор телефона, поэтому старый
     * авто-список один раз очищаем: иначе на телефоне показывались бы модели
     * всех компьютеров.
     */
    private void migrateWatchlist() {
        if (prefs.getInt("watch_schema", 1) >= 2) {
            return;
        }
        SharedPreferences.Editor editor = prefs.edit();
        if (prefs.getBoolean("watch_auto", false)) {
            editor.putString("watch_urls", "[]");
        }
        editor.putBoolean("watch_auto", false);
        editor.putInt("watch_schema", 2);
        editor.apply();
    }

    // ------------------------------------------------------------------ имя и сервер

    public String name() {
        String saved = prefs.getString("name", "");
        if (saved != null && !saved.trim().isEmpty()) {
            return saved.trim();
        }
        String model = Build.MODEL == null ? "phone" : Build.MODEL;
        return "Android " + model;
    }

    public void setName(String value) {
        prefs.edit().putString("name", value == null ? "" : value.trim()).apply();
    }

    public int port() {
        // 8788 не конфликтует с adb reverse tcp:8787, которым пользуются при отладке
        return prefs.getInt("port", 8788);
    }

    public void setPort(int value) {
        prefs.edit().putInt("port", value).apply();
    }

    public String token() {
        return prefs.getString("token", "");
    }

    public void setToken(String value) {
        prefs.edit().putString("token", value == null ? "" : value.trim()).apply();
    }

    public boolean cloudEnabled() {
        return prefs.getBoolean("cloud", true);
    }

    public void setCloudEnabled(boolean value) {
        prefs.edit().putBoolean("cloud", value).apply();
    }

    public String cloudBroker() {
        String value = prefs.getString("cloud_broker", "");
        return value == null || value.trim().isEmpty()
                ? "ssl://broker.hivemq.com:8883" : value.trim();
    }

    public void setCloudBroker(String value) {
        prefs.edit().putString("cloud_broker", value == null ? "" : value.trim()).apply();
    }

    public boolean serverEnabled() {
        return prefs.getBoolean("server", true);
    }

    public void setServerEnabled(boolean value) {
        prefs.edit().putBoolean("server", value).apply();
    }

    /** Адрес, который сообщаем другим; пусто — определять автоматически. */
    public String advertise() {
        return prefs.getString("advertise", "");
    }

    public void setAdvertise(String value) {
        prefs.edit().putString("advertise", value == null ? "" : value.trim()).apply();
    }

    // ------------------------------------------------------------- синхронизация

    public int interval() {
        int value = prefs.getInt("interval", 900);
        for (int item : INTERVALS) {
            if (item == value) {
                return value;
            }
        }
        return 900;
    }

    public void setInterval(int seconds) {
        prefs.edit().putInt("interval", seconds).apply();
    }

    public boolean autoSync() {
        return prefs.getBoolean("auto_sync", true);
    }

    public void setAutoSync(boolean value) {
        prefs.edit().putBoolean("auto_sync", value).apply();
    }

    public boolean startOnBoot() {
        return prefs.getBoolean("boot", true);
    }

    public void setStartOnBoot(boolean value) {
        prefs.edit().putBoolean("boot", value).apply();
    }

    public long lastSync() {
        return prefs.getLong("last_sync", 0);
    }

    public void setLastSync(long value) {
        prefs.edit().putLong("last_sync", value).apply();
    }

    // ---------------------------------------------------------- цены: кто и когда

    public String priceAt() {
        return prefs.getString("price_at", "");
    }

    public String priceBy() {
        return prefs.getString("price_by", "");
    }

    public String planAt() {
        return prefs.getString("plan_at", "");
    }

    public String planBy() {
        return prefs.getString("plan_by", "");
    }

    public String planSeed() {
        return prefs.getString("plan_seed", "");
    }

    /** Телефон сам парсит routerai (не только просит компьютер). */
    public boolean parseEnabled() {
        return prefs.getBoolean("parse_enabled", false);
    }

    public void setParseEnabled(boolean value) {
        prefs.edit().putBoolean("parse_enabled", value).apply();
    }

    /** Адреса моделей, которые парсит сеть (приходят с компьютера). */
    public List<String> watchUrls() {
        List<String> out = new ArrayList<>();
        String raw = prefs.getString("watch_urls", "[]");
        try {
            JSONArray array = new JSONArray(raw);
            for (int i = 0; i < array.length(); i++) {
                String url = array.optString(i, "").trim();
                if (!url.isEmpty()) {
                    out.add(url);
                }
            }
        } catch (JSONException ignored) {
            // повреждённый список — начнём с пустого
        }
        return out;
    }

    /** true — список моделей пришёл из сети и его можно обновлять автоматически. */
    public boolean watchAuto() {
        return prefs.getBoolean("watch_auto", true);
    }

    public void setWatchUrls(List<String> urls) {
        setWatchUrls(urls, true);
    }

    public void setWatchUrls(List<String> urls, boolean auto) {
        JSONArray array = new JSONArray();
        for (String url : urls) {
            if (url != null && !url.trim().isEmpty()) {
                array.put(url.trim());
            }
        }
        prefs.edit().putString("watch_urls", array.toString())
                .putBoolean("watch_auto", auto).apply();
    }

    public void setPriceState(String at, String by) {
        prefs.edit().putString("price_at", at == null ? "" : at)
                .putString("price_by", by == null ? "" : by).apply();
    }

    public void setPlanState(String at, String by, String seed) {
        prefs.edit().putString("plan_at", at == null ? "" : at)
                .putString("plan_by", by == null ? "" : by)
                .putString("plan_seed", seed == null ? "" : seed).apply();
    }

    // ------------------------------------------------------------ расчёт цены

    public String scenario() {
        String value = prefs.getString("scenario", "normal");
        if (!"bad".equals(value) && !"good".equals(value)) {
            value = "normal";
        }
        return value;
    }

    public void setScenario(String value) {
        prefs.edit().putString("scenario", value).apply();
    }

    public Estimate.Params params() {
        return new Estimate.Params(
                prefs.getInt("work_context", 316_000),
                prefs.getInt("work_output", 1_024),
                prefs.getInt("work_cycles", 3),
                prefs.getFloat("work_keep", 0.15f),
                scenario()
        );
    }

    public void setParams(Estimate.Params params) {
        prefs.edit()
                .putInt("work_context", params.context)
                .putInt("work_output", params.output)
                .putInt("work_cycles", params.cycles)
                .putFloat("work_keep", (float) params.keep)
                .putString("scenario", params.scenario)
                .apply();
    }

    /** Свой лимит контекста для модели; 0 — использовать общий. */
    public int modelContext(String modelKey) {
        if (modelKey == null || modelKey.isEmpty()) {
            return 0;
        }
        return prefs.getInt("model_context:" + modelKey, 0);
    }

    public void setModelContext(String modelKey, int context) {
        if (modelKey == null || modelKey.isEmpty()) {
            return;
        }
        String key = "model_context:" + modelKey;
        if (context > 0) {
            prefs.edit().putInt(key, context).apply();
        } else {
            prefs.edit().remove(key).apply();
        }
    }

    public Estimate.Params paramsFor(String modelKey) {
        Estimate.Params base = params();
        int own = modelContext(modelKey);
        return own > 0 ? base.withContext(own) : base;
    }

    // ------------------------------------------------------------------ устройства

    public synchronized List<Peer> peers() {
        List<Peer> out = new ArrayList<>();
        String raw = prefs.getString("peers", "[]");
        try {
            JSONArray array = new JSONArray(raw);
            for (int i = 0; i < array.length(); i++) {
                JSONObject item = array.optJSONObject(i);
                if (item != null) {
                    out.add(Peer.fromJson(item));
                }
            }
        } catch (JSONException ignored) {
            // повреждённый список — начинаем с пустого
        }
        return out;
    }

    public synchronized void savePeers(List<Peer> peers) {
        JSONArray array = new JSONArray();
        for (Peer peer : peers) {
            array.put(peer.toJson());
        }
        prefs.edit().putString("peers", array.toString()).apply();
    }

    public synchronized void addPeer(Peer peer) {
        List<Peer> peers = peers();
        for (Peer existing : peers) {
            if (sameTarget(existing.url, peer.url)) {
                existing.name = peer.name;
                existing.auto = existing.auto && peer.auto;
                savePeers(peers);
                return;
            }
        }
        peers.add(peer);
        savePeers(peers);
    }

    public synchronized void removePeer(String id) {
        List<Peer> peers = peers();
        peers.removeIf(peer -> peer.id.equals(id));
        savePeers(peers);
    }

    public synchronized void renamePeer(String id, String name) {
        List<Peer> peers = peers();
        for (Peer peer : peers) {
            if (peer.id.equals(id)) {
                peer.name = name == null ? "" : name.trim();
            }
        }
        savePeers(peers);
    }

    public static boolean sameTarget(String first, String second) {
        return Net.normalize(first).equalsIgnoreCase(Net.normalize(second));
    }
}
