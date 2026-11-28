package com.ecm.fieldcollector;
import java.io.*;
import java.nio.charset.StandardCharsets;

public class EvidenceIOTest {
    public static void main(String[] args) throws Exception {
        byte[] input = "independent evidence".getBytes(StandardCharsets.UTF_8);
        ByteArrayOutputStream output = new ByteArrayOutputStream();
        EvidenceIO.Result result = EvidenceIO.copy(new ByteArrayInputStream(input), output, 100);
        require(java.util.Arrays.equals(input, output.toByteArray()), "bytes must be preserved");
        require(result.length == input.length, "length");
        require(result.sha256.equals("61629a44e46a2d651cc2c64ee7f5807021821040b6ecd981cdce61a6dbcd69ad"), "hash");
        try {
            EvidenceIO.copy(new ByteArrayInputStream(input), new ByteArrayOutputStream(), 2);
            throw new AssertionError("large files must be rejected");
        } catch (EvidenceIO.TooLargeException expected) { }
        require(EvidenceIO.safeName("../../report.txt").equals("report.txt"), "path must be removed");
        require(EvidenceIO.safeName("\u0000").equals("未命名文件"), "blank name");
        System.out.println("PASS: copy integrity, size limit, and safe name");
    }
    private static void require(boolean ok, String message) { if (!ok) throw new AssertionError(message); }
}
