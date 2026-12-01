package ru.chooseproviders;

import org.eclipse.paho.client.mqttv3.IMqttDeliveryToken;
import org.eclipse.paho.client.mqttv3.MqttCallbackExtended;
import org.eclipse.paho.client.mqttv3.MqttClient;
import org.eclipse.paho.client.mqttv3.MqttConnectOptions;
import org.eclipse.paho.client.mqttv3.MqttException;
import org.eclipse.paho.client.mqttv3.MqttMessage;
import org.eclipse.paho.client.mqttv3.persist.MemoryPersistence;
import org.json.JSONArray;
import org.json.JSONObject;

import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.zip.Deflater;
import java.util.zip.Inflater;

import javax.crypto.Cipher;
import javax.crypto.SecretKeyFactory;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.PBEKeySpec;
import javax.crypto.spec.SecretKeySpec;

/**
 * Облачная mesh-сеть: все устройства с одинаковым токеном встречаются на
 * публичном MQTT-брокере. Присутствие и снимки шифруются AES-GCM ключом из
 * токена, поэтому брокер не видит ни имена, ни цены.
 */
public final class CloudRelay {
    private static final String TAG = "CP-Cloud";
    public static final String DEFAULT_BROKER = "ssl://broker.hivemq.com:8883";
    private static final byte[] SALT =
            "chooseproviders-cloud-key-v1".getBytes(StandardCharsets.UTF_8);
    private static final int BATCH = 4;
    private static final long STALE_MS = 3 * 60 * 1000L;

    public interface Listener {
        void onCloudSnapshots(String name, JSONArray snapshots, String fromId);

        void onCloudPresence(String id, String name, String url, long seenAt,
                             String role, JSONObject prices);

        void onCloudPresenceGone(String id, String name);
    }

    private final Engine engine;
    private final Listener listener;
    private final String token;
    private final String name;
    private final String broker;
    private final String deviceId;
    private final byte[] key;
    private final String topicData;
    private final String topicPresence;
    private final String topicPresenceSub;
    private final String topicRequest;
    private final SecureRandom random = new SecureRandom();

    private volatile MqttClient client;
    private volatile Thread worker;
    private volatile boolean running;
    private volatile boolean connected;
    private volatile String lastError = "";
    private volatile long lastRequestReply;
    private final Map<String, Long> seen = new LinkedHashMap<>();
    private final Map<String, String> seenNames = new LinkedHashMap<>();
    private final Object publishedLock = new Object();
    private final java.util.Set<String> published = new java.util.HashSet<>();

    public CloudRelay(Engine engine, Listener listener, String token, String name,
                      String broker, String advertiseUrl) {
        this.engine = engine;
        this.listener = listener;
        this.token = token == null ? "" : token.trim();
        this.name = name;
        this.broker = broker == null || broker.trim().isEmpty() ? DEFAULT_BROKER : broker.trim();
        this.deviceId = randomHex(8);
        this.key = deriveKey(this.token);
        String room = sha256("chooseproviders-cloud-v1:" + this.token).substring(0, 32);
        String base = "chooseproviders/v1/" + room;
        this.topicData = base + "/data";
        this.topicPresence = base + "/presence";
        this.topicPresenceSub = base + "/presence/+";
        this.topicRequest = base + "/request";
    }

    public void start() {
        if (token.isEmpty() || running) {
            return;
        }
        running = true;
        worker = new Thread(this::loop, "cloud-relay");
        worker.setDaemon(true);
        worker.start();
        android.util.Log.d(TAG, "облако запущено, брокер " + broker);
    }

    private void loop() {
        android.util.Log.d(TAG, "цикл облака запущен");
        while (running) {
            tick();
            try {
                Thread.sleep(40_000);
            } catch (InterruptedException exc) {
                return;
            }
        }
    }

    public void stop() {
        running = false;
        Thread localWorker = worker;
        worker = null;
        if (localWorker != null) {
            localWorker.interrupt();
        }
        MqttClient local = client;
        client = null;
        connected = false;
        if (local != null) {
            try {
                if (local.isConnected()) {
                    local.publish(topicPresence + "/" + deviceId, new byte[0], 1, true);
                    local.disconnect();
                }
            } catch (Exception ignored) {
                // уже отключились
            }
            try {
                local.close();
            } catch (Exception ignored) {
                // закрываем как есть
            }
        }
    }

    public boolean connected() {
        return connected;
    }

    /** Сеть/VPN сменились — сообщаем новый адрес и свежие данные. */
    public void refresh() {
        refresh(false);
    }

    /** force=true — ручная синхронизация: отдаём все данные, даже уже отправленные. */
    public void refresh(boolean force) {
        if (!connected) {
            return;
        }
        try {
            publishPresence();
            publishCache(force);
        } catch (Exception exc) {
            lastError = shortError(exc);
        }
    }

    public String status() {
        if (connected) {
            int online = peers().size();
            return "подключено · узлов " + online;
        }
        if (!lastError.isEmpty()) {
            return "нет связи: " + lastError;
        }
        return "подключается…";
    }

    /** Попросить облако прислать свежие снимки от узлов. */
    public void requestNow() {
        if (connected) {
            requestSync();
        }
    }

    /** Попросить компьютер спарсить цены прямо сейчас. */
    public void requestParse() {
        if (!connected) {
            return;
        }
        JSONObject payload = new JSONObject();
        try {
            payload.put("id", deviceId);
            payload.put("name", name);
            payload.put("ts", System.currentTimeMillis() / 1000.0);
            payload.put("kind", "parse");
            publish(topicRequest, payload.toString().getBytes(StandardCharsets.UTF_8), false);
        } catch (Exception ignored) {
            // просьба не критична
        }
    }

    /** Только представиться: кнопка «Найти» не должна тянуть данные. */
    public void announce() {
        if (!connected) {
            return;
        }
        try {
            publishPresence();
        } catch (Exception exc) {
            lastError = shortError(exc);
        }
    }

    public java.util.List<String> peers() {
        long now = System.currentTimeMillis();
        java.util.List<String> out = new java.util.ArrayList<>();
        synchronized (seen) {
            Iterator<Map.Entry<String, Long>> iterator = seen.entrySet().iterator();
            while (iterator.hasNext()) {
                Map.Entry<String, Long> entry = iterator.next();
                if (now - entry.getValue() <= STALE_MS) {
                    out.add(entry.getKey());
                } else {
                    iterator.remove();
                }
            }
        }
        return out;
    }

    // ------------------------------------------------------------------ цикл

    private void tick() {
        android.util.Log.d(TAG, "цикл: клиент " + (client == null ? "нет" : "есть"));
        try {
            if (client == null) {
                connect();
            }
            if (client != null && client.isConnected()) {
                publishPresence();
                publishCache(false);
            }
        } catch (Throwable exc) {
            lastError = shortError(exc);
            connected = false;
            android.util.Log.d(TAG, "ошибка цикла: " + exc);
        }
    }

    private void connect() throws Exception {
        android.util.Log.d(TAG, "подключаюсь к " + broker);
        URI uri = URI.create(broker);
        String scheme = uri.getScheme() == null ? "ssl" : uri.getScheme().toLowerCase();
        boolean tls = scheme.equals("ssl") || scheme.equals("tls") || scheme.equals("mqtts");
        String host = uri.getHost() == null ? "broker.hivemq.com" : uri.getHost();
        int port = uri.getPort() > 0 ? uri.getPort() : (tls ? 8883 : 1883);

        MqttClient local = new MqttClient(
                (tls ? "ssl://" : "tcp://") + host + ":" + port,
                "cp" + deviceId,
                new MemoryPersistence());
        MqttConnectOptions options = new MqttConnectOptions();
        options.setCleanSession(true);
        options.setAutomaticReconnect(true);
        options.setConnectionTimeout(15);
        options.setKeepAliveInterval(60);
        options.setMaxInflight(50);
        local.setCallback(new MqttCallbackExtended() {
            @Override
            public void connectComplete(boolean reconnect, String serverURI) {
                connected = true;
                lastError = "";
                android.util.Log.d(TAG, "подключено к " + serverURI);
                // тяжёлую инициализацию — в отдельный поток: иначе блокируется
                // цикл подключения и перестают приходить сообщения
                Thread init = new Thread(CloudRelay.this::onConnected, "cloud-init");
                init.setDaemon(true);
                init.start();
            }

            @Override
            public void connectionLost(Throwable cause) {
                connected = false;
                lastError = cause == null ? "соединение потеряно" : shortError(cause);
                android.util.Log.d(TAG, "соединение потеряно: " + lastError);
            }

            @Override
            public void messageArrived(String topic, MqttMessage message) {
                handle(topic, message.getPayload());
            }

            @Override
            public void deliveryComplete(IMqttDeliveryToken token) {
                // доставка QoS 1 подтверждена
            }
        });
        // поле выставляем до connect: connectComplete может прийти раньше возврата
        client = local;
        try {
            local.connect(options);
        } catch (Exception exc) {
            client = null;
            try {
                local.close();
            } catch (Exception ignored) {
                // закрываем как есть
            }
            throw exc;
        }
        connected = local.isConnected();
    }

    private void onConnected() {
        try {
            client.subscribe(new String[]{topicData, topicPresenceSub, topicRequest},
                    new int[]{1, 1, 1});
            android.util.Log.d(TAG, "подписка ок: " + topicPresenceSub);
            synchronized (publishedLock) {
                published.clear();
            }
            publishPresence();
            publishCache(true);
            requestSync();
            // облако только что поднялось — сразу считаем обмен состоявшимся
            engine.requestSync("облако подключено");
        } catch (Exception exc) {
            lastError = shortError(exc);
            android.util.Log.d(TAG, "подписка не удалась: " + lastError);
        }
    }

    // -------------------------------------------------------------- публикация

    private void publishPresence() throws Exception {
        JSONObject payload = new JSONObject();
        payload.put("id", deviceId);
        payload.put("name", name);
        payload.put("url", engine.advertiseUrl());
        payload.put("ts", System.currentTimeMillis() / 1000.0);
        payload.put("version", 2);
        payload.put("role", "phone");
        JSONObject prices = engine.presencePrices();
        if (prices != null && prices.length() > 0) {
            payload.put("prices", prices);
        }
        publish(topicPresence + "/" + deviceId, seal(payload), true);
    }

    public void publishSnapshots(JSONArray snapshots, boolean force) {
        if (snapshots == null || snapshots.length() == 0 || !connected) {
            return;
        }
        JSONArray fresh = new JSONArray();
        synchronized (publishedLock) {
            for (int i = 0; i < snapshots.length(); i++) {
                JSONObject item = snapshots.optJSONObject(i);
                if (item == null) {
                    continue;
                }
                String id = item.optString("id", "");
                if (id.isEmpty()) {
                    id = Integer.toHexString(item.toString().hashCode());
                }
                if (force || !published.contains(id)) {
                    published.add(id);
                    fresh.put(item);
                }
            }
        }
        for (int start = 0; start < fresh.length(); start += BATCH) {
            JSONArray batch = new JSONArray();
            for (int i = start; i < Math.min(start + BATCH, fresh.length()); i++) {
                batch.put(fresh.opt(i));
            }
            JSONObject payload = new JSONObject();
            try {
                payload.put("from", deviceId);
                payload.put("name", name);
                payload.put("snapshots", batch);
                publish(topicData, seal(payload), false);
            } catch (Exception exc) {
                lastError = shortError(exc);
                break;
            }
        }
    }

    public void publishCache(boolean force) {
        if (!connected) {
            return;
        }
        long since = System.currentTimeMillis() - 7L * 24 * 60 * 60 * 1000;
        JSONArray cached = engine.cache.since(since, 160);
        publishSnapshots(cached, force);
    }

    private void requestSync() {
        JSONObject payload = new JSONObject();
        try {
            payload.put("id", deviceId);
            payload.put("name", name);
            payload.put("ts", System.currentTimeMillis() / 1000.0);
            publish(topicRequest, payload.toString().getBytes(StandardCharsets.UTF_8), false);
        } catch (Exception ignored) {
            // запрос не критичен
        }
    }

    private void publish(String topic, byte[] payload, boolean retain) throws Exception {
        MqttClient local = client;
        if (local == null) {
            throw new IllegalStateException("нет соединения");
        }
        MqttMessage message = new MqttMessage(payload);
        message.setQos(1);
        message.setRetained(retain);
        local.publish(topic, message);
    }

    // ------------------------------------------------------------------ приём

    private void handle(String topic, byte[] payload) {
        try {
            if (topic.equals(topicRequest)) {
                handleRequest(payload);
                return;
            }
            if (topic.startsWith(topicPresence + "/")) {
                if (payload.length < 13) {
                    // узел корректно попрощался: пустой retained-пакет
                    String id = topic.substring(topic.lastIndexOf('/') + 1);
                    String goneName;
                    synchronized (seen) {
                        goneName = seenNames.remove(id);
                    }
                    listener.onCloudPresenceGone(id, goneName == null ? "" : goneName);
                    return;
                }
                handlePresence(payload);
                return;
            }
            if (topic.equals(topicData)) {
                handleData(payload);
            }
        } catch (Exception exc) {
            // чужой/битый пакет не должен ронять облако
            android.util.Log.d(TAG, "пакет пропущен: " + exc);
        }
    }

    private void handlePresence(byte[] payload) throws Exception {
        JSONObject data = open(payload);
        String id = data.optString("id", "");
        if (id.isEmpty() || id.equals(deviceId)) {
            return;
        }
        String peerName = data.optString("name", "устройство");
        if (name.equals(peerName)) {
            // наш же retained-пакет от прошлого запуска
            return;
        }
        String url = data.optString("url", "");
        long ts = (long) (data.optDouble("ts", 0) * 1000);
        if (ts <= 0) {
            ts = System.currentTimeMillis();
        }
        if (System.currentTimeMillis() - ts > 60L * 60 * 1000) {
            // старый retained-пакет от давно закрытого процесса: убираем из брокера
            try {
                publish(topicPresence + "/" + id, new byte[0], true);
            } catch (Exception ignored) {
                // уборка не критична
            }
            return;
        }
        synchronized (seen) {
            // один узел = одно имя: старые retained-пакеты того же устройства не копим
            seen.put(peerName, System.currentTimeMillis());
            seenNames.put(id, peerName);
        }
        android.util.Log.d(TAG, "узел в облаке: " + peerName + " " + url);
        listener.onCloudPresence(id, peerName, url, ts,
                data.optString("role", ""), data.optJSONObject("prices"));
    }

    private void handleData(byte[] payload) throws Exception {
        JSONObject data = open(payload);
        if (deviceId.equals(data.optString("from", ""))) {
            return;
        }
        JSONArray items = data.optJSONArray("snapshots");
        if (items == null || items.length() == 0) {
            return;
        }
        synchronized (publishedLock) {
            for (int i = 0; i < items.length(); i++) {
                JSONObject item = items.optJSONObject(i);
                if (item == null) {
                    continue;
                }
                String id = item.optString("id", "");
                if (id.isEmpty()) {
                    id = Integer.toHexString(item.toString().hashCode());
                }
                published.add(id);
            }
        }
        listener.onCloudSnapshots(
                data.optString("name", "облако"), items, data.optString("from", ""));
    }

    private void handleRequest(byte[] payload) {
        try {
            JSONObject data = new JSONObject(new String(payload, StandardCharsets.UTF_8));
            if (deviceId.equals(data.optString("id", ""))) {
                return;
            }
            if ("parse".equals(data.optString("kind", ""))) {
                // телефон-парсер тоже может выполнить просьбу сети
                if (engine.canParsePrices()) {
                    engine.parseNow();
                }
                return;
            }
            long now = System.currentTimeMillis();
            if (now - lastRequestReply < 20_000) {
                return;
            }
            lastRequestReply = now;
            publishCache(true);
        } catch (Exception ignored) {
            // битый запрос
        }
    }

    // ------------------------------------------------------------------ крипто

    private byte[] seal(JSONObject payload) throws Exception {
        byte[] raw = payload.toString().getBytes(StandardCharsets.UTF_8);
        byte[] compressed = deflate(raw);
        byte[] nonce = new byte[12];
        random.nextBytes(nonce);
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.ENCRYPT_MODE, new SecretKeySpec(key, "AES"),
                new GCMParameterSpec(128, nonce));
        byte[] encrypted = cipher.doFinal(compressed);
        byte[] out = new byte[nonce.length + encrypted.length];
        System.arraycopy(nonce, 0, out, 0, nonce.length);
        System.arraycopy(encrypted, 0, out, nonce.length, encrypted.length);
        return out;
    }

    private JSONObject open(byte[] payload) throws Exception {
        if (payload.length < 13) {
            throw new IllegalArgumentException("short payload");
        }
        byte[] nonce = new byte[12];
        System.arraycopy(payload, 0, nonce, 0, 12);
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.DECRYPT_MODE, new SecretKeySpec(key, "AES"),
                new GCMParameterSpec(128, nonce));
        byte[] compressed = cipher.doFinal(payload, 12, payload.length - 12);
        byte[] raw = inflate(compressed);
        return new JSONObject(new String(raw, StandardCharsets.UTF_8));
    }

    private static byte[] deriveKey(String token) {
        try {
            String material = sha256(token).substring(0, 64);
            SecretKeyFactory factory = SecretKeyFactory.getInstance("PBKDF2WithHmacSHA256");
            PBEKeySpec spec = new PBEKeySpec(material.toCharArray(), SALT, 20_000, 256);
            byte[] key = factory.generateSecret(spec).getEncoded();
            spec.clearPassword();
            return key;
        } catch (Exception exc) {
            throw new IllegalStateException("не удалось вывести ключ", exc);
        }
    }

    private static String sha256(String value) {
        try {
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            byte[] bytes = digest.digest(value.getBytes(StandardCharsets.UTF_8));
            StringBuilder out = new StringBuilder();
            for (byte b : bytes) {
                out.append(String.format("%02x", b));
            }
            return out.toString();
        } catch (Exception exc) {
            return "0" + value.hashCode();
        }
    }

    private static byte[] deflate(byte[] raw) {
        Deflater deflater = new Deflater(Deflater.BEST_COMPRESSION);
        deflater.setInput(raw);
        deflater.finish();
        java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
        byte[] buffer = new byte[4096];
        while (!deflater.finished()) {
            int count = deflater.deflate(buffer);
            out.write(buffer, 0, count);
        }
        deflater.end();
        return out.toByteArray();
    }

    private static byte[] inflate(byte[] compressed) throws Exception {
        Inflater inflater = new Inflater();
        inflater.setInput(compressed);
        java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
        byte[] buffer = new byte[4096];
        while (!inflater.finished()) {
            int count = inflater.inflate(buffer);
            if (count == 0 && inflater.needsInput()) {
                break;
            }
            out.write(buffer, 0, count);
        }
        inflater.end();
        return out.toByteArray();
    }

    private static String randomHex(int bytes) {
        byte[] data = new byte[bytes];
        new SecureRandom().nextBytes(data);
        StringBuilder out = new StringBuilder();
        for (byte b : data) {
            out.append(String.format("%02x", b));
        }
        return out.toString();
    }

    private static String shortError(Throwable exc) {
        String text = exc.getMessage();
        if (text == null || text.trim().isEmpty()) {
            text = exc.getClass().getSimpleName();
        }
        return text.length() > 120 ? text.substring(0, 120) + "…" : text;
    }
}
