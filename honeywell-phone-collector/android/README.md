# 霍尼韦尔现场资料 · 手工离线版

用系统文件选择器导入手机上已有的报告、记录或照片。在“数据出口”或“通信记录”分类下，可以填写机组、来源和采集时间。每份文件上限 100 MB。应用将文件和备注保存到自己的私有目录，导入时记录文件大小与 SHA-256。应用记录的导入时间是手机保存副本的时间。

每条资料可以导出原文件，或导出含 `original`（原始字节）和 `info.json`（文件名、分类、备注、来源、导入时间、大小、SHA-256）的 ZIP。应用会尝试读回已导出的原件字节并核对哈希。如果文件提供方不支持读回，界面会提示手动核对。删除操作作用于选中的应用内副本，卸载应用前请先导出需要保留的资料。

本目录为手工文件收集版本。Android 清单无需网络、USB 或存储权限，读写范围由系统文件选择器提供。最低 Android 6（API 23），目标 API 35。

## Windows 本地构建

准备 JDK 17、Android SDK Platform 35 和 Build Tools 35。将已安装的工具按以下目录结构放入本目录下的 `.toolchain`，也可以使用目录联接。编译脚本使用本机工具离线运行。

```text
.toolchain/
  jdk/<JDK 目录>/bin/javac.exe
  platform/android-35/android.jar
  build-tools/<Build Tools 目录>/aapt.exe
```

运行 `.\build.ps1`。脚本先执行文件复制校验、导出校验和删除保护三组测试，再编译并生成已对齐的 `build/honeywell-evidence-unsigned.apk`。使用仅含 ASCII 字符的项目路径时，也可通过 `-Tools` 指定另一处同样结构的工具目录。

安装前，使用 Android SDK 的 `apksigner` 和自己的 Android 签名密钥签名。在本目录执行以下命令，把尖括号内容替换为本机路径。密码通过交互提示输入。

```powershell
apksigner sign --ks "<签名密钥路径>" --out build/honeywell-evidence.apk build/honeywell-evidence-unsigned.apk
apksigner verify --verbose build/honeywell-evidence.apk
```

手工离线版使用独立包名 `com.ecm.fieldcollector.offline`，可以与原 USB 实验版并存。两者的应用私有资料分别保存。覆盖更新离线版需要与已装离线版相同的签名。
