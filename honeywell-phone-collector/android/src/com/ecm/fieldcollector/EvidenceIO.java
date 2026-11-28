package com.ecm.fieldcollector;
import java.io.*;
import java.security.MessageDigest;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

public final class EvidenceIO {
    public static final class IntegrityException extends IOException {
        public IntegrityException(String message) { super(message); }
    }
    public static final class TooLargeException extends IOException {
        public TooLargeException() { super("文件超过 100 MB 上限"); }
    }
    public static final class Result {
        public final long length;
        public final String sha256;
        Result(long length, String sha256) { this.length = length; this.sha256 = sha256; }
    }
    public static Result copy(InputStream in, OutputStream out, long limit) throws Exception {
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        byte[] buffer = new byte[16384];
        long size = 0;
        int n;
        while ((n = in.read(buffer)) != -1) {
            if (n > limit - size) throw new TooLargeException();
            size += n;
            digest.update(buffer, 0, n);
            out.write(buffer, 0, n);
        }
        StringBuilder hex = new StringBuilder();
        for (byte value : digest.digest()) hex.append(String.format(java.util.Locale.ROOT, "%02x", value & 0xff));
        return new Result(size, hex.toString());
    }
    public static void verify(InputStream in, String expected, long limit) throws Exception {
        OutputStream sink = new OutputStream() { public void write(int b) {} public void write(byte[] b, int off, int len) {} };
        Result value = copy(in, sink, limit);
        if (!value.sha256.equals(expected)) throw new IntegrityException("文件校验不一致");
    }
    public static void verifyBundle(InputStream in, String expected, long limit) throws Exception {
        InputStream nonClosing = new FilterInputStream(in) { @Override public void close() {} };
        try (ZipInputStream zip = new ZipInputStream(nonClosing)) {
            ZipEntry entry = zip.getNextEntry();
            if (entry == null || !entry.getName().equals("original")) throw new IntegrityException("整理包缺少原始文件");
            verify(zip, expected, limit); zip.closeEntry();
            entry = zip.getNextEntry();
            if (entry == null || !entry.getName().equals("info.json")) throw new IntegrityException("整理包缺少说明");
            byte[] buffer = new byte[4096]; int n; long total = 0;
            while ((n = zip.read(buffer)) != -1) { total += n; if (total > 65536) throw new IntegrityException("整理包说明过大"); }
            zip.closeEntry();
            if (zip.getNextEntry() != null) throw new IntegrityException("整理包含意外内容");
        }
    }
    /** Only run on the single shared worker before accepting new work. */
    public static void cleanupPartialDirs(File root) {
        File[] files = root.listFiles();
        if (files == null) return;
        for (File dir : files) {
            if (!dir.isDirectory() || !dir.getName().matches("\\.partial-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")) continue;
            File[] children = dir.listFiles();
            if (children == null) continue;
            boolean known = true;
            for (File child : children) if (!child.isFile() || !(child.getName().equals("original") || child.getName().equals("info.json"))) known = false;
            if (!known) continue;
            for (File child : children) child.delete();
            dir.delete();
        }
    }
    /** Delete only one known app-private evidence record, never the user's source file. */
    public static void deleteRecord(File root, String id) throws IOException {
        if (id == null || !id.matches("[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"))
            throw new IOException("资料编号无效");
        File base = root.getCanonicalFile();
        File dir = new File(base, id);
        if (!dir.getCanonicalFile().equals(dir) || !dir.isDirectory())
            throw new IOException("资料不存在或位置异常");
        File[] files = dir.listFiles();
        if (files == null) throw new IOException("无法检查资料目录");
        for (File f : files) {
            if (!(f.getName().equals("original") || f.getName().equals("info.json")) ||
                !f.isFile() || !f.getCanonicalFile().equals(f))
                throw new IOException("资料目录包含未知内容，未删除");
        }
        // Keep the metadata until last so a partially deleted record remains visible.
        for (String name : new String[]{"original", "info.json"}) {
            File f = new File(dir, name);
            if (f.exists() && !f.delete()) throw new IOException("删除未完全完成，请重新检查资料");
        }
        if (!dir.delete()) throw new IOException("删除未完全完成，请重新检查资料");
    }
    public static String safeName(String s) {
        if (s == null) return "未命名文件";
        s = s.replace('\\', '/');
        s = s.substring(s.lastIndexOf('/') + 1).replaceAll("[\\p{Cntrl}]", "").trim();
        if (s.length() > 120) s = s.substring(s.length() - 120);
        return s.isEmpty() || s.equals(".") || s.equals("..") ? "未命名文件" : s;
    }
}
