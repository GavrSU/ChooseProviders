package ru.chooseproviders;

import android.content.Context;
import android.content.pm.PackageManager;
import android.net.wifi.WifiManager;
import android.util.Log;

import org.json.JSONObject;

import java.net.DatagramPacket;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.MulticastSocket;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.HashMap;
import java.util.Map;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;

/**
 * Автопоиск в локальной сети: UDP-broadcast/multicast на 8789.
 * Устройства с одинаковым токеном добавляют друг друга сами.
 */
public final class Discovery {
    private static final String TAG = "CP-Discovery";
    private static final int PORT = 8789;
    private static final String GROUP = "239.255.77.87";
    private static final String MAGIC = "chooseproviders";
    private static final int VERSION = 2;

    private final Engine engine;
    private final String name;
    private final int port;
    private final String tokenHash;
    private final String url;
    private final Map<String, Long> seen = new HashMap<>();

    private MulticastSocket socket;
    private Thread listener;
    private ScheduledExecutorService scheduler;
    private WifiManager.MulticastLock lock;
    private volatile boolean running;

    public Discovery(Engine engine, String name, int port, String token, String url) {
        this.engine = engine;
        this.name = name;
        this.port = port;
        this.tokenHash = tokenHash(token);
        this.url = url;
    }

    public synchronized void start(Context context) {
        if (running) {
            return;
        }
        try {
            socket = new MulticastSocket(null);
            socket.setReuseAddress(true);
            socket.bind(new InetSocketAddress(PORT));
            socket.setTimeToLive(1);
            socket.setBroadcast(true);
            try {
                socket.joinGroup(new InetSocketAddress(InetAddress.getByName(GROUP), PORT), null);
            } catch (Exception exc) {
                Log.d(TAG, "multicast join: " + exc);
            }
        } catch (Exception exc) {
            Log.d(TAG, "UDP " + PORT + " недоступен: " + exc);
            closeSocket();
            return;
        }
        acquireLock(context);
        running = true;
        listener = new Thread(this::listen, "udp-discovery");
        listener.setDaemon(true);
        listener.start();
        scheduler = Executors.newSingleThreadScheduledExecutor();
        scheduler.scheduleWithFixedDelay(this::announce, 1, 45, TimeUnit.SECONDS);
        announce();
        Log.d(TAG, "автопоиск запущен, сеть " + tokenHash);
    }

    public synchronized void stop() {
        running = false;
        if (scheduler != null) {
            scheduler.shutdownNow();
            scheduler = null;
        }
        closeSocket();
        releaseLock();
    }

    /** После смены Wi-Fi/VPN заново вступаем в multicast-группу. */
    public synchronized void refresh() {
        if (!running || socket == null) {
            return;
        }
        try {
            socket.joinGroup(new InetSocketAddress(InetAddress.getByName(GROUP), PORT), null);
        } catch (Exception ignored) {
            // некоторые интерфейсы не умеют multicast — останется broadcast
        }
        announce();
    }

    public void announce() {
        send("hello");
    }

    public void scan() {
        send("discover");
    }

    private void send(String kind) {
        MulticastSocket local = socket;
        if (local == null || !running) {
            return;
        }
        byte[] data = packet(kind);
        for (String target : new String[]{"255.255.255.255", GROUP}) {
            try {
                DatagramPacket packet = new DatagramPacket(
                        data, data.length, InetAddress.getByName(target), PORT);
                local.send(packet);
            } catch (Exception ignored) {
                // другой интерфейс или запрещён broadcast
            }
        }
    }

    private byte[] packet(String kind) {
        JSONObject payload = new JSONObject();
        try {
            payload.put("magic", MAGIC);
            payload.put("v", VERSION);
            payload.put("kind", kind);
            payload.put("name", name);
            payload.put("port", port);
            payload.put("url", url);
            payload.put("token", tokenHash);
        } catch (Exception ignored) {
            // строки простые
        }
        return payload.toString().getBytes(StandardCharsets.UTF_8);
    }

    private void listen() {
        byte[] buffer = new byte[8192];
        while (running) {
            MulticastSocket local = socket;
            if (local == null) {
                return;
            }
            try {
                DatagramPacket packet = new DatagramPacket(buffer, buffer.length);
                local.receive(packet);
                handle(new String(packet.getData(), 0, packet.getLength(),
                        StandardCharsets.UTF_8), packet.getAddress().getHostAddress());
            } catch (Exception exc) {
                if (running) {
                    Log.d(TAG, "receive: " + exc);
                }
            }
        }
    }

    private void handle(String raw, String senderIp) {
        JSONObject payload;
        try {
            payload = new JSONObject(raw);
        } catch (Exception exc) {
            return;
        }
        if (!MAGIC.equals(payload.optString("magic"))) {
            return;
        }
        if (payload.optInt("v", 0) < VERSION) {
            return;
        }
        if (!tokenHash.equals(payload.optString("token", ""))) {
            return;
        }
        String peerName = payload.optString("name", "").trim();
        String peerUrl = Net.normalize(payload.optString("url", ""));
        int peerPort = payload.optInt("port", 0);
        if (peerUrl.isEmpty() && peerPort > 0) {
            peerUrl = "http://" + senderIp + ":" + peerPort;
        }
        if (peerUrl.isEmpty()) {
            return;
        }
        if (peerName.equals(name) && Net.normalize(peerUrl).equals(Net.normalize(url))) {
            return;
        }
        if ("discover".equals(payload.optString("kind"))) {
            reply(senderIp);
        }
        if (Net.isLoopback(peerUrl)) {
            return;
        }
        synchronized (seen) {
            long now = System.currentTimeMillis();
            Long last = seen.get(peerUrl);
            if (last != null && now - last < 5000) {
                return;
            }
            seen.put(peerUrl, now);
        }
        engine.onDiscovered(peerName, peerUrl);
    }

    private void reply(String senderIp) {
        MulticastSocket local = socket;
        if (local == null) {
            return;
        }
        try {
            byte[] data = packet("hello");
            local.send(new DatagramPacket(data, data.length,
                    InetAddress.getByName(senderIp), PORT));
        } catch (Exception ignored) {
            // ответ не обязателен
        }
    }

    private void acquireLock(Context context) {
        try {
            WifiManager manager = (WifiManager) context.getApplicationContext()
                    .getSystemService(Context.WIFI_SERVICE);
            if (manager != null && context.checkSelfPermission(
                    android.Manifest.permission.CHANGE_WIFI_MULTICAST_STATE)
                    == PackageManager.PERMISSION_GRANTED) {
                lock = manager.createMulticastLock("cp-discovery");
                lock.setReferenceCounted(false);
                lock.acquire();
            }
        } catch (Exception ignored) {
            // без lock останется broadcast
        }
    }

    private void releaseLock() {
        if (lock != null) {
            try {
                lock.release();
            } catch (Exception ignored) {
                // уже отпущен
            }
            lock = null;
        }
    }

    private void closeSocket() {
        if (socket != null) {
            try {
                socket.close();
            } catch (Exception ignored) {
                // закрываем как есть
            }
            socket = null;
        }
    }

    private static String tokenHash(String token) {
        try {
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            byte[] bytes = digest.digest((token == null ? "" : token).getBytes(StandardCharsets.UTF_8));
            StringBuilder out = new StringBuilder();
            for (byte b : bytes) {
                out.append(String.format("%02x", b));
            }
            return out.substring(0, 16);
        } catch (Exception exc) {
            return "0000000000000000";
        }
    }
}
