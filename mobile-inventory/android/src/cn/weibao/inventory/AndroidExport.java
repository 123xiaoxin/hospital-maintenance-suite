package cn.weibao.inventory;

import android.content.ContentResolver;
import android.content.Context;
import android.content.Intent;
import android.database.Cursor;
import android.net.Uri;
import android.provider.DocumentsContract;
import android.provider.OpenableColumns;
import java.io.File;
import java.io.IOException;
import java.io.OutputStream;

final class AndroidExport implements ExportQueue.Documents {
    private static ExportQueue singleton;
    private final ContentResolver resolver;
    private AndroidExport(ContentResolver resolver) { this.resolver = resolver; }

    static synchronized ExportQueue get(Context context) throws IOException {
        if (singleton == null) {
            Context app = context.getApplicationContext();
            singleton = new ExportQueue(new File(app.getNoBackupFilesDir(), "inventory-export"),
                    new AndroidExport(app.getContentResolver()), task -> new Thread(task, "inventory-export").start());
            // Remove interrupted snapshots left by the previous APK's cache-based exporter.
            File[] obsolete = app.getCacheDir().listFiles(file -> file.getName().matches("inventory-export-[A-Za-z0-9_-]+\\.tmp"));
            if (obsolete != null) for (File file : obsolete) file.delete();
        }
        return singleton;
    }

    @Override public void hold(String uri) {
        try { resolver.takePersistableUriPermission(Uri.parse(uri), Intent.FLAG_GRANT_WRITE_URI_PERMISSION); }
        catch (RuntimeException unavailable) { /* Some providers allow only a temporary write grant. */ }
    }
    @Override public long size(String uri) {
        try (Cursor row = resolver.query(Uri.parse(uri), new String[]{OpenableColumns.SIZE}, null, null, null)) {
            return row != null && row.moveToFirst() && !row.isNull(0) ? row.getLong(0) : -1;
        } catch (RuntimeException unsupported) { return -1; }
    }
    @Override public OutputStream write(String uri) throws IOException {
        return resolver.openOutputStream(Uri.parse(uri), "wt");
    }
    @Override public boolean remove(String uri) {
        try { return DocumentsContract.deleteDocument(resolver, Uri.parse(uri)); }
        catch (IOException | RuntimeException denied) { return false; }
    }
    @Override public void release(String uri) {
        try { resolver.releasePersistableUriPermission(Uri.parse(uri), Intent.FLAG_GRANT_WRITE_URI_PERMISSION); }
        catch (RuntimeException unavailable) { /* Already released or only temporary. */ }
    }
}
