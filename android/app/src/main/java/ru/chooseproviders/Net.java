package ru.chooseproviders;

import android.content.Context;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;

import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.NetworkInterface;
import java.net.URI;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Locale;

/** HTTP-обмен с другими устройствами и сведения о сети телефона. */
public final class Net {
    public static final String USER_AGENT = "ChooseProviders-Android/2";

    private Net() {
    }

    public static String normalize(String raw) {
        String value = raw == null ? "" : raw.trim();
        if (value.isEmpty()) {
            return "";
        }
        if (!value.startsWith("http://") && !value.startsWith("https://")) {
            value = "http://" + value;
        }
        while (value.endsWith("/")) {
            value = value.substring(0, value.length() - 1);
        }
        for (String tail : new String[]{"/v1/ping", "/v1/snapshots", "/v1/network", "/v1"}) {
            if (value.toLowerCase(Locale.ROOT).endsWith(tail)) {
                value = value.substring(0, value.length() - tail.length());
                while (value.endsWith("/")) {
                    value = value.substring(0, value.length() - 1);
                }
            }
        }
        return value;
    }

    public static String hostLabel(String base) {
        String value = normalize(base);
        try {
            URI uri = URI.create(value);
            String host = uri.getHost();
            if (host == null) {
                return value;
            }
            int port = uri.getPort();
            return port > 0 ? host + ":" + port : host;
        } catch (Exception exc) {
            return value.replaceFirst("^https?://", "");
        }
    }

    public static boolean isLoopback(String url) {
        try {
            URI uri = URI.create(normalize(url));
            String host = uri.getHost();
            return host == null || host.startsWith("127.") || "localhost".equalsIgnoreCase(host)
                    || "::1".equals(host);
        } catch (Exception exc) {
            return true;
        }
    }

    /** Адрес из домашней/офисной сети: с мобильного интернета он недоступен. */
    public static boolean privateLan(String url) {
        try {
            String host = URI.create(normalize(url)).getHost();
            if (host == null) {
                return false;
            }
            if (host.startsWith("192.168.") || host.startsWith("169.254.")) {
                return true;
            }
            if (host.startsWith("10.")) {
                return true;
            }
            if (host.startsWith("172.")) {
                String[] parts = host.split("\\.");
                if (parts.length > 1) {
                    int second = Integer.parseInt(parts[1]);
                    return second >= 16 && second <= 31;
                }
            }
            return false;
        } catch (Exception exc) {
            return false;
        }
    }

    public static boolean onWifi(Context context) {
        try {
            ConnectivityManager manager = (ConnectivityManager) context.getSystemService(
                    Context.CONNECTIVITY_SERVICE);
            NetworkCapabilities caps = manager.getNetworkCapabilities(manager.getActiveNetwork());
            return caps != null && caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI);
        } catch (Exception exc) {
            return false;
        }
    }

    public static JSONObject getJson(String url, String token, String name, String advertise,
                                     int timeoutMs) throws IOException {
        return request(url, "GET", token, name, advertise, null, timeoutMs);
    }

    public static JSONObject postJson(String url, String token, String name, String advertise,
                                      String body, int timeoutMs) throws IOException {
        return request(url, "POST", token, name, advertise, body, timeoutMs);
    }

    private static JSONObject request(String url, String method, String token, String name,
                                      String advertise, String body, int timeoutMs)
            throws IOException {
        HttpURLConnection connection = null;
        try {
            connection = (HttpURLConnection) new URL(url).openConnection();
            connection.setRequestMethod(method);
            connection.setConnectTimeout(Math.min(timeoutMs, 15_000));
            connection.setReadTimeout(timeoutMs);
            connection.setRequestProperty("Accept", "application/json");
            connection.setRequestProperty("User-Agent", USER_AGENT);
            if (name != null && !name.isEmpty()) {
                connection.setRequestProperty("X-Peer-Name", name);
            }
            if (advertise != null && !advertise.isEmpty()) {
                connection.setRequestProperty("X-Peer-Url", advertise);
            }
            if (token != null && !token.isEmpty()) {
                connection.setRequestProperty("X-Peer-Token", token);
            }
            if (body != null) {
                byte[] payload = body.getBytes(StandardCharsets.UTF_8);
                connection.setDoOutput(true);
                connection.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                connection.setFixedLengthStreamingMode(payload.length);
                try (OutputStream stream = connection.getOutputStream()) {
                    stream.write(payload);
                }
            }
            int code = connection.getResponseCode();
            String text = read(code >= 400 ? connection.getErrorStream() : connection.getInputStream());
            if (code < 200 || code >= 300) {
                throw new IOException("HTTP " + code + (text.isEmpty() ? "" : ": " + shortText(text)));
            }
            if (text.isEmpty()) {
                return new JSONObject();
            }
            return new JSONObject(text);
        } catch (IOException exc) {
            throw exc;
        } catch (Exception exc) {
            throw new IOException(exc.getClass().getSimpleName()
                    + (exc.getMessage() == null ? "" : ": " + exc.getMessage()));
        } finally {
            if (connection != null) {
                connection.disconnect();
            }
        }
    }

    public static String getPage(String url, int timeoutMs) throws IOException {
        HttpURLConnection connection = null;
        try {
            connection = (HttpURLConnection) new URL(url).openConnection();
            connection.setRequestMethod("GET");
            connection.setConnectTimeout(Math.min(timeoutMs, 15_000));
            connection.setReadTimeout(timeoutMs);
            connection.setInstanceFollowRedirects(true);
            connection.setRequestProperty("Accept",
                    "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8");
            connection.setRequestProperty("Accept-Language", "ru-RU,ru;q=0.9,en;q=0.6");
            connection.setRequestProperty("User-Agent",
                    "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 "
                            + "(KHTML, like Gecko) Chrome/126.0 Mobile Safari/537.36 "
                            + "ChooseProviders/2");
            int code = connection.getResponseCode();
            String text = read(code >= 400 ? connection.getErrorStream() : connection.getInputStream());
            if (code < 200 || code >= 300) {
                throw new IOException("HTTP " + code + (text.isEmpty() ? "" : ": " + shortText(text)));
            }
            return text;
        } catch (IOException exc) {
            throw exc;
        } catch (Exception exc) {
            throw new IOException(exc.getClass().getSimpleName()
                    + (exc.getMessage() == null ? "" : ": " + exc.getMessage()));
        } finally {
            if (connection != null) {
                connection.disconnect();
            }
        }
    }

    private static String read(InputStream stream) throws IOException {
        if (stream == null) {
            return "";
        }
        StringBuilder text = new StringBuilder();
        try (BufferedReader reader = new BufferedReader(
                new InputStreamReader(stream, StandardCharsets.UTF_8))) {
            String line;
            while ((line = reader.readLine()) != null) {
                text.append(line).append('\n');
            }
        }
        return text.toString();
    }

    private static String shortText(String value) {
        String clean = value.replace('\n', ' ').trim();
        return clean.length() > 160 ? clean.substring(0, 160) + "…" : clean;
    }

    // ------------------------------------------------------------------ сеть телефона

    public static boolean hasNetwork(Context context) {
        ConnectivityManager manager =
                (ConnectivityManager) context.getSystemService(Context.CONNECTIVITY_SERVICE);
        if (manager == null) {
            return false;
        }
        Network network = manager.getActiveNetwork();
        if (network == null) {
            return false;
        }
        NetworkCapabilities caps = manager.getNetworkCapabilities(network);
        return caps != null && caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET);
    }

    public static boolean vpnActive(Context context) {
        ConnectivityManager manager =
                (ConnectivityManager) context.getSystemService(Context.CONNECTIVITY_SERVICE);
        if (manager == null) {
            return false;
        }
        for (Network network : manager.getAllNetworks()) {
            NetworkCapabilities caps = manager.getNetworkCapabilities(network);
            if (caps != null && caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) {
                return true;
            }
        }
        return false;
    }

    public static String connectionLabel(Context context) {
        ConnectivityManager manager =
                (ConnectivityManager) context.getSystemService(Context.CONNECTIVITY_SERVICE);
        if (manager == null) {
            return "нет сети";
        }
        Network network = manager.getActiveNetwork();
        if (network == null) {
            return "нет сети";
        }
        NetworkCapabilities caps = manager.getNetworkCapabilities(network);
        if (caps == null || !caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)) {
            return vpnActive(context) ? "VPN без выхода" : "нет сети";
        }
        if (caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) {
            return "VPN";
        }
        if (caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)) {
            return "Wi-Fi";
        }
        if (caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR)) {
            return "моб. сеть";
        }
        if (caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)) {
            return "Ethernet";
        }
        return "интернет";
    }

    /** IPv4-адреса телефона с пометкой, откуда они (Tailscale/VPN, Wi-Fi, другое). */
    public static List<String[]> addresses() {
        List<String[]> out = new ArrayList<>();
        try {
            for (NetworkInterface nic : Collections.list(NetworkInterface.getNetworkInterfaces())) {
                if (!nic.isUp() || nic.isLoopback()) {
                    continue;
                }
                for (InetAddress address : Collections.list(nic.getInetAddresses())) {
                    if (!(address instanceof Inet4Address) || address.isLoopbackAddress()) {
                        continue;
                    }
                    String ip = address.getHostAddress();
                    out.add(new String[]{ip, addressLabel(ip)});
                }
            }
        } catch (Exception ignored) {
            // нет доступа к интерфейсам — покажем пусто
        }
        out.sort((first, second) -> first[1].compareTo(second[1]));
        return out;
    }

    private static String addressLabel(String ip) {
        String[] parts = ip.split("\\.");
        try {
            int second = Integer.parseInt(parts[1]);
            if (parts[0].equals("100") && second >= 64 && second <= 127) {
                return "Tailscale/VPN";
            }
            if (parts[0].equals("10") || (parts[0].equals("192") && second == 168)
                    || (parts[0].equals("172") && second >= 16 && second <= 31)) {
                return "локальная сеть";
            }
        } catch (Exception ignored) {
            // нестандартный адрес
        }
        return "сеть";
    }

    public static String primaryAddress(Context context) {
        List<String[]> addresses = addresses();
        for (String[] item : addresses) {
            if ("Tailscale/VPN".equals(item[1])) {
                return item[0];
            }
        }
        for (String[] item : addresses) {
            if ("локальная сеть".equals(item[1])) {
                return item[0];
            }
        }
        return addresses.isEmpty() ? "" : addresses.get(0)[0];
    }
}
