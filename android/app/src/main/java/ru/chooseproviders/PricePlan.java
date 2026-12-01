package ru.chooseproviders;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Instant;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

/**
 * Общий план проверки цен: те же формулы, что на десктопе, поэтому телефон и
 * компьютер выбирают один и тот же узел и одно и то же время.
 */
public final class PricePlan {
    public static final int MIN_INTERVAL = 10 * 60;
    public static final int MAX_INTERVAL = 20 * 60;
    public static final int LATE_AFTER = 90;
    public static final int GRACE_AFTER = 60;
    public static final int HORIZON = 40 * 60;

    private static final DateTimeFormatter SEED_FORMAT =
            DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss.SSSSSS").withZone(ZoneOffset.UTC);

    private PricePlan() {
    }

    /** Один и тот же ключ для одного момента, как schedule.seed_key на ПК. */
    public static String seedKey(String value) {
        long ms = SnapshotCache.parseTime(value);
        if (ms <= 0) {
            return value == null ? "" : value.trim().toLowerCase(Locale.ROOT);
        }
        return SEED_FORMAT.format(Instant.ofEpochMilli(ms));
    }

    public static String roomFor(String token) {
        return sha256("chooseproviders-cloud-v1:" + token).substring(0, 32);
    }

    public static int intervalFor(String room, String seed) {
        int span = MAX_INTERVAL - MIN_INTERVAL;
        String digest = sha256(room + ":interval:" + seed);
        return MIN_INTERVAL + (int) (Long.parseLong(digest.substring(0, 8), 16) % (span + 1));
    }

    public static String priority(String room, String seed, String name) {
        return sha256(room + ":next:" + seed + ":"
                + name.trim().toLowerCase(Locale.ROOT));
    }

    public static String top(String room, String seed, List<String> names) {
        String best = null;
        String bestPriority = "";
        for (String name : names) {
            if (name == null || name.trim().isEmpty()) {
                continue;
            }
            String value = priority(room, seed, name);
            if (best == null || value.compareTo(bestPriority) > 0) {
                best = name;
                bestPriority = value;
            }
        }
        return best;
    }

    /** Когда проверять цены после последней проверки; не в прошлом. */
    public static long nextAt(long checkMs, String room, String seed, long nowMs) {
        long planned = checkMs + intervalFor(room, seed) * 1000L;
        if (planned <= nowMs) {
            planned = nowMs + 30_000L;
        }
        return Math.min(planned, nowMs + MAX_INTERVAL * 1000L);
    }

    public static List<String> minus(List<String> names, String excluded) {
        List<String> out = new ArrayList<>();
        for (String name : names) {
            if (name != null && !name.equalsIgnoreCase(excluded)) {
                out.add(name);
            }
        }
        return out;
    }

    private static String sha256(String value) {
        try {
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            byte[] bytes = digest.digest(value.getBytes(StandardCharsets.UTF_8));
            StringBuilder out = new StringBuilder();
            for (byte item : bytes) {
                out.append(String.format("%02x", item));
            }
            return out.toString();
        } catch (Exception exc) {
            return "0" + value.hashCode();
        }
    }
}
