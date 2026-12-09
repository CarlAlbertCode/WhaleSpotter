package com.whalespotter.app;

import android.app.Activity;
import android.app.job.JobInfo;
import android.app.job.JobScheduler;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.graphics.Color;
import android.graphics.Insets;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.view.HapticFeedbackConstants;
import android.view.View;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.webkit.JavascriptInterface;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.TextView;
import android.window.OnBackInvokedCallback;
import android.window.OnBackInvokedDispatcher;

import com.chaquo.python.Python;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;

public class MainActivity extends Activity {
    private static final int IMPORT_FILE = 11;
    private static final int EXPORT_FILE = 12;
    private static final int SURFACE_COLOR = Color.rgb(244, 248, 248);
    private WebView webView;
    private ValueCallback<Uri[]> uploadCallback;
    private String exportBody;
    private OnBackInvokedCallback backCallback;
    private boolean backCallbackRegistered;
    private boolean webCanHandleBack = true;
    private boolean backInProgress;

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        webView = new WebView(this);
        webView.setBackgroundColor(SURFACE_COLOR);
        webView.setOverScrollMode(View.OVER_SCROLL_NEVER);
        webView.getSettings().setJavaScriptEnabled(true);
        webView.getSettings().setDomStorageEnabled(true);
        webView.getSettings().setAllowFileAccess(false);
        webView.getSettings().setAllowFileAccessFromFileURLs(false);
        webView.getSettings().setAllowUniversalAccessFromFileURLs(false);
        webView.getSettings().setAllowContentAccess(true);
        webView.getSettings().setSupportMultipleWindows(false);
        webView.addJavascriptInterface(new Bridge(), "WhaleSpotterAndroid");
        webView.setWebViewClient(new WebViewClient() {
            @Override public void doUpdateVisitedHistory(WebView view, String url, boolean isReload) {
                updateBackCallback();
            }

            @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                if (!request.isForMainFrame()) return false;
                if ("127.0.0.1".equals(uri.getHost()) && "http".equals(uri.getScheme())) return false;
                try { startActivity(new Intent(Intent.ACTION_VIEW, uri)); } catch (Exception ignored) { }
                return true;
            }
        });
        webView.setWebChromeClient(new WebChromeClient() {
            @Override public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback,
                                                        FileChooserParams params) {
                if (uploadCallback != null) uploadCallback.onReceiveValue(null);
                uploadCallback = callback;
                try { startActivityForResult(params.createIntent(), IMPORT_FILE); }
                catch (Exception error) { uploadCallback = null; callback.onReceiveValue(null); }
                return true;
            }
        });
        configureSystemBars();
        FrameLayout frame = new FrameLayout(this);
        frame.setBackgroundColor(SURFACE_COLOR);
        frame.addView(webView, new FrameLayout.LayoutParams(-1, -1));
        frame.setOnApplyWindowInsetsListener((view, insets) -> {
            if (Build.VERSION.SDK_INT >= 30) {
                int types = WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout()
                        | WindowInsets.Type.ime();
                Insets safe = insets.getInsets(types);
                view.setPadding(safe.left, safe.top, safe.right, safe.bottom);
                // The native container already handles these insets; do not pad WebView twice.
                return new WindowInsets.Builder(insets).setInsets(types, Insets.NONE).build();
            }
            view.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                    insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            WindowInsets remaining = insets.replaceSystemWindowInsets(0, 0, 0, 0);
            return Build.VERSION.SDK_INT >= 28 ? remaining.consumeDisplayCutout() : remaining;
        });
        setContentView(frame);
        frame.requestApplyInsets();
        updateBackCallback();
        new Thread(() -> {
            try {
                copyAssets("seed", getFilesDir());
                String address = Python.getInstance().getModule("mobile")
                    .callAttr("start", getFilesDir().getAbsolutePath()).toString();
                String[] parts = address.split(":", 2);
                int port = Integer.parseInt(parts[0]);
                String token = parts[1];
                runOnUiThread(() -> {
                    webView.loadUrl("http://127.0.0.1:" + port + "/?token=" + token);
                    scheduleDailyCollection();
                });
            } catch (Exception error) {
                runOnUiThread(() -> {
                    TextView message = new TextView(this);
                    message.setPadding(30, 40, 30, 30);
                    message.setText("WhaleSpotter could not start. Restart the app.\n\n" + error.getMessage());
                    setContentView(message);
                });
            }
        }).start();
    }

    private void configureSystemBars() {
        getWindow().setStatusBarColor(Color.TRANSPARENT);
        getWindow().setNavigationBarColor(Build.VERSION.SDK_INT >= 26
                ? Color.TRANSPARENT : Color.rgb(22, 53, 59));
        if (Build.VERSION.SDK_INT >= 29) getWindow().setNavigationBarContrastEnforced(false);
        if (Build.VERSION.SDK_INT >= 30) {
            getWindow().setDecorFitsSystemWindows(false);
            WindowInsetsController controller = getWindow().getInsetsController();
            if (controller != null) {
                int lightBars = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
                        | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
                controller.setSystemBarsAppearance(lightBars, lightBars);
            }
        } else {
            View decor = getWindow().getDecorView();
            int flags = decor.getSystemUiVisibility() | View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                    | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                    | View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR;
            if (Build.VERSION.SDK_INT >= 26) flags |= View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR;
            decor.setSystemUiVisibility(flags);
        }
    }

    private void updateBackCallback() {
        if (Build.VERSION.SDK_INT < 33 || isDestroyed()) return;
        boolean shouldIntercept = webCanHandleBack || (webView != null && webView.canGoBack());
        if (shouldIntercept == backCallbackRegistered) return;
        if (backCallback == null) backCallback = this::handleBackNavigation;
        if (shouldIntercept) {
            getOnBackInvokedDispatcher().registerOnBackInvokedCallback(
                    OnBackInvokedDispatcher.PRIORITY_DEFAULT, backCallback);
        } else {
            getOnBackInvokedDispatcher().unregisterOnBackInvokedCallback(backCallback);
        }
        backCallbackRegistered = shouldIntercept;
    }

    private void handleBackNavigation() {
        if (backInProgress || isFinishing() || isDestroyed()) return;
        if (webView == null) {
            super.onBackPressed();
            return;
        }
        backInProgress = true;
        webView.evaluateJavascript("(function(){try{return typeof window.whaleAppHandleBack==='function'"
                + "&&window.whaleAppHandleBack()===true;}catch(error){return false;}})()", handled -> {
            backInProgress = false;
            if (isFinishing() || isDestroyed() || "true".equals(handled)) return;
            if (webView.canGoBack()) webView.goBack(); else MainActivity.super.onBackPressed();
        });
    }

    private void scheduleDailyCollection() {
        JobScheduler scheduler = (JobScheduler) getSystemService(Context.JOB_SCHEDULER_SERVICE);
        if (scheduler == null) return;
        JobInfo previous = scheduler.getPendingJob(701);
        if (previous != null && previous.getIntervalMillis() == 3L * 60 * 60 * 1000) return;
        JobInfo job = new JobInfo.Builder(701, new ComponentName(this, DailySyncJob.class))
            .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
            .setPeriodic(3L * 60 * 60 * 1000)
            .setPersisted(true)
            .build();
        scheduler.schedule(job);
    }

    private void copyAssets(String path, File destination) throws Exception {
        String[] entries = getAssets().list(path);
        if (entries != null && entries.length > 0) {
            if (!destination.isDirectory() && !destination.mkdirs())
                throw new IllegalStateException("Cannot create app data folder");
            for (String entry : entries) {
                copyAssets(path + "/" + entry, new File(destination, entry));
            }
            return;
        }
        if (destination.exists() && path.equals("seed/data/oxygen_climatology.json")) return;
        File temporary = new File(destination.getParentFile(), destination.getName() + ".new");
        try (InputStream input = getAssets().open(path);
             OutputStream output = new FileOutputStream(temporary)) {
            byte[] buffer = new byte[32768];
            int count;
            while ((count = input.read(buffer)) != -1) output.write(buffer, 0, count);
        }
        if (!temporary.renameTo(destination)) throw new IllegalStateException("Cannot install " + destination.getName());
    }

    public class Bridge {
        @JavascriptInterface public void setBackNavigationEnabled(boolean enabled) {
            runOnUiThread(() -> {
                webCanHandleBack = enabled;
                updateBackCallback();
            });
        }

        @JavascriptInterface public void hapticTap() {
            runOnUiThread(() -> {
                if (webView != null && !isDestroyed() && webView.hasWindowFocus()) {
                    webView.performHapticFeedback(Build.VERSION.SDK_INT >= 30
                            ? HapticFeedbackConstants.CONFIRM : HapticFeedbackConstants.VIRTUAL_KEY);
                }
            });
        }

        @JavascriptInterface public boolean isOnline() {
            android.net.ConnectivityManager manager = (android.net.ConnectivityManager)
                    getSystemService(Context.CONNECTIVITY_SERVICE);
            if (manager == null) return true;
            android.net.NetworkCapabilities network = manager.getNetworkCapabilities(manager.getActiveNetwork());
            return network != null && network.hasCapability(android.net.NetworkCapabilities.NET_CAPABILITY_VALIDATED);
        }

        @JavascriptInterface public void saveEvidence(String body) {
            if (body == null || body.length() > 10_000_000) return;
            runOnUiThread(() -> {
                exportBody = body;
                Intent intent = new Intent(Intent.ACTION_CREATE_DOCUMENT);
                intent.addCategory(Intent.CATEGORY_OPENABLE);
                intent.setType("application/json");
                intent.putExtra(Intent.EXTRA_TITLE, "whalespotter-evidence.json");
                startActivityForResult(intent, EXPORT_FILE);
            });
        }
    }

    @Override protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == IMPORT_FILE && uploadCallback != null) {
            uploadCallback.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(resultCode, data));
            uploadCallback = null;
        }
        if (requestCode == EXPORT_FILE && exportBody != null) {
            if (resultCode == RESULT_OK && data != null && data.getData() != null) {
                try (OutputStream output = getContentResolver().openOutputStream(data.getData())) {
                    if (output != null) output.write(exportBody.getBytes(StandardCharsets.UTF_8));
                } catch (Exception ignored) { }
            }
            exportBody = null;
        }
    }

    @Override protected void onPause() {
        super.onPause();
        if (webView != null) {
            webView.evaluateJavascript("document.dispatchEvent(new CustomEvent('whaleappvisibility',{detail:false}))", null);
            webView.onPause();
        }
    }
    @Override protected void onResume() {
        super.onResume();
        if (webView != null) {
            webView.onResume();
            webView.evaluateJavascript("document.dispatchEvent(new CustomEvent('whaleappvisibility',{detail:true}))", null);
        }
    }
    @Override public void onBackPressed() {
        handleBackNavigation();
    }
    @Override protected void onDestroy() {
        if (Build.VERSION.SDK_INT >= 33 && backCallbackRegistered) {
            getOnBackInvokedDispatcher().unregisterOnBackInvokedCallback(backCallback);
            backCallbackRegistered = false;
        }
        super.onDestroy();
    }
}
