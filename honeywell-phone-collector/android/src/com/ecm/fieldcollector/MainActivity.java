package com.ecm.fieldcollector;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.database.Cursor;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.OpenableColumns;
import android.view.View;
import android.view.WindowInsets;
import android.widget.*;
import org.json.JSONObject;
import java.io.*;
import java.lang.ref.WeakReference;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.*;
import java.util.concurrent.Executors;
import java.util.concurrent.ExecutorService;
import java.util.zip.ZipEntry;
import java.util.zip.ZipOutputStream;

/** Stores and exports documents selected by the user. */
public final class MainActivity extends Activity {
    private static final int IMPORT = 10, EXPORT = 11, EXPORT_BUNDLE = 12;
    private static final long LIMIT = 100L * 1024 * 1024;
    private static final ExecutorService worker = Executors.newSingleThreadExecutor();
    private static final Handler mainHandler = new Handler(Looper.getMainLooper());
    private static WeakReference<MainActivity> current = new WeakReference<>(null);
    private static boolean cleanupScheduled;
    private LinearLayout page, list;
    private TextView status;
    private EditText notes;
    private String category = "数据出口", pendingCategory, pendingNote;
    private File exportFile;
    private String exportName;

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        current = new WeakReference<>(this);
        if (!cleanupScheduled) {
            cleanupScheduled = true;
            File evidenceRoot = new File(getFilesDir(), "evidence");
            worker.execute(() -> EvidenceIO.cleanupPartialDirs(evidenceRoot));
        }
        if (state != null) {
            category = state.getString("category", "数据出口");
            pendingCategory = state.getString("pendingCategory");
            pendingNote = state.getString("pendingNote");
            String id = state.getString("exportId");
            if (id != null && id.matches("[0-9a-f-]{36}")) exportFile = new File(new File(new File(getFilesDir(), "evidence"), id), "original");
            exportName = state.getString("exportName");
        }
        page = new LinearLayout(this);
        page.setOrientation(LinearLayout.VERTICAL);
        page.setPadding(24, 24, 24, 24);
        page.setOnApplyWindowInsetsListener((v, insets) -> {
            v.setPadding(24, 24 + insets.getSystemWindowInsetTop(), 24, 24 + insets.getSystemWindowInsetBottom());
            return insets;
        });
        ScrollView scroll = new ScrollView(this);
        scroll.addView(page);
        setContentView(scroll);
        render();
        if (state != null) notes.setText(state.getString("draftNote", ""));
    }
    @Override protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        out.putString("category", category); out.putString("pendingCategory", pendingCategory);
        out.putString("pendingNote", pendingNote); out.putString("exportName", exportName);
        if (notes != null) out.putString("draftNote", notes.getText().toString());
        if (exportFile != null && exportFile.getParentFile() != null) out.putString("exportId", exportFile.getParentFile().getName());
    }
    private TextView label(String s, int size) {
        TextView view = new TextView(this);
        view.setText(s); view.setTextSize(size); view.setTextColor(0xff183142);
        view.setPadding(0, 8, 0, 8); return view;
    }
    private Button button(String text, View.OnClickListener action) {
        Button b = new Button(this); b.setText(text); b.setAllCaps(false); b.setOnClickListener(action); return b;
    }
    private void render() {
        page.removeAllViews();
        page.addView(label("霍尼韦尔现场资料", 25));
        page.addView(label("从手机选择文件，添加来源和采集时间后，可导出原件或整理包。", 15));
        page.addView(label("选择资料类型：", 16));
        LinearLayout bar = new LinearLayout(this);
        bar.addView(button("数据出口", v -> { category = "数据出口"; showCategory(); }));
        bar.addView(button("通信记录", v -> { category = "通信记录"; showCategory(); }));
        page.addView(bar);
        status = label("", 16); page.addView(status); showCategory();
        notes = new EditText(this);
        notes.setSingleLine(false); notes.setHint("选填：机组、采集时间、来源等（勿填密码）");
        page.addView(notes);
        page.addView(button("从手机选择并导入文件", v -> chooseImport()));
        page.addView(label("已收集文件（最多每个 100 MB）", 18));
        page.addView(label("导入时间是手机保存时间，不代表现场采样时间；所有内容均待验证。", 14));
        list = new LinearLayout(this); list.setOrientation(LinearLayout.VERTICAL); page.addView(list);
        reload();
    }
    private void showCategory() { status.setText("当前类型：" + category + "（可导入报告、记录或照片）"); }
    private void chooseImport() {
        pendingCategory = category; pendingNote = notes.getText().toString().trim();
        if (pendingNote.length() > 2000) { message("备注最多 2000 字"); return; }
        Intent i = new Intent(Intent.ACTION_OPEN_DOCUMENT); i.setType("*/*"); i.addCategory(Intent.CATEGORY_OPENABLE);
        try { startActivityForResult(i, IMPORT); } catch (Exception e) { message("无法打开文件选择器：" + e.getMessage()); }
    }
    @Override protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (result != RESULT_OK || data == null || data.getData() == null) return;
        if (request == IMPORT) {
            Uri uri = data.getData(); String cat = pendingCategory == null ? category : pendingCategory;
            String note = pendingNote == null ? "" : pendingNote;
            status.setText("正在导入，请稍候…");
            worker.execute(() -> {
                try { importFile(uri, cat, note); notifyCurrent("文件已保存到本机，标记为待验证", true); }
                catch (Exception e) { notifyCurrent("导入失败：" + e.getMessage(), true); }
            });
        } else if ((request == EXPORT || request == EXPORT_BUNDLE) && exportFile != null) {
            Uri dest = data.getData(); File src = exportFile;
            worker.execute(() -> {
                boolean targetOpened = false;
                try {
                    JSONObject meta = new JSONObject(new String(readSmall(new File(src.getParentFile(), "info.json")), StandardCharsets.UTF_8));
                    String expected = meta.getString("sha256");
                    try (InputStream check = new FileInputStream(src)) { EvidenceIO.verify(check, expected, LIMIT); }
                    targetOpened = true; // The provider may modify the target before reporting an error.
                    OutputStream target = getContentResolver().openOutputStream(dest, "w");
                    if (target == null) throw new IOException("无法打开目标文件");
                    try (OutputStream out = target; InputStream in = new FileInputStream(src)) {
                        EvidenceIO.Result copied;
                        if (request == EXPORT_BUNDLE) {
                            // The enclosing block owns the SAF stream; ZipOutputStream still
                            // needs close() to release its compressor without closing it twice.
                            OutputStream nonClosing = new FilterOutputStream(out) {
                                @Override public void close() throws IOException { flush(); }
                            };
                            try (ZipOutputStream zip = new ZipOutputStream(nonClosing)) {
                                zip.putNextEntry(new ZipEntry("original"));
                                copied = EvidenceIO.copy(in, zip, LIMIT);
                                zip.closeEntry();
                                zip.putNextEntry(new ZipEntry("info.json"));
                                zip.write(meta.toString(2).getBytes(StandardCharsets.UTF_8));
                                zip.closeEntry();
                            }
                        } else copied = EvidenceIO.copy(in, out, LIMIT);
                        if (!copied.sha256.equals(expected)) throw new EvidenceIO.IntegrityException("源文件导出时发生变化");
                    }
                    InputStream exported;
                    try { exported = getContentResolver().openInputStream(dest); }
                    catch (Exception e) { notifyCurrent("已写入目标，但无法读回校验，请手动核对。", false); return; }
                    if (exported == null) { notifyCurrent("已写入目标，但无法读回校验，请手动核对。", false); return; }
                    try (InputStream check = exported) {
                        if (request == EXPORT_BUNDLE) EvidenceIO.verifyBundle(check, expected, LIMIT);
                        else EvidenceIO.verify(check, expected, LIMIT);
                    } catch (EvidenceIO.IntegrityException e) { throw e; }
                    catch (Exception e) { notifyCurrent("目标已写入，但读回失败，完整性未验证，请手动核对。", false); return; }
                    notifyCurrent("导出完成，已读回并核对原始文件。", false);
                } catch (Exception e) {
                    String warning = targetOpened ? "；目标可能不完整，请检查或手动删除目标副本。" : "；未写入目标内容。";
                    notifyCurrent("导出失败：" + e.getMessage() + warning, false);
                }
            });
        }
    }
    private String displayName(Uri uri) {
        try (Cursor c = getContentResolver().query(uri, new String[]{OpenableColumns.DISPLAY_NAME}, null, null, null)) {
            if (c != null && c.moveToFirst()) return EvidenceIO.safeName(c.getString(0));
        } catch (Exception ignored) { }
        return EvidenceIO.safeName(uri.getLastPathSegment());
    }
    private void importFile(Uri uri, String cat, String note) throws Exception {
        File root = new File(getFilesDir(), "evidence");
        if (!root.exists() && !root.mkdirs()) throw new IOException("无法创建保存目录");
        String id = UUID.randomUUID().toString();
        File temp = new File(root, ".partial-" + id), target = new File(root, id);
        if (!temp.mkdir()) throw new IOException("无法创建临时目录");
        boolean committed = false;
        try {
            EvidenceIO.Result result;
            try (InputStream in = getContentResolver().openInputStream(uri); OutputStream out = new FileOutputStream(new File(temp, "original"))) {
                if (in == null) throw new IOException("无法读取所选文件");
                result = EvidenceIO.copy(in, out, LIMIT);
            }
            String now = new SimpleDateFormat("yyyy-MM-dd HH:mm:ss Z", Locale.CHINA).format(new Date());
            JSONObject meta = new JSONObject();
            meta.put("name", displayName(uri)); meta.put("category", cat); meta.put("note", note);
            meta.put("imported_at", now); meta.put("bytes", result.length); meta.put("sha256", result.sha256);
            meta.put("status", "待验证"); meta.put("source", "用户选择的本机文件");
            try (OutputStream out = new FileOutputStream(new File(temp, "info.json"))) { out.write(meta.toString().getBytes(StandardCharsets.UTF_8)); }
            if (!temp.renameTo(target)) throw new IOException("无法完成保存");
            committed = true;
        } finally { if (!committed) deleteTemp(temp); }
    }
    private static void deleteTemp(File f) {
        File[] children = f.listFiles(); if (children != null) for (File c : children) c.delete(); f.delete();
    }
    private void reload() {
        list.removeAllViews(); File root = new File(getFilesDir(), "evidence");
        File[] files = root.listFiles(f -> f.isDirectory() && !f.getName().startsWith("."));
        if (files == null || files.length == 0) { list.addView(label("暂无文件", 15)); return; }
        Arrays.sort(files, (a,b) -> Long.compare(b.lastModified(), a.lastModified()));
        for (File dir : files) {
            try {
                byte[] bytes = readSmall(new File(dir, "info.json"));
                JSONObject meta = new JSONObject(new String(bytes, StandardCharsets.UTF_8));
                String name = meta.getString("name");
                list.addView(label("\n" + meta.getString("category") + " · 待验证\n" + name + "\n导入：" + meta.getString("imported_at") + "\n" + meta.getLong("bytes") + " 字节 · SHA-256 " + meta.getString("sha256") + "\n备注：" + meta.optString("note", ""), 14));
                File original = new File(dir, "original");
                list.addView(button("导出此文件：" + name, v -> chooseExport(original, name)));
                list.addView(button("导出整理包（含备注和校验值）", v -> chooseBundle(original, name)));
                list.addView(button("删除此资料：" + name, v -> confirmDelete(dir.getName(), name)));
            } catch (Exception e) { list.addView(label("一条本地记录无法读取，请保留应用数据并检查。", 14)); }
        }
    }
    private static byte[] readSmall(File f) throws IOException {
        if (f.length() > 64 * 1024) throw new IOException("元数据过大");
        try (InputStream in = new FileInputStream(f); ByteArrayOutputStream out = new ByteArrayOutputStream()) {
            byte[] b = new byte[4096]; int n; while ((n = in.read(b)) != -1) out.write(b, 0, n); return out.toByteArray();
        }
    }
    private void chooseExport(File original, String name) {
        exportFile = original; exportName = name;
        Intent i = new Intent(Intent.ACTION_CREATE_DOCUMENT); i.setType("application/octet-stream"); i.addCategory(Intent.CATEGORY_OPENABLE); i.putExtra(Intent.EXTRA_TITLE, exportName);
        try { startActivityForResult(i, EXPORT); } catch (Exception e) { message("无法打开保存窗口：" + e.getMessage()); }
    }
    private void chooseBundle(File original, String name) {
        exportFile = original;
        Intent i = new Intent(Intent.ACTION_CREATE_DOCUMENT); i.setType("application/zip"); i.addCategory(Intent.CATEGORY_OPENABLE); i.putExtra(Intent.EXTRA_TITLE, "资料-" + name + ".zip");
        try { startActivityForResult(i, EXPORT_BUNDLE); } catch (Exception e) { message("无法打开保存窗口：" + e.getMessage()); }
    }
    private void confirmDelete(String id, String name) {
        new AlertDialog.Builder(this)
            .setTitle("删除这条资料？")
            .setMessage("将删除 App 内的“" + name + "”及其备注，删除后无法恢复。\n\n如果需要保留，请先导出备份。手机原文件和其他资料不会删除。")
            .setNegativeButton("取消", (dialog, which) -> dialog.dismiss())
            .setPositiveButton("确认删除", (dialog, which) -> worker.execute(() -> {
                try {
                    EvidenceIO.deleteRecord(new File(getFilesDir(), "evidence"), id);
                    notifyCurrent("已删除 App 内的这条资料", true);
                } catch (Exception e) {
                    notifyCurrent("删除未完全完成：" + e.getMessage(), true);
                }
            }))
            .show();
    }
    private void message(String text) { Toast.makeText(this, text, Toast.LENGTH_LONG).show(); }
    private static void notifyCurrent(String text, boolean reloadFiles) {
        mainHandler.post(() -> {
            MainActivity activity = current.get();
            if (activity == null || activity.isFinishing()) return;
            if (reloadFiles) { activity.showCategory(); activity.reload(); }
            activity.message(text);
        });
    }
    @Override protected void onDestroy() {
        if (current.get() == this) current = new WeakReference<>(null);
        super.onDestroy();
    }
}
