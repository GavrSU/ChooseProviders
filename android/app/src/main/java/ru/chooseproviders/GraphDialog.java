package ru.chooseproviders;

import android.app.Dialog;
import android.content.Context;
import android.graphics.Color;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.widget.AdapterView;
import android.widget.ArrayAdapter;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.Spinner;
import android.widget.TextView;

import java.util.ArrayList;
import java.util.List;

/** Сравнение провайдеров на двух графиках: 5K … 1M нового контекста. */
public final class GraphDialog extends Dialog {
    private static final int STEP = 5_000;
    private static final int TARGET = 1_000_000;

    private final List<ModelPrices> models;
    private final AppState state;
    private final LinearLayout providerBox;
    private final Spinner modelSpinner;
    private final ChartView fillChart;
    private final ChartView normalChart;
    private final List<CheckBox> checks = new ArrayList<>();
    private final List<Quote> quotes = new ArrayList<>();
    private int colorIndex;

    public GraphDialog(Context context, List<ModelPrices> models, AppState state) {
        super(context);
        this.models = models;
        this.state = state;
        requestWindowFeature(Window.FEATURE_NO_TITLE);

        LinearLayout root = new LinearLayout(context);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(dp(16), dp(14), dp(16), dp(10));
        root.setBackgroundColor(context.getColor(R.color.bg));

        TextView title = new TextView(context);
        title.setText("Графики цен");
        title.setTextSize(20);
        title.setTypeface(null, android.graphics.Typeface.BOLD);
        title.setTextColor(context.getColor(R.color.text));
        root.addView(title);

        TextView note = new TextView(context);
        note.setText("Новый контекст от 5K до 1M, шаг 5K. Нажмите на график — появится пунктир с точной ценой. Изломы — смена числа окон контекста.");
        note.setTextSize(11);
        note.setTextColor(context.getColor(R.color.text_muted));
        note.setPadding(0, dp(4), 0, dp(8));
        root.addView(note);

        modelSpinner = new Spinner(context);
        root.addView(modelSpinner, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(48)));
        List<String> modelNames = new ArrayList<>();
        for (ModelPrices model : models) {
            modelNames.add(model.title);
        }
        ArrayAdapter<String> modelAdapter = new ArrayAdapter<>(context,
                android.R.layout.simple_spinner_dropdown_item, modelNames);
        modelSpinner.setAdapter(modelAdapter);

        TextView providerCaption = new TextView(context);
        providerCaption.setText("Провайдеры для сравнения");
        providerCaption.setTextSize(11);
        providerCaption.setTextColor(context.getColor(R.color.text_muted));
        providerCaption.setPadding(0, dp(8), 0, 0);
        root.addView(providerCaption);

        ScrollView providerScroll = new ScrollView(context);
        providerScroll.setLayoutParams(new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(150)));
        providerBox = new LinearLayout(context);
        providerBox.setOrientation(LinearLayout.VERTICAL);
        providerScroll.addView(providerBox);
        root.addView(providerScroll);
        modelSpinner.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
            @Override
            public void onItemSelected(AdapterView<?> parent, View view, int position, long id) {
                rebuildProviders();
            }

            @Override
            public void onNothingSelected(AdapterView<?> parent) {
            }
        });

        Button build = new Button(context);
        build.setText("Построить график");
        build.setAllCaps(false);
        build.setOnClickListener(v -> refresh());
        root.addView(build, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(44)));

        ScrollView chartScroll = new ScrollView(context);
        LinearLayout chartBox = new LinearLayout(context);
        chartBox.setOrientation(LinearLayout.VERTICAL);
        fillChart = new ChartView(context);
        normalChart = new ChartView(context);
        chartBox.addView(fillChart, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(330)));
        chartBox.addView(normalChart, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(330)));
        chartScroll.addView(chartBox);
        root.addView(chartScroll, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        setContentView(root);
        Window window = getWindow();
        if (window != null) {
            window.setLayout(ViewGroup.LayoutParams.MATCH_PARENT,
                    ViewGroup.LayoutParams.MATCH_PARENT);
        }
        if (!models.isEmpty()) {
            rebuildProviders();
        }
        if (models.isEmpty()) {
            modelSpinner.setEnabled(false);
            build.setEnabled(false);
        }
    }

    private void rebuildProviders() {
        providerBox.removeAllViews();
        checks.clear();
        quotes.clear();
        int position = modelSpinner.getSelectedItemPosition();
        if (position < 0 || position >= models.size()) {
            return;
        }
        ModelPrices model = models.get(position);
        Estimate.Params params = state.paramsFor(model.key);
        List<Quote> valid = new ArrayList<>();
        for (Quote quote : model.quotes) {
            if (quote.input > 0 && quote.output > 0) {
                valid.add(quote);
            }
        }

        // Порядок как в остальных списках: по цене 1M нового контекста.
        int count = valid.size();
        double[] fills = new double[count];
        Integer[] order = new Integer[count];
        for (int i = 0; i < count; i++) {
            fills[i] = Estimate.of(valid.get(i), params).fillPerMillion;
            order[i] = i;
        }
        java.util.Arrays.sort(order, (a, b) -> Double.compare(fills[a], fills[b]));

        for (int i = 0; i < count; i++) {
            Quote quote = valid.get(order[i]);
            CheckBox check = new CheckBox(getContext());
            check.setText(quote.provider);
            check.setTextSize(12);
            check.setChecked(i == 0);
            providerBox.addView(check);
            checks.add(check);
            quotes.add(quote);
        }
        if (!quotes.isEmpty()) {
            refresh();
        }
    }

    private void refresh() {
        int position = modelSpinner.getSelectedItemPosition();
        if (position < 0 || position >= models.size()) {
            return;
        }
        ModelPrices model = models.get(position);
        Estimate.Params params = state.paramsFor(model.key);
        List<ChartView.Series> fillSeries = new ArrayList<>();
        List<ChartView.Series> normalSeries = new ArrayList<>();
        int index = 0;
        for (int i = 0; i < checks.size(); i++) {
            if (!checks.get(i).isChecked()) {
                continue;
            }
            Quote quote = quotes.get(i);
            List<float[]> fill = new ArrayList<>();
            List<float[]> normal = new ArrayList<>();
            for (int limit = STEP; limit <= TARGET; limit += STEP) {
                Estimate.Params limited = params.withContext(limit);
                Estimate.TargetPoint point = Estimate.target(quote, limited, TARGET);
                Estimate.Result normalEstimate = Estimate.of(quote, limited);
                fill.add(new float[]{limit, (float) point.fillPerMillion});
                normal.add(new float[]{limit, (float) normalEstimate.perMillion});
            }
            int color = ChartView.colorAt(index++);
            fillSeries.add(new ChartView.Series(quote.provider, color, fill));
            normalSeries.add(new ChartView.Series(quote.provider, color, normal));
        }
        fillChart.setData(fillSeries, "Цена 1M нового контекста от лимита контекста",
                "Лимит контекста, токены", "₽ за 1M новых",
                STEP, TARGET, params.context);
        normalChart.setData(normalSeries, "Нормальная цена от лимита контекста",
                "Лимит контекста, токены", "₽ за 1M токенов",
                STEP, TARGET, params.context);
    }

    private int dp(int value) {
        return Math.round(value * getContext().getResources().getDisplayMetrics().density);
    }
}
