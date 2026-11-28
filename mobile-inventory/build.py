"""Windows: python build.py --prepare installs private build tools, then builds the APK."""

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parent
LOCAL = Path(os.environ["LOCALAPPDATA"])
CACHE = LOCAL / "MaintenanceInventoryBuild"
SIGNING = LOCAL / "MaintenanceInventorySigning"
SDK = CACHE / "sdk"
APK_NAME = "设备盘点-安卓.apk"
RELEASE_CERT_SHA256 = "eb485feca9224ea4b4221f7561e06c9559a381541185062d055b71be0320e84c"
SHARED_FILES = (
    "unit-drawing.js", "cabinet-view.js", "cabinet-view.css", "jk35-valve.js", "unit-points.json",
    "jk35-circuit.html", "jk35-circuit.js", "jk35-circuit.css",
)
TOOL_ARCHIVES = (
    ("https://dl.google.com/android/repository/platform-35_r02.zip",
     "0988cacad01b38a18a47bac14a0695f246bc76c1b06c0eeb8eb0dc825ab0c8e0",
     SDK / "platforms/android-35", "android.jar"),
    ("https://dl.google.com/android/repository/build-tools_r35_windows.zip",
     "5753c679a1b90bcf6fbc9945a2ce39dfb9e74f1df0831a1e1866ae5b594326f0",
     SDK / "build-tools/35.0.0", "aapt2.exe"),
    ("https://aka.ms/download-jdk/microsoft-jdk-17.0.21.1-windows-x64.zip",
     "a07e270f86aec056d9c2acf981eb64a38e30814dacfadbc5f80f31c55d5a4427",
     CACHE / "jdk", "bin/javac.exe"),
    ("https://registry.npmjs.org/@esbuild/win32-x64/-/win32-x64-0.25.12.tgz",
     "c77076b48f96323cae6257bd515e5ea96ecf38ab8f7fa34364d4fc4ae5905b74",
     CACHE / "esbuild", "esbuild.exe"),
)


def run(*args, **kwargs):
    return subprocess.run([str(arg) for arg in args], check=True, **kwargs)


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def prepare_tools():
    CACHE.mkdir(parents=True, exist_ok=True)
    for url, expected, destination, marker in TOOL_ARCHIVES:
        if (destination / marker).is_file():
            continue
        archive = CACHE / url.rsplit("/", 1)[1]
        with tempfile.TemporaryDirectory(dir=CACHE) as directory:
            stage = Path(directory)
            if not archive.is_file() or digest(archive) != expected:
                temp_file = stage / "download.zip"
                run("curl.exe", "-fsSL", "--retry", "3", "--connect-timeout", "15", "--max-time", "1800",
                    url, "-o", temp_file)
                if digest(temp_file) != expected:
                    raise RuntimeError(f"校验未通过：{archive.name}")
                temp_file.replace(archive)
            extracted = stage / "unpacked"
            if archive.suffix == ".tgz":
                home = extracted / "package"
                home.mkdir(parents=True)
                with tarfile.open(archive, "r:gz") as package:
                    with package.extractfile("package/esbuild.exe") as src, (home / marker).open("wb") as out:
                        shutil.copyfileobj(src, out)
            else:
                with zipfile.ZipFile(archive) as z:
                    z.extractall(extracted)
            home = next((p for p in extracted.iterdir() if (p / marker).is_file()), None)
            if not home:
                raise RuntimeError(f"官方工具包结构异常：{archive.name}")
            destination.parent.mkdir(parents=True, exist_ok=True)
            home.rename(destination)


def signing_environment(keytool):
    keystore = SIGNING / "inventory.p12"
    credential = SIGNING / "inventory.dpapi"
    if not keystore.is_file() or not credential.is_file():
        raise RuntimeError("缺少已发布版本的签名私钥或 DPAPI 凭据。请从原 Windows 用户配置恢复后重试。")
    env = os.environ.copy()
    # Windows PowerShell must discover its own security module when started from PowerShell 7.
    env.pop("PSMODULEPATH", None)
    secret_var = "INVENTORY_RELEASE_PASSWORD"
    ps = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command"]
    env["INVENTORY_PROTECTED_PASSWORD"] = credential.read_text(encoding="ascii").strip()
    recovered = run(*ps, "$ErrorActionPreference='Stop'; "
                    "$p=ConvertTo-SecureString $env:INVENTORY_PROTECTED_PASSWORD; "
                    "[PSCredential]::new('inventory',$p).GetNetworkCredential().Password",
                    env=env, capture_output=True).stdout.strip()
    env[secret_var] = recovered.decode("ascii")
    del env["INVENTORY_PROTECTED_PASSWORD"]
    public_cert = run(keytool, "-exportcert", "-alias", "inventory", "-storepass:env", secret_var,
                      "-keystore", keystore, env=env, capture_output=True).stdout
    if hashlib.sha256(public_cert).hexdigest() != RELEASE_CERT_SHA256:
        raise RuntimeError("私钥证书与已发布的设备盘点应用不匹配，已停止续版构建。")
    return keystore, env


def include_older_webviews(assets):
    # Android 8 can ship WebView 58. Keep the native ES modules for updated WebViews
    # and provide a bundled equivalent for engines predating optional chaining/Object.hasOwn.
    executable = CACHE / "esbuild/esbuild.exe"
    if not executable.is_file():
        raise RuntimeError("缺少旧版 WebView 兼容编译器，请运行 python build.py --prepare。")
    polyfills = ("if(!Object.hasOwn)Object.hasOwn=function(o,k){return Object.prototype.hasOwnProperty.call(o,k)};"
                 "if(!Element.prototype.replaceChildren)Element.prototype.replaceChildren=function(){"
                 "while(this.firstChild)this.removeChild(this.firstChild);"
                 "for(var i=0;i<arguments.length;i++)this.append(arguments[i])};")
    for page, script in (("index", "app"), ("jk35-circuit", "jk35-circuit")):
        html = assets / (page + ".html")
        original = html.read_text(encoding="utf-8")
        source = '<script type="module" src="./' + script + '.js"></script>'
        if source not in original:
            raise RuntimeError(f"{html.name} 的入口脚本格式发生变化")
        fallback = script + "-compat.js"
        run(executable, "./" + script + ".js", "--bundle", "--target=chrome58", "--format=iife",
            "--charset=utf8", "--legal-comments=inline", "--banner:js=" + polyfills,
            "--outfile=" + fallback, cwd=assets)
        # Dynamic scripts can execute before parsing finishes. Both entries access DOM nodes on load.
        loader = ("<script>document.addEventListener('DOMContentLoaded',function(){"
                  "var s=document.createElement('script');"
                  "if(typeof Object.hasOwn==='function'&&'noModule' in s){s.type='module';s.src='./"
                  + script + ".js'}else{s.src='./" + fallback + "'}"
                  "function ready(){if(window.InventoryAndroid&&typeof window.InventoryAndroid.appReady==="
                  "'function')window.InventoryAndroid.appReady()}s.onload=ready;"
                  "window.addEventListener('pageshow',ready);"
                  "document.head.appendChild(s)"
                  "});</script>")
        html.write_text(original.replace(source, loader, 1), encoding="utf-8")


def build(work, output, unsigned=False):
    sdk = SDK
    if not (sdk / "build-tools/35.0.0/aapt2.exe").is_file():
        sdk = Path(os.environ.get("ANDROID_SDK_ROOT") or os.environ.get("ANDROID_HOME") or sdk)
    jdk = CACHE / "jdk/bin"
    if not (jdk / "javac.exe").is_file() and os.environ.get("JAVA_HOME"):
        jdk = Path(os.environ["JAVA_HOME"]) / "bin"
    java = jdk / "java.exe"
    platform = sdk / "platforms/android-35/android.jar"
    tools = sdk / "build-tools/35.0.0"
    for path in (java, jdk / "javac.exe", jdk / "keytool.exe", platform, tools / "aapt2.exe",
                 tools / "zipalign.exe", tools / "lib/d8.jar", tools / "lib/apksigner.jar"):
        if not path.is_file():
            raise RuntimeError(f"缺少 {path}。可运行 python build.py --prepare。")

    shutil.copytree(ROOT / "android", work / "android")
    assets = work / "assets"
    shutil.copytree(ROOT / "web", assets)
    shared = ROOT.parent / "wechat-maintenance-monitor/web"
    for name in SHARED_FILES:
        shutil.copy2(shared / name, assets / name)
    for name in ("index.html", "app.js", "app.css", "store.js"):
        if not (assets / name).is_file():
            raise RuntimeError(f"缺少离线资产 {name}")
    include_older_webviews(assets)
    classes = work / "classes"
    dex = work / "dex"
    classes.mkdir()
    dex.mkdir()
    run(tools / "aapt2.exe", "compile", "--dir", "android/res", "-o", "resources.zip", cwd=work)
    run(tools / "aapt2.exe", "link", "-o", "base.apk", "-I", platform, "--manifest",
        "android/AndroidManifest.xml", "-A", "assets", "resources.zip", cwd=work)
    java_files = sorted((work / "android/src").rglob("*.java"))
    run(jdk / "javac.exe", "-encoding", "UTF-8", "--release", "8",
        "-classpath", platform, "-d", classes, *java_files)
    with zipfile.ZipFile(work / "classes.jar", "w") as jar:
        for file in sorted(classes.rglob("*.class")):
            jar.write(file, file.relative_to(classes).as_posix())
    run(java, "-cp", tools / "lib/d8.jar", "com.android.tools.r8.D8",
        "--release", "--min-api", "26", "--lib", platform, "--output", dex, work / "classes.jar")
    with zipfile.ZipFile(work / "base.apk", "a") as package:
        package.writestr(zipfile.ZipInfo("classes.dex"), (dex / "classes.dex").read_bytes(),
                         compress_type=zipfile.ZIP_DEFLATED)
    run(tools / "zipalign.exe", "-f", "4", "base.apk", "aligned.apk", cwd=work)
    artifact = work / "aligned.apk"
    if not unsigned:
        keystore, env = signing_environment(jdk / "keytool.exe")
        signer = [java, "-jar", tools / "lib/apksigner.jar"]
        run(*signer, "sign", "--ks", keystore, "--ks-key-alias", "inventory",
            "--ks-pass", "env:INVENTORY_RELEASE_PASSWORD", "--v4-signing-enabled", "false",
            "--out", "signed.apk", "aligned.apk", cwd=work, env=env)
        report = run(*signer, "verify", "--verbose", "--print-certs", "signed.apk", cwd=work,
                     capture_output=True).stdout.decode("utf-8")
        actual = re.findall(r"^Signer #\d+ certificate SHA-256 digest: ([0-9a-f]+)\s*$", report, re.MULTILINE)
        if actual != [RELEASE_CERT_SHA256] or not all(
                f"Verified using v{n} scheme (APK Signature Scheme v{n}): true" in report for n in (2, 3)):
            raise RuntimeError("APK 的正式签名或 V2/V3 验证失败。")
        print(report, end="")
        artifact = work / "signed.apk"
    run(tools / "zipalign.exe", "-c", "4", artifact, cwd=work)
    with zipfile.ZipFile(artifact) as apk:
        for file in assets.rglob("*"):
            if file.is_file() and apk.read("assets/" + file.relative_to(assets).as_posix()) != file.read_bytes():
                raise RuntimeError(f"打包后的资产不一致：{file.name}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=output.parent, prefix="inventory-", suffix=".tmp", delete=False) as temp:
        stage = Path(temp.name)
    try:
        shutil.copyfile(artifact, stage)
        stage.replace(output)
    finally:
        stage.unlink(missing_ok=True)
    print(f"APK {output}\nSHA-256 {digest(output)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="构建并验证可离线使用的设备盘点 APK")
    parser.add_argument("--prepare", action="store_true", help="下载校验官方工具并解压到当前用户缓存")
    parser.add_argument("--unsigned", action="store_true", help="构建对齐的未签名 APK，可使用自己的签名密钥")
    parser.add_argument("--output", type=Path)
    opts = parser.parse_args()
    if opts.prepare:
        prepare_tools()
    with tempfile.TemporaryDirectory(prefix="inventory-apk-") as temporary:
        filename = "设备盘点-未签名.apk" if opts.unsigned else APK_NAME
        build(Path(temporary), opts.output or (ROOT / "交付" / filename), unsigned=opts.unsigned)
