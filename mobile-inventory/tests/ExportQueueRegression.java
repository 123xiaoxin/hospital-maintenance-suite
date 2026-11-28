package cn.weibao.inventory;

import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.Arrays;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicInteger;

public final class ExportQueueRegression {
    private static final String PAYLOAD = "{\"设备\":\"一号机\",\"状态\":\"故障\"}";
    private static final byte[] BYTES = PAYLOAD.getBytes(StandardCharsets.UTF_8);
    private static final String URI = "content://test/picked.json";

    private static final class Provider implements ExportQueue.Documents {
        final Path file;
        final CountDownLatch opened = new CountDownLatch(1), proceed = new CountDownLatch(1);
        boolean block, fail, refuseDelete, unknownSize, halt;
        int writes, releases;
        Provider(Path base) { file = base.resolve("picked.json"); }
        public void hold(String uri) {}
        public long size(String uri) {
            try { return unknownSize ? -1 : Files.exists(file) ? Files.size(file) : 0; }
            catch (IOException error) { return -1; }
        }
        public OutputStream write(String uri) throws IOException {
            writes++;
            OutputStream raw = Files.newOutputStream(file);
            return new FilterOutputStream(raw) {
                @Override public void write(byte[] b, int off, int len) throws IOException {
                    int first = Math.min(7, len);
                    out.write(b, off, first);
                    out.flush();
                    opened.countDown();
                    if (halt) Runtime.getRuntime().halt(42);
                    if (block) try {
                        if (!proceed.await(5, TimeUnit.SECONDS)) throw new IOException("test timed out");
                    } catch (InterruptedException interrupted) { throw new IOException(interrupted); }
                    if (fail) throw new IOException("test provider is full");
                    out.write(b, off + first, len - first);
                }
            };
        }
        public boolean remove(String uri) {
            try { return !refuseDelete && Files.deleteIfExists(file); }
            catch (IOException failure) { return false; }
        }
        public void release(String uri) { releases++; }
    }

    private static void check(boolean ok, String why) { if (!ok) throw new AssertionError(why); }
    private static ExportQueue queue(Path dir, Provider p, Executor run) throws IOException {
        return new ExportQueue(dir.resolve("private").toFile(), p, run);
    }
    private static void noSnapshots(Path dir) throws IOException {
        try (DirectoryStream<Path> files = Files.newDirectoryStream(dir.resolve("private"), "*.json")) {
            check(!files.iterator().hasNext(), "private snapshot retained");
        }
    }
    private static void busy(ExportQueue queue) throws IOException {
        try { queue.begin("duplicate"); throw new AssertionError("accepted a duplicate"); }
        catch (IOException expected) { check(expected.getMessage().contains("正在处理"), "no retry feedback"); }
    }

    private static void rotate(Path dir) throws Exception {
        Provider p = new Provider(dir);
        p.block = true;
        ExecutorService background = Executors.newSingleThreadExecutor();
        try {
            ExportQueue q = queue(dir, p, background);
            AtomicInteger oldNotifications = new AtomicInteger();
            Runnable old = oldNotifications::incrementAndGet;
            q.attach(old, 0);
            int request = q.begin(PAYLOAD);
            q.selected(request, URI);
            check(p.opened.await(4, TimeUnit.SECONDS), "provider did not start");
            busy(q); q.detach(old);
            CountDownLatch newNotification = new CountDownLatch(1);
            q.attach(newNotification::countDown, 0);
            p.proceed.countDown();
            check(newNotification.await(4, TimeUnit.SECONDS), "replacement Activity missed completion");
            check(oldNotifications.get() == 0 && p.writes == 1 && "saved".equals(q.result().status), "detached writer");
            check(Arrays.equals(Files.readAllBytes(p.file), BYTES), "incomplete file");
            q.acknowledge(q.result().id);
            int again = q.begin(PAYLOAD); q.cancel(again, true);
            check("cancelled".equals(q.result().status), "retry remains blocked");
        } finally { background.shutdownNow(); }
        noSnapshots(dir);
    }

    private static void picker(Path dir) throws Exception {
        Provider p = new Provider(dir);
        ExportQueue first = queue(dir, p, Runnable::run);
        int request = first.begin(PAYLOAD);
        ExportQueue recreated = queue(dir, p, Runnable::run);
        recreated.attach(() -> {}, request);
        check(recreated.requestCode() == request, "lost pending picker");
        recreated.cancel(request, true);
        int next = recreated.begin(PAYLOAD);
        recreated.selected(request, URI);
        check(next != request && recreated.requestCode() == next && p.writes == 0, "accepted stale result");
        ExportQueue cold = queue(dir, p, Runnable::run);
        cold.attach(() -> {}, 0);
        check("error".equals(cold.result().status), "abandoned picker blocks fresh process");
        cold.acknowledge(cold.result().id);
        check(cold.begin(PAYLOAD) != 0, "fresh request");
        cold.cancel(cold.requestCode(), true);
        noSnapshots(dir);
    }

    private static void partial(Path dir, boolean unsupported, boolean denied) throws Exception {
        Provider p = new Provider(dir);
        p.fail = true; p.unknownSize = unsupported; p.refuseDelete = denied;
        ExportQueue q = queue(dir, p, Runnable::run);
        q.selected(q.begin(PAYLOAD), URI);
        check("error".equals(q.result().status), "partial write marked successful");
        check(Files.exists(p.file) == (unsupported || denied), "incorrect partial cleanup");
        check(q.result().message.contains(unsupported || denied ? "可能留有" : "已清理"), "cleanup feedback");
        noSnapshots(dir);
    }

    public static void main(String[] args) throws Exception {
        Path root = Paths.get(args[0]);
        if (args.length == 2 && "crash".equals(args[1])) {
            Provider p = new Provider(root); p.halt = true;
            ExportQueue q = queue(root, p, Runnable::run);
            q.selected(q.begin(PAYLOAD), URI);
            throw new AssertionError("expected abrupt process exit");
        }
        rotate(Files.createDirectory(root.resolve("activity")));
        picker(Files.createDirectory(root.resolve("picker")));
        partial(Files.createDirectory(root.resolve("delete")), false, false);
        partial(Files.createDirectory(root.resolve("unknown")), true, false);
        partial(Files.createDirectory(root.resolve("denied")), false, true);
        Path existing = Files.createDirectory(root.resolve("existing"));
        Provider nonempty = new Provider(existing); Files.write(nonempty.file, new byte[]{1, 2});
        ExportQueue q = queue(existing, nonempty, Runnable::run);
        q.selected(q.begin(PAYLOAD), URI);
        check("error".equals(q.result().status) && nonempty.writes == 0
                && Arrays.equals(Files.readAllBytes(nonempty.file), new byte[]{1,2}), "overwrote existing file");
        Path crash = Files.createDirectory(root.resolve("crash"));
        String jvm = Paths.get(System.getProperty("java.home"), "bin", "java").toString();
        Process child = new ProcessBuilder(jvm, "-cp", System.getProperty("java.class.path"),
                ExportQueueRegression.class.getName(), crash.toString(), "crash").inheritIO().start();
        check(child.waitFor(8, TimeUnit.SECONDS) && child.exitValue() == 42, "child failed to simulate process death");
        Provider after = new Provider(crash);
        check(Files.size(after.file) == 7, "missing partial output after process death");
        ExportQueue recovered = queue(crash, after, Runnable::run);
        recovered.attach(() -> {}, 0);
        check("saved".equals(recovered.result().status) && Arrays.equals(Files.readAllBytes(after.file), BYTES),
                "process recovery did not rewrite the full document");
        ExportQueue reopened = queue(crash, after, Runnable::run);
        check("saved".equals(reopened.result().status), "detached page lost its result");
        reopened.acknowledge(reopened.result().id);
        check(queue(crash, after, Runnable::run).result() == null, "acknowledged result reappeared");
        noSnapshots(crash);
        System.out.println("PASS Activity replacement, picker restoration, stale/duplicate requests, partial cleanup, "
                + "existing-file protection, real child JVM death, replay and result acknowledgement");
    }
}
