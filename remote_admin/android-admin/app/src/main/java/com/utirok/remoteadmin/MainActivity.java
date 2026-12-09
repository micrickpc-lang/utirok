package com.utirok.remoteadmin;

import android.app.Activity;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.TextView;
import org.json.JSONObject;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public class MainActivity extends Activity {
    private final ExecutorService executor = Executors.newSingleThreadExecutor();
    private final Handler main = new Handler(Looper.getMainLooper());
    private EditText urlInput, tokenInput;
    private TextView statusText, metricsText;

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        setContentView(R.layout.activity_main);
        urlInput = findViewById(R.id.urlInput); tokenInput = findViewById(R.id.tokenInput);
        statusText = findViewById(R.id.statusText); metricsText = findViewById(R.id.metricsText);
        getPreferences(MODE_PRIVATE).edit();
        urlInput.setText(getPreferences(0).getString("url", ""));
        tokenInput.setText(getPreferences(0).getString("token", ""));
        findViewById(R.id.saveButton).setOnClickListener(v -> saveAndRefresh());
        findViewById(R.id.refreshButton).setOnClickListener(v -> refresh());
        findViewById(R.id.startBot).setOnClickListener(v -> command("/api/v1/bot/start"));
        findViewById(R.id.stopBot).setOnClickListener(v -> command("/api/v1/bot/stop"));
        findViewById(R.id.startModel).setOnClickListener(v -> command("/api/v1/model/start"));
        findViewById(R.id.stopModel).setOnClickListener(v -> command("/api/v1/model/stop"));
    }

    private void saveAndRefresh() {
        getPreferences(0).edit().putString("url", baseUrl()).putString("token", tokenInput.getText().toString().trim()).apply();
        refresh();
    }

    private String baseUrl() { return urlInput.getText().toString().trim().replaceAll("/+$", ""); }

    private void refresh() { request("GET", "/api/v1/status"); }

    private void command(String path) { request("POST", path); }

    private void request(String method, String path) {
        final String base = baseUrl(); final String token = tokenInput.getText().toString().trim();
        if (base.isEmpty() || token.isEmpty()) { statusText.setText("Укажите HTTPS URL и токен"); return; }
        statusText.setText("Подключение…");
        executor.execute(() -> {
            try {
                HttpURLConnection c = (HttpURLConnection) new URL(base + path).openConnection();
                c.setRequestMethod(method); c.setConnectTimeout(8000); c.setReadTimeout(8000);
                c.setRequestProperty("Authorization", "Bearer " + token);
                if (method.equals("POST")) { c.setDoOutput(true); try (OutputStream out = c.getOutputStream()) { out.write(new byte[0]); } }
                int code = c.getResponseCode();
                BufferedReader reader = new BufferedReader(new InputStreamReader(code >= 400 ? c.getErrorStream() : c.getInputStream()));
                StringBuilder body = new StringBuilder(); String line; while ((line = reader.readLine()) != null) body.append(line);
                JSONObject json = new JSONObject(body.toString());
                main.post(() -> update(code, json));
            } catch (Exception e) { main.post(() -> statusText.setText("Ошибка подключения: " + e.getMessage())); }
        });
    }

    private void update(int code, JSONObject json) {
        if (code == 401) { statusText.setText("Неверный токен"); return; }
        if (json.optBoolean("ok", false)) {
            statusText.setText("Подключено к компьютеру");
            JSONObject metrics = json.optJSONObject("metrics");
            if (metrics != null) metricsText.setText("Бот: " + (json.optBoolean("bot") ? "запущен" : "остановлен") + "\nИИ: " + (json.optBoolean("model") ? "активна" : "остановлена") + "\nПользователи: " + metrics.optInt("users") + "  ·  Удаления за 24 часа: " + metrics.optInt("deleted24h") + "  ·  Чаты: " + metrics.optInt("chats"));
        } else statusText.setText(json.optString("message", "Команда выполнена"));
    }

    @Override protected void onDestroy() { executor.shutdownNow(); super.onDestroy(); }
}
