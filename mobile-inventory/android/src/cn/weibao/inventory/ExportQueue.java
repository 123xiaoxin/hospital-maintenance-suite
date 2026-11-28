package cn.weibao.inventory;

import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.util.Properties;
import java.util.UUID;
import java.util.concurrent.Executor;

/** One durable SAF export per installation. No Activity or WebView owns a running copy. */
final class ExportQueue {
    interface Documents {
        void hold(String uri);
        long size(String uri);
        OutputStream write(String uri) throws IOException;
        boolean remove(String uri);
        void release(String uri);
    }

    static final class Result {
        final String id, status, message;
        Result(String id, String status, String message) {
            this.id = id; this.status = status; this.message = message;
        }
    }

    private final File directory, journal;
    private final Documents documents;
    private final Executor executor;
    private Properties state = new Properties();
    private Runnable listener;
    private boolean copying;
    private String sessionError = "";

    ExportQueue(File directory, Documents documents, Executor executor) throws IOException {
        this.directory = directory;
        this.documents = documents;
        this.executor = executor;
        Files.createDirectories(directory.toPath());
        journal = new File(directory, "state");
        if (journal.isFile()) {
            try (InputStream input = new FileInputStream(journal)) { state.load(input); }
        }
        String keep = "picking".equals(phase()) || "writing".equals(phase()) ? payload().getName() : "";
        File[] abandoned = directory.listFiles(file -> file.getName().matches("[0-9a-f-]{36}\\.json")
                && !file.getName().equals(keep));
        if (abandoned != null) for (File file : abandoned) file.delete();
        new File(directory, "state.next").delete();
        if ("done".equals(phase())) cleanFinished();
    }

    private String phase() { return state.getProperty("phase", "idle"); }
    private File payload() { return new File(directory, state.getProperty("id", "") + ".json"); }
    private void persist(Properties next) throws IOException {
        File temp = new File(directory, "state.next");
        try (FileOutputStream output = new FileOutputStream(temp)) {
            next.store(output, null);
            output.getFD().sync();
        }
        Files.move(temp.toPath(), journal.toPath(), StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
        state = next;
    }

    synchronized void attach(Runnable observer, int restoredRequest) {
        boolean previousOwner = listener != null;
        listener = observer;
        if ("picking".equals(phase()) && !previousOwner && requestCode() != restoredRequest) {
            finish("error", "上次文件选择已中断，请重新导出。");
        }
        if ("writing".equals(phase())) schedule();
    }
    synchronized void detach(Runnable observer) { if (listener == observer) listener = null; }
    synchronized int requestCode() {
        return "picking".equals(phase()) ? Integer.parseInt(state.getProperty("request")) : 0;
    }

    synchronized int begin(String json) throws IOException {
        if ("picking".equals(phase()) || "writing".equals(phase()))
            throw new IOException("已有导出任务正在处理，请稍候。");
        if (json == null || json.isEmpty()) throw new IOException("没有可导出的内容。");
        String id = UUID.randomUUID().toString();
        int code = 1024 + (Integer.parseInt(state.getProperty("request", "1023")) - 1023) % 60000;
        File snapshot = new File(directory, id + ".json");
        Properties next = new Properties();
        next.setProperty("id", id);
        next.setProperty("phase", "picking");
        next.setProperty("request", String.valueOf(code));
        try {
            try (FileOutputStream output = new FileOutputStream(snapshot)) {
                output.write(json.getBytes(StandardCharsets.UTF_8));
                output.getFD().sync();
            }
            persist(next);
            sessionError = "";
            return code;
        } catch (IOException error) {
            snapshot.delete();
            throw error;
        }
    }

    synchronized void cancel(int code, boolean cancelled) {
        if (code == 0 || code != requestCode()) return;
        finish(cancelled ? "cancelled" : "error", cancelled ? "" : "无法选择保存位置，请重新导出。");
    }

    synchronized void selected(int code, String uri) {
        if (code == 0 || code != requestCode()) return;
        Properties next = (Properties) state.clone();
        next.setProperty("phase", "writing"); next.setProperty("uri", uri);
        try {
            persist(next);
        } catch (IOException error) {
            finish("error", "无法记录导出位置，请检查应用存储空间并重试。");
            return;
        }
        documents.hold(uri);
        schedule();
    }

    private void schedule() {
        if (copying) return;
        copying = true;
        final String uri = state.getProperty("uri");
        final File input = payload();
        executor.execute(() -> copy(uri, input));
    }

    private void copy(String uri, File input) {
        boolean cleanup = false, opening = false;
        try {
            boolean inspected;
            synchronized (this) { inspected = state.containsKey("empty"); }
            if (!inspected) {
                long size = documents.size(uri);
                if (size > 0) {
                    synchronized (this) { finish("error", "所选文件已有内容，请选择新文件导出。"); }
                    return;
                }
                synchronized (this) {
                    Properties next = (Properties) state.clone();
                    next.setProperty("empty", Boolean.toString(size == 0));
                    persist(next);
                }
            }
            synchronized (this) {
                cleanup = Boolean.parseBoolean(state.getProperty("empty"));
            }
            try (InputStream source = new FileInputStream(input)) {
                opening = true;
                try (OutputStream destination = documents.write(uri)) {
                    if (destination == null) throw new IOException();
                    byte[] buffer = new byte[16384];
                    int n;
                    while ((n = source.read(buffer)) != -1) destination.write(buffer, 0, n);
                }
            }
            synchronized (this) { finish("saved", ""); }
        } catch (IOException | RuntimeException failure) {
            String detail = "文件保存失败，请重新导出。";
            if (opening) {
                boolean removed = cleanup && documents.remove(uri);
                detail = removed ? "文件保存失败，已清理未完成文件，请重新导出。"
                        : "文件保存失败，目标位置可能留有不完整文件，请检查后重新导出。";
            }
            synchronized (this) { finish("error", detail); }
        }
    }

    private void cleanFinished() {
        payload().delete();
        String uri = state.getProperty("uri");
        if (uri != null) documents.release(uri);
    }

    private void finish(String result, String detail) {
        Properties next = (Properties) state.clone();
        next.setProperty("phase", "done"); next.setProperty("status", result);
        next.setProperty("detail", detail);
        try {
            persist(next);
            cleanFinished();
        } catch (IOException error) {
            // Retain the durable snapshot for idempotent replay on the next process start.
            state = next;
            sessionError = "无法记录导出结果，请检查应用存储及目标文件后重试。";
        }
        copying = false;
        if (listener != null) listener.run();
    }

    synchronized Result result() {
        if (!"done".equals(phase())) return null;
        return new Result(state.getProperty("id"), sessionError.isEmpty() ? state.getProperty("status") : "error",
                sessionError.isEmpty() ? state.getProperty("detail") : sessionError);
    }

    synchronized void acknowledge(String id) {
        if (!"done".equals(phase()) || !id.equals(state.getProperty("id"))) return;
        Properties idle = new Properties();
        idle.setProperty("request", state.getProperty("request"));
        try { persist(idle); sessionError = ""; } catch (IOException ignored) { /* Retry on the next launch. */ }
    }
}
