param([string]$Tools = '', [switch]$Mapped)
$ErrorActionPreference = 'Stop'
if (!$Mapped -and $PSScriptRoot -match '[^\x00-\x7F]') {
    if ($Tools) { throw '非 ASCII 路径下请使用默认 .toolchain 目录。' }
    $letter = @('X','Y','Z','W','V','U') | Where-Object { !(Test-Path "${_}:\") } | Select-Object -First 1
    if (!$letter) { throw '没有可用的临时驱动器盘符，无法绕过 Android 打包工具的 Unicode 路径限制。' }
    & subst "${letter}:" $PSScriptRoot
    if ($LASTEXITCODE -ne 0) { throw '无法创建临时驱动器映射' }
    try {
        & (Get-Process -Id $PID).Path -NoProfile -File "${letter}:\build.ps1" -Mapped
        if ($LASTEXITCODE -ne 0) { throw '映射路径中的构建失败' }
    } finally { & subst "${letter}:" /D }
    exit 0
}
if (!$Tools) { $Tools = Join-Path $PSScriptRoot '.toolchain' }
Set-Location $PSScriptRoot
$jdk = (Get-ChildItem (Join-Path $Tools 'jdk') -Directory | Select-Object -First 1).FullName
$bt = (Get-ChildItem (Join-Path $Tools 'build-tools') -Directory | Select-Object -First 1).FullName
$android = Join-Path $Tools 'platform\android-35\android.jar'
if (!(Test-Path "$jdk\bin\javac.exe") -or !(Test-Path "$bt\aapt.exe") -or !(Test-Path $android)) { throw '缺少 JDK 17、Android 35 平台或 build tools 35。请先按 README 准备工具。' }
$env:JAVA_HOME = $jdk
$env:PATH = "$jdk\bin;$env:PATH"
New-Item -Force -ItemType Directory build\classes,build\dex,build\test | Out-Null
& "$jdk\bin\javac.exe" --release 8 -encoding UTF-8 -d build\test src\com\ecm\fieldcollector\EvidenceIO.java tests\EvidenceIOTest.java tests\EvidenceAuditTest.java tests\EvidenceDeletionTest.java
if ($LASTEXITCODE -ne 0) { throw '测试编译失败' }
& "$jdk\bin\java.exe" -cp build\test com.ecm.fieldcollector.EvidenceIOTest
if ($LASTEXITCODE -ne 0) { throw '文件处理测试失败' }
& "$jdk\bin\java.exe" -cp build\test com.ecm.fieldcollector.EvidenceAuditTest
if ($LASTEXITCODE -ne 0) { throw '导出及临时文件测试失败' }
& "$jdk\bin\java.exe" -cp build\test com.ecm.fieldcollector.EvidenceDeletionTest
if ($LASTEXITCODE -ne 0) { throw "Evidence deletion test failed" }
& "$jdk\bin\javac.exe" --release 8 -encoding UTF-8 -classpath $android -d build\classes src\com\ecm\fieldcollector\EvidenceIO.java src\com\ecm\fieldcollector\MainActivity.java
if ($LASTEXITCODE -ne 0) { throw '应用编译失败' }
$classes = Get-ChildItem build\classes -Filter '*.class' -Recurse | ForEach-Object FullName
& "$bt\d8.bat" --min-api 23 --lib $android --output build\dex $classes
if ($LASTEXITCODE -ne 0) { throw 'DEX 编译失败' }
& "$bt\aapt.exe" package -f -M AndroidManifest.xml -I $android -F build\unsigned.apk
if ($LASTEXITCODE -ne 0) { throw 'APK 打包失败' }
Push-Location build\dex
try { & "$bt\aapt.exe" add ..\unsigned.apk classes.dex; if ($LASTEXITCODE -ne 0) { throw 'DEX 写入失败' } } finally { Pop-Location }
& "$bt\zipalign.exe" -f 4 build\unsigned.apk build\honeywell-evidence-unsigned.apk
if ($LASTEXITCODE -ne 0) { throw 'APK 对齐失败' }

& "$bt\aapt.exe" dump badging build\honeywell-evidence-unsigned.apk
if ($LASTEXITCODE -ne 0) { throw 'APK 信息检查失败' }
& "$bt\aapt.exe" dump permissions build\honeywell-evidence-unsigned.apk
if ($LASTEXITCODE -ne 0) { throw '权限检查失败' }
Get-FileHash build\honeywell-evidence-unsigned.apk -Algorithm SHA256 | Format-List Algorithm,Hash,Path
