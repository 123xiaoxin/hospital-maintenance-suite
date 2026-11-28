"""Run with python mobile-inventory/tests/test_native_export.py on the Windows build machine."""

import os
from pathlib import Path
import runpy
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
BUILD = runpy.run_path(str(ROOT / "build.py"))
JDK = BUILD["CACHE"] / "jdk/bin"
RUN = BUILD["run"]


class NativeExportTests(unittest.TestCase):
    def test_lifecycle(self):
        with tempfile.TemporaryDirectory(prefix="inventory-native-") as stage:
            work = Path(stage)
            classes = work / "classes"
            classes.mkdir()
            RUN(JDK / "javac.exe", "--release", "8", "-encoding", "UTF-8", "-d", classes,
                ROOT / "android/src/cn/weibao/inventory/ExportQueue.java", ROOT / "tests/ExportQueueRegression.java")
            RUN(JDK / "java.exe", "-cp", classes, "cn.weibao.inventory.ExportQueueRegression", work)

    def test_missing_and_wrong_signing_identity(self):
        signing = BUILD["signing_environment"]
        with tempfile.TemporaryDirectory(prefix="inventory-test-key-") as stage:
            private = Path(stage)
            original = signing.__globals__["SIGNING"]
            signing.__globals__["SIGNING"] = private
            try:
                with self.assertRaisesRegex(RuntimeError, "缺少"):
                    signing(JDK / "keytool.exe")
                self.assertEqual(list(private.iterdir()), [])
                # An unrelated test certificate with the expected alias must still be refused.
                env = dict(os.environ, INVENTORY_TEST_CREDENTIAL="synthetic-fixture-password")
                env.pop("PSMODULEPATH", None)
                protected = RUN("powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                                "$ErrorActionPreference='Stop'; ConvertTo-SecureString "
                                "$env:INVENTORY_TEST_CREDENTIAL -AsPlainText -Force | ConvertFrom-SecureString",
                                env=env, capture_output=True).stdout.strip()
                (private / "inventory.dpapi").write_bytes(protected)
                RUN(JDK / "keytool.exe", "-genkeypair", "-storetype", "PKCS12", "-alias", "inventory",
                    "-keystore", private / "inventory.p12", "-storepass:env", "INVENTORY_TEST_CREDENTIAL",
                    "-keyalg", "RSA", "-keysize", "2048", "-validity", "5", "-dname", "CN=Test Fixture",
                    capture_output=True, env=env)
                with self.assertRaisesRegex(RuntimeError, "不匹配"):
                    signing(JDK / "keytool.exe")
            finally:
                signing.__globals__["SIGNING"] = original


if __name__ == "__main__":
    unittest.main()
