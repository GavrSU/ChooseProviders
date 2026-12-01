package ru.chooseproviders;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.IOException;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

import fi.iki.elonen.NanoHTTPD;

/**
 * HTTP-сервер телефона: те же эндпоинты, что у десктопа, плюс /v1/network
 * со сведениями о mesh-сети. Работает поверх Wi-Fi, мобильной сети и VPN.
 */
public final class PeerServer extends NanoHTTPD {
    public static final String SERVICE = "chooseproviders";
    public static final int API_VERSION = 2;
    private static final long MAX_BODY = 16L * 1024 * 1024;

    private final Engine engine;

    public PeerServer(int port, Engine engine) {
        super(port);
        this.engine = engine;
    }

    @Override
    public Response serve(IHTTPSession session) {
        String uri = session.getUri();
        Method method = session.getMethod();
        Map<String, String> headers = session.getHeaders();

        if ("/v1/ping".equals(uri) && Method.GET.equals(method)) {
            if (authorized(headers)) {
                remember(session, headers);
            }
            return json(Response.Status.OK, ping());
        }
        if ("/v1/snapshots".equals(uri)) {
            if (!authorized(headers)) {
                return error(Response.Status.UNAUTHORIZED, "bad token");
            }
            remember(session, headers);
            if (Method.GET.equals(method)) {
                return snapshots(session);
            }
            if (Method.POST.equals(method)) {
                return receive(session, headers);
            }
        }
        if ("/v1/network".equals(uri) && Method.GET.equals(method)) {
            if (!authorized(headers)) {
                return error(Response.Status.UNAUTHORIZED, "bad token");
            }
            remember(session, headers);
            return json(Response.Status.OK, network());
        }
        if ("/v1/parse".equals(uri) && Method.POST.equals(method)) {
            if (!authorized(headers)) {
                return error(Response.Status.UNAUTHORIZED, "bad token");
            }
            remember(session, headers);
            if (engine.canParsePrices()) {
                engine.parseNow();
            }
            JSONObject out = new JSONObject();
            try {
                out.put("ok", true);
                out.put("parsing", engine.canParsePrices());
            } catch (org.json.JSONException ignored) {
                // поля простые
            }
            return json(Response.Status.OK, out);
        }
        return error(Response.Status.NOT_FOUND, "not found");
    }

    private void remember(IHTTPSession session, Map<String, String> headers) {
        try {
            engine.rememberIncoming(
                    header(headers, "x-peer-name"),
                    header(headers, "x-peer-url"),
                    session.getRemoteIpAddress()
            );
        } catch (Exception ignored) {
            // знакомство не должно ломать запрос
        }
    }

    private JSONObject ping() {
        JSONObject out = new JSONObject();
        try {
            out.put("peer", engine.state.name());
            out.put("service", SERVICE);
            out.put("role", "phone");
            out.put("version", API_VERSION);
            out.put("interval", engine.state.interval());
            out.put("snapshots", engine.cache.size());
            out.put("last_sync", SnapshotCache.iso(engine.lastSync()));
            out.put("can_parse", engine.canParsePrices());
            out.put("prices", engine.priceState());
            out.put("watch", new JSONArray(engine.state.watchUrls()));
        } catch (org.json.JSONException ignored) {
            // значения простые
        }
        return out;
    }

    private Response snapshots(IHTTPSession session) {
        long since = 0;
        String raw = session.getParms().get("since");
        if (raw != null && !raw.isEmpty()) {
            since = SnapshotCache.parseTime(raw);
        }
        JSONArray items = engine.cache.since(since, 3000);
        JSONObject out = new JSONObject();
        try {
            out.put("snapshots", items);
            out.put("peer", engine.state.name());
        } catch (org.json.JSONException ignored) {
            // значения простые
        }
        return json(Response.Status.OK, out);
    }

    private Response receive(IHTTPSession session, Map<String, String> headers) {
        long length = 0;
        try {
            length = Long.parseLong(header(headers, "content-length"));
        } catch (Exception ignored) {
            // проверим фактическое тело ниже
        }
        if (length > MAX_BODY) {
            return error(Response.Status.PAYLOAD_TOO_LARGE, "bad body size");
        }
        try {
            Map<String, String> files = new HashMap<>();
            session.parseBody(files);
            String body = files.get("postData");
            if (body == null || body.isEmpty()) {
                return error(Response.Status.BAD_REQUEST, "empty body");
            }
            JSONObject payload = new JSONObject(body);
            JSONArray items = payload.optJSONArray("snapshots");
            if (items == null) {
                return error(Response.Status.BAD_REQUEST, "bad payload");
            }
            int added = engine.receive(items);
            JSONObject out = new JSONObject();
            out.put("received", items.length());
            out.put("new", added);
            return json(Response.Status.OK, out);
        } catch (IOException | org.json.JSONException exc) {
            return error(Response.Status.BAD_REQUEST, "bad payload: " + exc.getMessage());
        } catch (NanoHTTPD.ResponseException exc) {
            return error(Response.Status.BAD_REQUEST, "bad payload: " + exc.getMessage());
        }
    }

    private JSONObject network() {
        JSONObject out = new JSONObject();
        try {
            out.put("peer", engine.state.name());
            out.put("service", SERVICE);
            out.put("role", "phone");
            out.put("version", API_VERSION);
            out.put("interval", engine.state.interval());
            out.put("last_sync", SnapshotCache.iso(engine.lastSync()));
            out.put("snapshots", engine.cache.size());
            out.put("can_parse", engine.canParsePrices());
            out.put("prices", engine.priceState());
            out.put("watchlist", new JSONArray(engine.state.watchUrls()));
            JSONObject required = new JSONObject();
            for (Map.Entry<String, List<String>> entry : engine.requiredModelSources().entrySet()) {
                required.put(entry.getKey(), new JSONArray(entry.getValue()));
            }
            out.put("required", required);
            JSONArray peers = new JSONArray();
            for (Peer peer : engine.peers()) {
                JSONObject item = new JSONObject();
                item.put("name", peer.label());
                item.put("address", peer.cloud ? "облако" : Net.hostLabel(peer.url));
                item.put("url", peer.url);
                item.put("online", peer.online);
                item.put("cloud", peer.cloud);
                item.put("last_sync", SnapshotCache.iso(peer.lastSync));
                item.put("auto", peer.auto);
                peers.put(item);
            }
            out.put("peers", peers);
        } catch (org.json.JSONException ignored) {
            // значения простые
        }
        return out;
    }

    private boolean authorized(Map<String, String> headers) {
        String token = engine.state.token();
        return token.isEmpty() || token.equals(header(headers, "x-peer-token"));
    }

    private static String header(Map<String, String> headers, String name) {
        String value = headers.get(name);
        if (value != null) {
            return value.trim();
        }
        for (Map.Entry<String, String> entry : headers.entrySet()) {
            if (entry.getKey().equalsIgnoreCase(name)) {
                return entry.getValue() == null ? "" : entry.getValue().trim();
            }
        }
        return "";
    }

    private static Response json(Response.Status status, JSONObject payload) {
        return newFixedLengthResponse(status, "application/json; charset=utf-8",
                payload.toString());
    }

    private static Response error(Response.Status status, String message) {
        JSONObject out = new JSONObject();
        try {
            out.put("error", message);
        } catch (org.json.JSONException ignored) {
            // строка простая
        }
        return json(status, out);
    }
}
