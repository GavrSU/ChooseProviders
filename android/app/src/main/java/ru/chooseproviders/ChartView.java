package ru.chooseproviders;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.DashPathEffect;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.RectF;
import android.view.MotionEvent;
import android.view.View;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

/** Многолинейный график с наведением пальцем. */
public final class ChartView extends View {
    public static final class Series {
        public final String name;
        public final int color;
        public final List<float[]> points;

        public Series(String name, int color, List<float[]> points) {
            this.name = name;
            this.color = color;
            this.points = points;
        }
    }

    private static final int[] COLORS = {
            Color.parseColor("#2D67F6"),
            Color.parseColor("#E08A00"),
            Color.parseColor("#168F4C"),
            Color.parseColor("#8E5CF7"),
            Color.parseColor("#C43D3D"),
            Color.parseColor("#008C9E"),
            Color.parseColor("#A37A00"),
            Color.parseColor("#687184"),
    };

    private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint textPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Path path = new Path();
    private final RectF plot = new RectF();
    private List<Series> series = new ArrayList<>();
    private String title = "";
    private String xLabel = "Контекст, токены";
    private String yLabel = "₽";
    private double xMin = 0;
    private double xMax = 1_000_000;
    private double markX = -1;
    private Double hoverX;
    private boolean dragging;

    public ChartView(Context context) {
        super(context);
        setFocusable(true);
        setClickable(true);
        textPaint.setTypeface(android.graphics.Typeface.DEFAULT);
    }

    public static int colorAt(int index) {
        return COLORS[Math.floorMod(index, COLORS.length)];
    }

    public void setData(List<Series> series, String title, String xLabel,
                        String yLabel, double xMin, double xMax) {
        setData(series, title, xLabel, yLabel, xMin, xMax, -1);
    }

    public void setData(List<Series> series, String title, String xLabel,
                        String yLabel, double xMin, double xMax, double markX) {
        this.series = series == null ? new ArrayList<>() : new ArrayList<>(series);
        this.title = title == null ? "" : title;
        this.xLabel = xLabel == null ? "" : xLabel;
        this.yLabel = yLabel == null ? "" : yLabel;
        this.xMin = xMin;
        this.xMax = Math.max(xMin + 1, xMax);
        this.markX = markX;
        this.hoverX = null;
        invalidate();
    }

    public void clear() {
        series = new ArrayList<>();
        hoverX = null;
        invalidate();
    }

    @Override
    protected void onDraw(Canvas canvas) {
        super.onDraw(canvas);
        int width = getWidth();
        int height = getHeight();
        canvas.drawColor(getContext().getColor(R.color.surface));

        int left = (int) dp(62);
        int right = width - (int) dp(12);
        int top = (int) dp(46);
        int bottom = height - (int) dp(46);
        plot.set(left, top, right, bottom);
        if (plot.width() < dp(20) || plot.height() < dp(20)) {
            return;
        }

        int textColor = getContext().getColor(R.color.text);
        int muted = getContext().getColor(R.color.text_muted);
        int lineColor = getContext().getColor(R.color.line);

        textPaint.setColor(textColor);
        textPaint.setTextSize(sp(9));
        textPaint.setTextAlign(Paint.Align.LEFT);

        if (series.isEmpty()) {
            textPaint.setTextAlign(Paint.Align.CENTER);
            textPaint.setTextSize(sp(12));
            canvas.drawText("Нет данных для графика", width / 2f, height / 2f, textPaint);
            return;
        }

        double low = 0;
        double high = 1;
        boolean first = true;
        for (Series item : series) {
            for (float[] point : item.points) {
                double value = point[1];
                if (Double.isNaN(value) || Double.isInfinite(value)) {
                    continue;
                }
                if (first) {
                    low = high = value;
                    first = false;
                } else {
                    low = Math.min(low, value);
                    high = Math.max(high, value);
                }
            }
        }
        if (first) {
            low = 0;
            high = 1;
        }
        if (high - low < 1e-9) {
            high = low + Math.max(1, Math.abs(low) * 0.1);
            low = Math.max(0, low - Math.max(1, Math.abs(low) * 0.1));
        }
        double pad = (high - low) * 0.10;
        low = Math.max(0, low - pad);
        high += pad;

        paint.setStrokeWidth(dp(0.7f));
        paint.setStyle(Paint.Style.STROKE);
        paint.setColor(lineColor);
        for (int index = 0; index <= 4; index++) {
            float y = (float) (plot.bottom - plot.height() * index / 4.0);
            canvas.drawLine(plot.left, y, plot.right, y, paint);
            textPaint.setColor(muted);
            textPaint.setTextAlign(Paint.Align.RIGHT);
            canvas.drawText(fmtValue(low + (high - low) * index / 4.0),
                    plot.left - dp(5), y + dp(3), textPaint);
        }
        for (int index = 0; index <= 4; index++) {
            float x = (float) (plot.left + plot.width() * index / 4.0);
            canvas.drawLine(x, plot.top, x, plot.bottom, paint);
            textPaint.setColor(muted);
            textPaint.setTextAlign(Paint.Align.CENTER);
            canvas.drawText(fmtCompact(xMin + (xMax - xMin) * index / 4.0),
                    x, plot.bottom + dp(15), textPaint);
        }
        textPaint.setTextAlign(Paint.Align.CENTER);
        canvas.drawText(xLabel, plot.centerX(), plot.bottom + dp(31), textPaint);

        paint.setColor(textColor);
        paint.setStrokeWidth(dp(1.2f));
        paint.setStyle(Paint.Style.FILL);
        textPaint.setColor(textColor);
        textPaint.setTextAlign(Paint.Align.LEFT);
        textPaint.setTextSize(sp(11));
        textPaint.setFakeBoldText(true);
        canvas.drawText(title, plot.left, dp(16), textPaint);
        textPaint.setFakeBoldText(false);

        float legendX = plot.left;
        textPaint.setTextSize(sp(9));
        for (Series item : series) {
            paint.setColor(item.color);
            paint.setStrokeWidth(dp(2));
            paint.setStyle(Paint.Style.STROKE);
            canvas.drawLine(legendX, dp(31), legendX + dp(14), dp(31), paint);
            textPaint.setColor(muted);
            canvas.drawText(item.name, legendX + dp(18), dp(34), textPaint);
            legendX += dp(26) + textPaint.measureText(item.name);
        }

        if (markX >= xMin && markX <= xMax) {
            float marker = (float) (plot.left + plot.width() * (markX - xMin) / (xMax - xMin));
            paint.setColor(muted);
            paint.setStrokeWidth(dp(0.8f));
            paint.setStyle(Paint.Style.STROKE);
            paint.setPathEffect(new DashPathEffect(new float[]{dp(5), dp(4)}, 0));
            canvas.drawLine(marker, plot.top, marker, plot.bottom, paint);
            paint.setPathEffect(null);

            // Подпись лимита — внутри области графика, чтобы не наезжать на ось X.
            String label = "конфиг " + fmtCompact(markX);
            textPaint.setColor(muted);
            textPaint.setTextAlign(Paint.Align.LEFT);
            float textWidth = textPaint.measureText(label);
            float boxWidth = textWidth + dp(10);
            float boxX = marker - boxWidth / 2;
            boxX = Math.max(plot.left + dp(2), Math.min(boxX, plot.right - boxWidth - dp(2)));
            float boxY = plot.top + dp(4);
            paint.setStyle(Paint.Style.FILL);
            paint.setColor(getContext().getColor(R.color.surface));
            canvas.drawRoundRect(new RectF(boxX, boxY, boxX + boxWidth, boxY + dp(15)),
                    dp(4), dp(4), paint);
            canvas.drawText(label, boxX + dp(5), boxY + dp(12), textPaint);
            paint.setStyle(Paint.Style.STROKE);
        }

        for (Series item : series) {
            if (item.points.size() < 2) {
                continue;
            }
            path.reset();
            boolean started = false;
            for (float[] point : item.points) {
                if (point[0] < xMin || point[0] > xMax) {
                    continue;
                }
                float x = (float) (plot.left + plot.width() * (point[0] - xMin) / (xMax - xMin));
                float y = (float) (plot.bottom - plot.height() * (point[1] - low) / (high - low));
                if (!started) {
                    path.moveTo(x, y);
                    started = true;
                } else {
                    path.lineTo(x, y);
                }
            }
            paint.setColor(item.color);
            paint.setStrokeWidth(dp(2));
            paint.setStyle(Paint.Style.STROKE);
            canvas.drawPath(path, paint);
        }

        if (hoverX != null) {
            drawHover(canvas, low, high, textColor, muted);
        }
    }

    private void drawHover(Canvas canvas, double low, double high,
                           int textColor, int muted) {
        double xValue = Math.max(xMin, Math.min(xMax, hoverX));
        float x = (float) (plot.left + plot.width() * (xValue - xMin) / (xMax - xMin));
        paint.setColor(muted);
        paint.setStrokeWidth(dp(0.8f));
        paint.setStyle(Paint.Style.STROKE);
        paint.setPathEffect(new DashPathEffect(new float[]{dp(5), dp(4)}, 0));
        canvas.drawLine(x, plot.top, x, plot.bottom, paint);

        List<String> lines = new ArrayList<>();
        lines.add("Контекст: " + fmtValue(xValue) + " токенов");
        boolean horizontal = false;
        for (Series item : series) {
            float[] nearest = null;
            for (float[] point : item.points) {
                if (nearest == null || Math.abs(point[0] - xValue) < Math.abs(nearest[0] - xValue)) {
                    nearest = point;
                }
            }
            if (nearest == null || Math.abs(nearest[0] - xValue) > (xMax - xMin) * 0.02) {
                continue;
            }
            float y = (float) (plot.bottom - plot.height() * (nearest[1] - low) / (high - low));
            if (!horizontal) {
                canvas.drawLine(plot.left, y, plot.right, y, paint);
                horizontal = true;
            }
            paint.setStyle(Paint.Style.FILL);
            paint.setColor(item.color);
            canvas.drawCircle(x, y, dp(3.5f), paint);
            paint.setStyle(Paint.Style.STROKE);
            lines.add(item.name + ": " + fmtValue(nearest[1]) + " " + yLabel);
        }
        paint.setPathEffect(null);
        if (lines.size() <= 1) {
            return;
        }

        textPaint.setTextSize(sp(9));
        textPaint.setColor(textColor);
        float boxWidth = 0;
        for (String text : lines) {
            boxWidth = Math.max(boxWidth, textPaint.measureText(text));
        }
        float boxHeight = dp(14) * lines.size() + dp(10);
        float boxX = x + dp(10);
        if (boxX + boxWidth + dp(16) > plot.right) {
            boxX = x - boxWidth - dp(26);
        }
        float boxY = plot.top + dp(8);
        paint.setStyle(Paint.Style.FILL);
        paint.setColor(getContext().getColor(R.color.surface));
        paint.setStrokeWidth(dp(1));
        canvas.drawRoundRect(new RectF(boxX, boxY, boxX + boxWidth + dp(16),
                boxY + boxHeight), dp(6), dp(6), paint);
        paint.setStyle(Paint.Style.STROKE);
        paint.setColor(getContext().getColor(R.color.line));
        canvas.drawRoundRect(new RectF(boxX, boxY, boxX + boxWidth + dp(16),
                boxY + boxHeight), dp(6), dp(6), paint);
        textPaint.setColor(textColor);
        textPaint.setTextAlign(Paint.Align.LEFT);
        for (int index = 0; index < lines.size(); index++) {
            canvas.drawText(lines.get(index), boxX + dp(8),
                    boxY + dp(13) + dp(14) * index, textPaint);
        }
    }

    @Override
    public boolean onTouchEvent(MotionEvent event) {
        switch (event.getActionMasked()) {
            case MotionEvent.ACTION_DOWN:
            case MotionEvent.ACTION_MOVE:
                if (plot.width() > 0 && event.getX() >= plot.left && event.getX() <= plot.right) {
                    double fraction = (event.getX() - plot.left) / plot.width();
                    hoverX = xMin + fraction * (xMax - xMin);
                    dragging = true;
                    invalidate();
                    return true;
                }
                break;
            case MotionEvent.ACTION_UP:
            case MotionEvent.ACTION_CANCEL:
                if (dragging) {
                    dragging = false;
                    performClick();
                    return true;
                }
                break;
            default:
                break;
        }
        return super.onTouchEvent(event);
    }

    @Override
    public boolean performClick() {
        super.performClick();
        return true;
    }

    private float dp(float value) {
        return value * getResources().getDisplayMetrics().density;
    }

    private float sp(float value) {
        return value * getResources().getDisplayMetrics().scaledDensity;
    }

    private static String fmtCompact(double value) {
        if (value >= 1_000_000) {
            return trim(value / 1_000_000.0) + "M";
        }
        if (value >= 1_000) {
            return Math.round(value / 1_000.0) + "K";
        }
        return String.valueOf(Math.round(value));
    }

    private static String fmtValue(double value) {
        if (Math.abs(value) >= 100) {
            return String.format(Locale.US, "%,.0f", value).replace(',', ' ');
        }
        return String.format(Locale.US, "%.2f", value).replace('.', ',');
    }

    private static String trim(double value) {
        String text = String.format(Locale.US, "%.1f", value);
        return text.endsWith(".0") ? text.substring(0, text.length() - 2) : text;
    }
}
