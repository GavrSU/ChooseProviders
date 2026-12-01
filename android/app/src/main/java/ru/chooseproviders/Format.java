package ru.chooseproviders;

import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;

/** Форматирование чисел и времени так же, как в десктопной версии. */
public final class Format {
    private Format() {
    }

    public static String num(double value, int digits) {
        String text = String.format(Locale.US, "%." + digits + "f", value);
        return text.replace(',', ' ').replace('.', ',');
    }

    public static String money(double value) {
        return num(value, 2) + " ₽";
    }

    public static String perMillion(double value) {
        return num(value, 2) + " ₽/M";
    }

    public static String tokens(long value) {
        return String.format(Locale.US, "%,d", value).replace(',', ' ');
    }

    /** «1M», «393K», «316 000» → число; null, если не разобрать. */
    public static Integer parseSize(String text) {
        if (text == null) {
            return null;
        }
        String cleaned = text.trim().toLowerCase(Locale.ROOT)
                .replace(" ", "").replace("\u00a0", "").replace(",", ".");
        if (cleaned.isEmpty()) {
            return null;
        }
        double factor = 1;
        char last = cleaned.charAt(cleaned.length() - 1);
        if (last == 'k' || last == 'm' || last == 'g') {
            cleaned = cleaned.substring(0, cleaned.length() - 1);
            factor = last == 'k' ? 1_000 : last == 'm' ? 1_000_000 : 1_000_000_000;
        }
        try {
            double value = Double.parseDouble(cleaned) * factor;
            return value <= 0 ? null : (int) Math.round(value);
        } catch (NumberFormatException exc) {
            return null;
        }
    }

    public static String age(long moment) {
        if (moment <= 0) {
            return "никогда";
        }
        long seconds = Math.max(0, (System.currentTimeMillis() - moment) / 1000);
        if (seconds < 60) {
            return seconds + " с назад";
        }
        long minutes = seconds / 60;
        if (minutes < 60) {
            return minutes + " мин назад";
        }
        long hours = minutes / 60;
        if (hours < 48) {
            return hours + " ч назад";
        }
        return (hours / 24) + " дн назад";
    }

    public static String agoOr(long moment, String fallback) {
        return moment > 0 ? age(moment) : fallback;
    }

    /** «через 8 мин» — сколько осталось до момента. */
    public static String until(long moment) {
        if (moment <= 0) {
            return "неизвестно";
        }
        long seconds = (moment - System.currentTimeMillis()) / 1000;
        if (seconds <= 30) {
            return "сейчас";
        }
        if (seconds < 60) {
            return "через " + seconds + " с";
        }
        long minutes = seconds / 60;
        if (minutes < 60) {
            return "через " + minutes + " мин";
        }
        long hours = minutes / 60;
        return hours < 24 ? "через " + hours + " ч" : "через " + (hours / 24) + " дн";
    }

    public static String time(long moment) {
        if (moment <= 0) {
            return "—";
        }
        return new SimpleDateFormat("HH:mm", Locale.getDefault()).format(new Date(moment));
    }

    public static String interval(int seconds) {
        if (seconds < 60) {
            return seconds + " с";
        }
        if (seconds < 3600) {
            return (seconds / 60) + " мин";
        }
        return (seconds / 3600) + " ч";
    }

    public static String cost(double rub) {
        return rub >= 100 ? num(rub, 0) + " ₽" : num(rub, 2) + " ₽";
    }

    /** 316000 → «316K», 1024 → «1K», 1000000 → «1M». */
    public static String compact(int value) {
        if (value >= 1_000_000) {
            double millions = value / 1_000_000.0;
            return (millions == Math.rint(millions) ? String.valueOf((int) millions)
                    : num(millions, 1)) + "M";
        }
        if (value >= 1_000) {
            double thousands = value / 1_000.0;
            return (thousands == Math.rint(thousands) ? String.valueOf((int) thousands)
                    : num(thousands, 0)) + "K";
        }
        return String.valueOf(value);
    }
}
