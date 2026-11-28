package cn.weibao.inventory;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.webkit.JavascriptInterface;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.window.OnBackInvokedDispatcher;

import org.json.JSONObject;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.util.Collections;
import java.util.Locale;

public final class InventoryActivity extends Activity {
    private static final String ASSET_HOST = "appassets.androidplatform.net";
    private static final String START = "https://" + ASSET_HOST + "/index.html";
    private WebView browser;
    private ExportQueue exports;
    private int pickerRequest;
    private boolean restoringPicker;
    private boolean pageReady;
    private String delivering;
    private String queuedError;
    private final Runnable exportObserver = () -> runOnUiThread(this::sendExportResult);

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        pickerRequest = state == null ? 0 : state.getInt("pickerRequest", 0);
        restoringPicker = pickerRequest != 0;
        try {
            exports = AndroidExport.get(this);
            exports.attach(exportObserver, pickerRequest);
        } catch (IOException unavailable) {
            // Keep inspection available while private export storage is unavailable.
        }
        int bar = Color.rgb(20, 59, 57);
        getWindow().setStatusBarColor(bar);
        getWindow().setNavigationBarColor(bar);
        getWindow().getDecorView().setSystemUiVisibility(0);
        FrameLayout frame = new FrameLayout(this);
        frame.setBackgroundColor(bar);
        if (Build.VERSION.SDK_INT >= 35) {
            frame.setOnApplyWindowInsetsListener((view, insets) -> {
                view.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                        insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
                return insets.consumeSystemWindowInsets();
            });
        }
        browser = new WebView(this);
        WebSettings settings = browser.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        browser.setWebViewClient(new LocalPages());
        browser.setWebChromeClient(new WebChromeClient());
        browser.addJavascriptInterface(new ExportBridge(), "InventoryAndroid");
        frame.addView(browser);
        setContentView(frame);
        browser.loadUrl(START);
        if (Build.VERSION.SDK_INT >= 33) {
            getOnBackInvokedDispatcher().registerOnBackInvokedCallback(
                    OnBackInvokedDispatcher.PRIORITY_DEFAULT, this::handleBack);
        }
    }

    private static boolean local(Uri uri) {
        return "https".equals(uri.getScheme()) && ASSET_HOST.equals(uri.getEncodedAuthority());
    }

    private static String mimeType(String path) {
        switch (path.substring(path.lastIndexOf('.') + 1).toLowerCase(Locale.ROOT)) {
            case "html": return "text/html";
            case "js": return "application/javascript";
            case "css": return "text/css";
            case "json": return "application/json";
            case "svg": return "image/svg+xml";
            case "png": return "image/png";
            case "jpg": case "jpeg": return "image/jpeg";
            default: return "application/octet-stream";
        }
    }

    private final class LocalPages extends WebViewClient {
        @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            return !local(request.getUrl());
        }

        @Override public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
            Uri uri = request.getUrl();
            String path = uri.getPath();
            if (local(uri) && "GET".equals(request.getMethod()) && path != null
                    && path.matches("/[A-Za-z0-9_-]+\\.[A-Za-z0-9]+")) {
                try {
                    InputStream data = getAssets().open(path.substring(1));
                    return new WebResourceResponse(mimeType(path), "UTF-8", 200, "OK",
                            Collections.singletonMap("Cache-Control", "no-store"), data);
                } catch (IOException missing) {
                    // The missing asset receives the same local 404 as an unknown URL.
                }
            }
            return new WebResourceResponse("text/plain", "UTF-8", 404, "Not Found",
                    Collections.emptyMap(), new ByteArrayInputStream(new byte[0]));
        }

        @Override public void onPageStarted(WebView view, String url, Bitmap favicon) {
            pageReady = false;
            delivering = null;
        }
    }

    public final class ExportBridge {
        @JavascriptInterface public void appReady() {
            runOnUiThread(() -> {
                Uri uri = Uri.parse(browser.getUrl() == null ? "" : browser.getUrl());
                pageReady = local(uri) && "/index.html".equals(uri.getPath());
                if (queuedError != null && pageReady) immediateError(queuedError);
                sendExportResult();
            });
        }

        @JavascriptInterface public void exportFile(String filename, String json) {
            try {
                ExportQueue queue = exports;
                if (queue == null) throw new IOException("应用存储暂不可用，请检查存储空间后重新打开。");
                int code = queue.begin(json);
                runOnUiThread(() -> chooseDocument(code, filename));
            } catch (IOException | RuntimeException error) {
                String detail = error instanceof IOException && error.getMessage() != null
                        ? error.getMessage() : "无法准备导出文件，请检查应用存储空间。";
                runOnUiThread(() -> immediateError(detail));
            }
        }
    }

    private void chooseDocument(int code, String filename) {
        if (isFinishing() || isDestroyed()) { exports.cancel(code, false); return; }
        if (exports.requestCode() != code) { immediateError("这次文件选择已结束，请重新导出。"); return; }
        String name = filename == null ? "" : filename.replaceAll("[\\p{Cntrl}\\\\/:*?\"<>|]", "_").trim();
        if (name.isEmpty()) name = "设备盘点.json";
        if (!name.toLowerCase(Locale.ROOT).endsWith(".json")) name += ".json";
        Intent create = new Intent(Intent.ACTION_CREATE_DOCUMENT);
        create.addCategory(Intent.CATEGORY_OPENABLE);
        create.setType("application/json");
        create.putExtra(Intent.EXTRA_TITLE, name);
        create.addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION | Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION);
        pickerRequest = code;
        restoringPicker = false;
        try {
            startActivityForResult(create, code);
        } catch (RuntimeException unavailable) {
            pickerRequest = 0;
            exports.cancel(code, false);
        }
    }

    @Override protected void onSaveInstanceState(Bundle state) {
        super.onSaveInstanceState(state);
        state.putInt("pickerRequest", pickerRequest);
    }

    @Override protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (exports == null || request == 0 || request != exports.requestCode()) return;
        pickerRequest = 0;
        restoringPicker = false;
        Uri uri = data == null ? null : data.getData();
        if (result != RESULT_OK || uri == null || !"content".equals(uri.getScheme())) {
            exports.cancel(request, result == RESULT_CANCELED);
        } else {
            exports.selected(request, uri.toString());
        }
    }

    @Override public void onWindowFocusChanged(boolean focused) {
        super.onWindowFocusChanged(focused);
        if (!focused || !restoringPicker || browser == null || exports == null) return;
        // The system delivers an outstanding result before returning focus to this window.
        browser.post(() -> {
            if (restoringPicker && hasWindowFocus() && exports.requestCode() == pickerRequest) {
                restoringPicker = false;
                exports.cancel(pickerRequest, false);
                pickerRequest = 0;
            }
        });
    }

    @Override protected void onDestroy() {
        if (exports != null) exports.detach(exportObserver);
        super.onDestroy();
    }

    private String callback(String status, String message) {
        return "typeof window.onInventoryExport === 'function' && (window.onInventoryExport("
                + JSONObject.quote(status) + "," + JSONObject.quote(message) + "),true)";
    }

    private void immediateError(String message) {
        if (isDestroyed()) return;
        queuedError = message;
        if (pageReady) {
            queuedError = null;
            browser.evaluateJavascript(callback("error", message), null);
        }
    }

    private void sendExportResult() {
        if (!pageReady || isDestroyed() || exports == null) return;
        ExportQueue.Result result = exports.result();
        if (result == null || result.id.equals(delivering)) return;
        delivering = result.id;
        browser.evaluateJavascript(callback(result.status, result.message), accepted -> {
            if (!result.id.equals(delivering)) return;
            delivering = null;
            if ("true".equals(accepted) && pageReady && !isDestroyed()) exports.acknowledge(result.id);
        });
    }

    @Override public void onBackPressed() {
        handleBack();
    }

    private void handleBack() {
        browser.evaluateJavascript("!!(window.onInventoryBack && window.onInventoryBack())", result -> {
            if ("true".equals(result)) return;
            String location = browser.getUrl();
            if (location != null && local(Uri.parse(location))
                    && !"/index.html".equals(Uri.parse(location).getPath())) {
                if (browser.canGoBack()) browser.goBack();
                else browser.loadUrl(START);
                return;
            }
            finish();
        });
    }
}
