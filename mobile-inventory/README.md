# 安卓设备盘点

[下载安卓安装包](https://github.com/123xiaoxin/hospital-maintenance-suite/releases/download/snapshot-2026-11-28/mobile-inventory-1.0.2.apk) 支持 Android 8.0 及以上。版本 1.0.2 沿用原应用签名，原 1.0.0、1.0.1 用户可直接覆盖安装。安装包使用教学用水阀示意图。下载完整交付 ZIP 后，也可在 `mobile-inventory/交付/设备盘点-安卓.apk` 找到同一安装包。

在手机上新建设备，按机组类型登记风路、控制柜和仪表，再在点位上填写状态与备注。将“导出文件”生成的 JSON 传至电脑，在桌面工作台“设备盘点”页选择导入。设备已有台账编号时，建议两端使用相同编号。手机的设备和草稿保存在应用内，卸载会清除本机数据。

## 从源码构建

Windows x64 需要 Python 3.12。保留本目录与同级 `wechat-maintenance-monitor` 的目录关系。在本目录运行：

~~~powershell
python build.py --prepare --unsigned
~~~

构建脚本按固定 SHA-256 下载并校验 JDK、Android SDK 和 esbuild，生成已对齐的 `交付/设备盘点-未签名.apk`。自行分发时使用 Android SDK 的 `apksigner` 和自己的密钥签署。Android 仅允许同签名应用覆盖升级。发布维护者持有原签名凭据时可运行 `python build.py` 生成、校验正式包。

## 本机回归

准备工具后，在本目录运行 `python tests/test_native_export.py` 验证原生导出队列及签名身份检查。在源码检出目录测试已发布的 APK 时，先将安装包保存到 `交付/设备盘点-安卓.apk`。安装相邻 `maintenance-app` 的开发依赖和 Microsoft Edge 后，运行 `node tests/editor-smoke.mjs 交付/设备盘点-安卓.apk` 与 `node tests/transfer-smoke.mjs 交付/设备盘点-安卓.apk` 可检查网页编辑和手机到电脑的合并流程。
