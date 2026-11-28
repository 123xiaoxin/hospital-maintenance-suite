package com.ecm.fieldcollector;

import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.zip.*;

public class EvidenceAuditTest {
    private static void require(boolean c, String m) { if (!c) throw new AssertionError(m); }
    public static void main(String[] args) throws Exception {
        byte[] data = "hello evidence".getBytes(StandardCharsets.UTF_8);
        String sha = EvidenceIO.copy(new ByteArrayInputStream(data), new ByteArrayOutputStream(), 200).sha256;
        EvidenceIO.verify(new ByteArrayInputStream(data), sha, 200);
        boolean failed = false;
        try { EvidenceIO.verify(new ByteArrayInputStream("wrong".getBytes(StandardCharsets.UTF_8)), sha, 200); }
        catch (IOException expected) { failed = true; }
        require(failed, "corrupted exported bytes must fail verification");
        ByteArrayOutputStream buf = new ByteArrayOutputStream();
        ZipOutputStream zip = new ZipOutputStream(buf);
        zip.putNextEntry(new ZipEntry("original")); zip.write(data); zip.closeEntry();
        zip.putNextEntry(new ZipEntry("info.json")); zip.write("{}".getBytes(StandardCharsets.UTF_8)); zip.closeEntry(); zip.close();
        EvidenceIO.verifyBundle(new ByteArrayInputStream(buf.toByteArray()), sha, 200);
        failed = false;
        try { EvidenceIO.verifyBundle(new ByteArrayInputStream(buf.toByteArray()), "bad hash", 200); }
        catch (IOException expected) { failed = true; }
        require(failed, "bundle corruption must fail verification");
        failed = false;
        try { EvidenceIO.verifyBundle(new ByteArrayInputStream(java.util.Arrays.copyOf(buf.toByteArray(), 15)), sha, 200); }
        catch (IOException expected) { failed = true; }
        require(failed, "truncated bundle must fail verification");
        File root = Files.createTempDirectory("ecm-partials").toFile();
        File temp = new File(root, ".partial-12345678-1234-1234-1234-123456789abc"); temp.mkdir();
        Files.write(new File(temp, "original").toPath(), data);
        File permanent = new File(root, "12345678-1234-1234-1234-123456789abc"); permanent.mkdir();
        Files.write(new File(permanent, "original").toPath(), data);
        File unknown = new File(root, ".partial-22345678-1234-1234-1234-123456789abc"); unknown.mkdir();
        Files.write(new File(unknown, "user-file").toPath(), data);
        EvidenceIO.cleanupPartialDirs(root);
        require(!temp.exists(), "orphan temporary directory removed");
        require(new File(permanent, "original").isFile(), "committed evidence must remain");
        require(new File(unknown, "user-file").isFile(), "unknown content must be preserved");
        System.out.println("PASS: exported content and orphan safety");
    }
}
