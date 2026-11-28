package com.ecm.fieldcollector;

import java.io.File;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.charset.StandardCharsets;

public class EvidenceDeletionTest {
    private static final String A = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa";
    private static final String B = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb";
    public static void main(String[] args) throws Exception {
        File temp = Files.createTempDirectory("ecm-delete-test").toFile();
        File root = new File(temp, "evidence");
        require(root.mkdir(), "create root");
        File originalOutside = new File(temp, "outside.txt");
        Files.write(originalOutside.toPath(), "original outside app".getBytes(StandardCharsets.UTF_8));
        File first = makeRecord(root, A);
        File second = makeRecord(root, B);
        try {
            EvidenceIO.deleteRecord(root, "../outside.txt");
            throw new AssertionError("path traversal must be rejected");
        } catch (IOException expected) { }
        require(originalOutside.isFile(), "outside file preserved");
        EvidenceIO.deleteRecord(root, A);
        require(!first.exists(), "selected record removed");
        require(new File(second, "original").isFile(), "other record preserved");
        require(originalOutside.isFile(), "external original preserved");
        File unexpected = new File(second, "unknown");
        Files.write(unexpected.toPath(), new byte[]{1});
        try {
            EvidenceIO.deleteRecord(root, B);
            throw new AssertionError("unknown content must be preserved");
        } catch (IOException expected) { }
        require(unexpected.isFile() && new File(second, "original").isFile(), "unknown and original preserved");
        System.out.println("PASS: selective deletion and external file protection");
    }
    private static File makeRecord(File root, String id) throws Exception {
        File dir = new File(root, id);
        require(dir.mkdir(), "create record");
        Files.write(new File(dir, "original").toPath(), new byte[]{1, 2, 3});
        Files.write(new File(dir, "info.json").toPath(), "{}".getBytes(StandardCharsets.UTF_8));
        return dir;
    }
    private static void require(boolean ok, String text) { if (!ok) throw new AssertionError(text); }
}
