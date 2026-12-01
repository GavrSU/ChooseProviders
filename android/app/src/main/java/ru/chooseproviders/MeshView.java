package ru.chooseproviders;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.DashPathEffect;
import android.graphics.Paint;
import android.graphics.RectF;
import android.text.TextPaint;
import android.text.TextUtils;
import android.util.AttributeSet;
import android.view.MotionEvent;
import android.view.View;

import java.util.ArrayList;
import java.util.List;

/** Схема mesh-сети: телефон в центре, устройства вокруг, линии — каналы связи. */
public final class MeshView extends View {
    public interface OnNodeClick {
        void onNode(Peer peer);
    }

    private final List<Peer> peers = new ArrayList<>();
    private final List<Float> nodeX = new ArrayList<>();
    private final List<Float> nodeY = new ArrayList<>();
    private final List<String> nodeIds = new ArrayList<>();

    private String selfName = "";
    private String selectedId = "";
    private boolean syncing;
    private OnNodeClick listener;

    private final Paint linePaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint dashPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint ringPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint fillPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint strokePaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint selfPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint dotPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint accentPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final TextPaint textPaint = new TextPaint(Paint.ANTI_ALIAS_FLAG);
    private final TextPaint smallPaint = new TextPaint(Paint.ANTI_ALIAS_FLAG);
    private final TextPaint selfTextPaint = new TextPaint(Paint.ANTI_ALIAS_FLAG);

    private final float density;
    private final int colorSuccess;
    private final int colorMuted;
    private final int colorLine;
    private final int colorSurface;
    private final int colorSurfaceAlt;
    private final int colorText;
    private final int colorAccent;
    private final int colorRing;

    public MeshView(Context context, AttributeSet attrs) {
        super(context, attrs);
        density = getResources().getDisplayMetrics().density;
        colorSuccess = color(R.color.success);
        colorMuted = color(R.color.text_muted);
        colorLine = color(R.color.line);
        colorSurface = color(R.color.surface);
        colorSurfaceAlt = color(R.color.surface_alt);
        colorText = color(R.color.text);
        colorAccent = color(R.color.accent);
        colorRing = color(R.color.graph_ring);

        linePaint.setStyle(Paint.Style.STROKE);
        linePaint.setStrokeCap(Paint.Cap.ROUND);
        linePaint.setStrokeWidth(dp(2.4f));

        dashPaint.setStyle(Paint.Style.STROKE);
        dashPaint.setStrokeWidth(dp(1.3f));
        dashPaint.setPathEffect(new DashPathEffect(new float[]{dp(4), dp(4)}, 0));
        dashPaint.setColor(colorLine);

        ringPaint.setStyle(Paint.Style.STROKE);
        ringPaint.setStrokeWidth(dp(1));
        ringPaint.setColor(colorRing);

        fillPaint.setStyle(Paint.Style.FILL);
        strokePaint.setStyle(Paint.Style.STROKE);

        selfPaint.setStyle(Paint.Style.FILL);
        selfPaint.setColor(colorAccent);

        dotPaint.setStyle(Paint.Style.FILL);
        dotPaint.setColor(colorSuccess);

        accentPaint.setStyle(Paint.Style.STROKE);
        accentPaint.setStrokeWidth(dp(1.6f));
        accentPaint.setColor(colorAccent);

        textPaint.setColor(colorText);
        textPaint.setTextSize(sp(11.5f));
        textPaint.setTextAlign(Paint.Align.CENTER);

        smallPaint.setColor(colorMuted);
        smallPaint.setTextSize(sp(9.5f));
        smallPaint.setTextAlign(Paint.Align.LEFT);

        selfTextPaint.setColor(Color.WHITE);
        selfTextPaint.setTextSize(sp(15));
        selfTextPaint.setTextAlign(Paint.Align.CENTER);
        selfTextPaint.setFakeBoldText(true);

        setClickable(true);
    }

    public void setData(List<Peer> items, String self, String selected, boolean isSyncing) {
        peers.clear();
        if (items != null) {
            peers.addAll(items);
        }
        selfName = self == null ? "" : self;
        selectedId = selected == null ? "" : selected;
        syncing = isSyncing;
        invalidate();
    }

    public void setOnNodeClick(OnNodeClick click) {
        listener = click;
    }

    public void setSelected(String id) {
        selectedId = id == null ? "" : id;
        invalidate();
    }

    private int color(int id) {
        return getResources().getColor(id, getContext().getTheme());
    }

    private float dp(float value) {
        return value * density;
    }

    private float sp(float value) {
        return value * getResources().getDisplayMetrics().scaledDensity;
    }

    @Override
    protected void onDraw(Canvas canvas) {
        super.onDraw(canvas);
        int width = getWidth();
        int height = getHeight();
        if (width == 0 || height == 0) {
            return;
        }

        float cx = width / 2f;
        float cy = height * 0.47f;
        float radiusX = Math.min(width * 0.34f, dp(210));
        float radiusY = Math.min(height * 0.31f, dp(86));

        // «Этот телефон» — подпись в углу, чтобы не спорить с линиями
        canvas.drawText("Этот телефон", dp(10), dp(16), smallPaint);

        ringPaint.setColor(colorRing);
        canvas.drawCircle(cx, cy, dp(52), ringPaint);
        ringPaint.setColor(adjustAlpha(colorRing, 0.55f));
        canvas.drawCircle(cx, cy, dp(88), ringPaint);

        nodeX.clear();
        nodeY.clear();
        nodeIds.clear();

        int count = peers.size();
        float selfRadius = dp(26);
        float peerRadius = dp(17);
        for (int index = 0; index < count; index++) {
            Peer peer = peers.get(index);
            double angle = -Math.PI / 2 + (2 * Math.PI * index / Math.max(1, count));
            float x = cx + (float) Math.cos(angle) * radiusX;
            float y = cy + (float) Math.sin(angle) * radiusY;
            nodeX.add(x);
            nodeY.add(y);
            nodeIds.add(peer.id);

            float dx = x - cx;
            float dy = y - cy;
            float distance = (float) Math.hypot(dx, dy);
            float ux = distance == 0 ? 0 : dx / distance;
            float uy = distance == 0 ? 0 : dy / distance;
            float startX = cx + ux * selfRadius;
            float startY = cy + uy * selfRadius;
            float endX = x - ux * peerRadius;
            float endY = y - uy * peerRadius;

            if (peer.online) {
                int link = peer.cloud ? adjustAlpha(colorAccent, 0.9f) : adjustAlpha(colorSuccess, 0.85f);
                linePaint.setColor(link);
                canvas.drawLine(startX, startY, endX, endY, linePaint);
                if (syncing) {
                    float phase = (System.currentTimeMillis() % 1700) / 1700f;
                    float px = startX + (endX - startX) * phase;
                    float py = startY + (endY - startY) * phase;
                    dotPaint.setColor(peer.cloud ? colorAccent : colorSuccess);
                    canvas.drawCircle(px, py, dp(2.6f), dotPaint);
                }
            } else {
                dashPaint.setColor(adjustAlpha(colorLine, 0.95f));
                canvas.drawLine(startX, startY, endX, endY, dashPaint);
            }

            // узел: облачные узлы — акцентным цветом
            int nodeColor = peer.cloud ? colorAccent : (peer.online ? colorSuccess : colorMuted);
            fillPaint.setColor(peer.online ? adjustAlpha(nodeColor, 0.16f) : colorSurfaceAlt);
            canvas.drawCircle(x, y, peerRadius, fillPaint);
            strokePaint.setStrokeWidth(dp(peer.online ? 2.4f : 1.8f));
            strokePaint.setColor(nodeColor);
            canvas.drawCircle(x, y, peerRadius, strokePaint);

            textPaint.setColor(nodeColor);
            textPaint.setFakeBoldText(peer.online);
            String initial = peer.label().isEmpty()
                    ? "?" : peer.label().substring(0, 1).toUpperCase();
            canvas.drawText(initial, x, y - (textPaint.ascent() + textPaint.descent()) / 2,
                    textPaint);
            textPaint.setFakeBoldText(false);

            String label = TextUtils.ellipsize(peer.label(), new TextPaint(textPaint),
                    dp(82), TextUtils.TruncateAt.END).toString();
            textPaint.setColor(colorMuted);
            canvas.drawText(label, x, y + peerRadius + dp(15), textPaint);

            if (peer.id.equals(selectedId)) {
                canvas.drawCircle(x, y, peerRadius + dp(6), accentPaint);
            }
        }

        // свой узел поверх линий
        selfPaint.setColor(colorAccent);
        canvas.drawCircle(cx, cy, selfRadius, selfPaint);
        selfPaint.setColor(adjustAlpha(Color.WHITE, 0.18f));
        canvas.drawCircle(cx - dp(6), cy - dp(7), dp(9), selfPaint);
        selfTextPaint.setColor(Color.WHITE);
        canvas.drawText("Я", cx, cy - (selfTextPaint.ascent() + selfTextPaint.descent()) / 2,
                selfTextPaint);

        String selfLabel = TextUtils.ellipsize(selfName, new TextPaint(textPaint),
                width * 0.7f, TextUtils.TruncateAt.END).toString();
        textPaint.setColor(colorMuted);
        canvas.drawText(selfLabel, cx, cy + selfRadius + dp(16), textPaint);

        if (count == 0) {
            textPaint.setColor(colorMuted);
            canvas.drawText("Добавьте устройства", cx, cy + selfRadius + dp(42), textPaint);
        }

        boolean anyOnline = false;
        for (Peer peer : peers) {
            anyOnline |= peer.online;
        }
        if (isShown() && (anyOnline || syncing)) {
            postInvalidateDelayed(150);
        }
    }

    @Override
    public boolean onTouchEvent(MotionEvent event) {
        if (event.getAction() == MotionEvent.ACTION_UP) {
            float best = dp(34);
            int found = -1;
            for (int index = 0; index < nodeX.size(); index++) {
                float distance = (float) Math.hypot(event.getX() - nodeX.get(index),
                        event.getY() - nodeY.get(index));
                if (distance < best) {
                    best = distance;
                    found = index;
                }
            }
            if (found >= 0 && listener != null) {
                String id = nodeIds.get(found);
                Peer peer = null;
                for (Peer item : peers) {
                    if (item.id.equals(id)) {
                        peer = item;
                    }
                }
                if (peer != null) {
                    selectedId = peer.id;
                    invalidate();
                    listener.onNode(peer);
                }
                return true;
            }
            if (listener != null) {
                listener.onNode(null);
                return true;
            }
        }
        return super.onTouchEvent(event);
    }

    @Override
    public boolean performClick() {
        super.performClick();
        return true;
    }

    private static int adjustAlpha(int color, float factor) {
        int alpha = Math.round(Color.alpha(color) * factor);
        return Color.argb(alpha, Color.red(color), Color.green(color), Color.blue(color));
    }
}
