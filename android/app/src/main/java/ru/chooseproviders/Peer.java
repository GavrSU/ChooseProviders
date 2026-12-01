package ru.chooseproviders;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;
import java.util.UUID;

/** Одно устройство в mesh-сети: компьютер или второй телефон. */
public final class Peer {
    public String id = "";
    public String name = "";
    public String url = "";
    /** найден сам (входящий контакт), а не добавлен вручную */
    public boolean auto;
    public boolean online;
    public long lastSeen;
    public long lastSync;
    public long lastPush;
    public int latency;
    public int remotePeers;
    public String version = "";
    public String error = "";
    /** узел умеет сам парсить цены (компьютер или телефон с настройкой) */
    public boolean canParse;
    /** узел виден через облако, прямого адреса может не быть */
    public boolean cloud;
    /** модели, которые нужны этому устройству; обновляется при синхронизации */
    public List<String> watch = new ArrayList<>();

    public static Peer create(String name, String url) {
        Peer peer = new Peer();
        peer.id = UUID.randomUUID().toString().substring(0, 8);
        peer.name = name == null ? "" : name.trim();
        peer.url = Net.normalize(url);
        if (peer.name.isEmpty()) {
            peer.name = Net.hostLabel(peer.url);
        }
        return peer;
    }

    public JSONObject toJson() {
        JSONObject out = new JSONObject();
        try {
            out.put("id", id);
            out.put("name", name);
            out.put("url", url);
            out.put("auto", auto);
            out.put("online", online);
            out.put("last_seen", lastSeen);
            out.put("last_sync", lastSync);
            out.put("last_push", lastPush);
            out.put("latency", latency);
            out.put("remote_peers", remotePeers);
            out.put("version", version);
            out.put("error", error);
            out.put("can_parse", canParse);
            out.put("watch", new JSONArray(watch));
        } catch (JSONException ignored) {
            // поля простые, ошибок быть не должно
        }
        return out;
    }

    public static Peer fromJson(JSONObject raw) {
        Peer peer = new Peer();
        peer.id = raw.optString("id", "");
        if (peer.id.isEmpty()) {
            peer.id = UUID.randomUUID().toString().substring(0, 8);
        }
        peer.name = raw.optString("name", "");
        peer.url = raw.optString("url", "");
        peer.auto = raw.optBoolean("auto", false);
        peer.online = raw.optBoolean("online", false);
        peer.lastSeen = raw.optLong("last_seen", 0);
        peer.lastSync = raw.optLong("last_sync", 0);
        peer.lastPush = raw.optLong("last_push", 0);
        peer.latency = raw.optInt("latency", 0);
        peer.remotePeers = raw.optInt("remote_peers", 0);
        peer.version = raw.optString("version", "");
        peer.error = raw.optString("error", "");
        peer.canParse = raw.optBoolean("can_parse", false);
        JSONArray watch = raw.optJSONArray("watch");
        if (watch != null) {
            for (int index = 0; index < watch.length(); index++) {
                String url = watch.optString(index, "").trim();
                if (!url.isEmpty() && !peer.watch.contains(url)) {
                    peer.watch.add(url);
                }
            }
        }
        return peer;
    }

    public String label() {
        return name == null || name.isEmpty() ? (cloud ? "облако" : Net.hostLabel(url)) : name.trim();
    }
}
