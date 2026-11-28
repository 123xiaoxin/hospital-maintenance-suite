# 医院设备维保软件套件

这套软件用于在手机上盘点设备、在电脑上复核盘点结果，以及跟踪设备状态、待办和维保工单。桌面程序使用本机数据。新安装从空台账开始，可以用随附的示例熟悉流程。

## 从哪儿开始

1. **电脑上打开整合工作台。** 在 Windows 上安装 Python 3.12，在 `wechat-maintenance-monitor` 目录运行 `python -m pip install -r requirements.txt`，然后双击 `启动整合工作台.cmd`。浏览器打开后即可登记设备、查看机组巡检图和处理待办。[工作台说明](wechat-maintenance-monitor/README.md)
2. **手机上登记设备。** 在 Android 8.0 或以上系统安装设备盘点 APK，登记设备、填写部件状态，再导出 JSON 文件。[下载安装包](https://github.com/123xiaoxin/hospital-maintenance-suite/releases/download/snapshot-2026-11-28/mobile-inventory-1.0.2.apk) · [手机操作与构建说明](mobile-inventory/README.md)
3. **回到电脑复核。** 将手机导出的 JSON 传到电脑，在工作台的“设备盘点”页预览并合并。手机和电脑都修改过的字段会列为“待核对”，供逐项确认。

## 项目目录

| 目录 | 用途 |
| --- | --- |
| [wechat-maintenance-monitor](wechat-maintenance-monitor/) | 整合工作台，包含设备台账、巡检图、微信收件箱、待办与工单。微信群和昵称在本机配置。 |
| [mobile-inventory](mobile-inventory/) | 安卓离线设备盘点、部件标注、JSON 导出和 APK 构建。|
| [equipment-condition-manager](equipment-condition-manager/) | 设备状态管理（ECM）主版，包含设备和点位管理、数据导入及工作台适配器。|
| [equipment-condition-manager-dsh](equipment-condition-manager-dsh/) | 独立的 DSH 开发版本，保留其设备工程和运行状态处理功能。|
| [maintenance-app](maintenance-app/) | 较早的 Node.js 本地维保工作台，可独立运行，也可用于查看 CSV 曲线和异常记录。|
| [honeywell-phone-collector](honeywell-phone-collector/) | [安卓手工离线版](honeywell-phone-collector/android/README.md) 用于归档选定文件并校验导出。[Windows 文件交接](honeywell-phone-collector/win7/README.md) 工具可生成文件副本和 SHA-256 校验清单。|
| [机组资料](机组资料/) | 通用、水冷和直膨机组的巡检参考图。|
| [AHU 模块化原理图](AHU模块化原理图/README.md) | 用示例端点生成 SVG 图纸和可查线号的离线 HTML 图册。|
| [scripts](scripts/) | 本地设备管理数据备份工具。|

## 下载和数据范围

[GitHub Releases](https://github.com/123xiaoxin/hospital-maintenance-suite/releases) 提供完整 ZIP 和两个独立 APK。完整 ZIP 包含这份源码、文档、通用巡检图、设备盘点和现场资料安装包。解压后请保留各模块的相对目录，整合工作台会从同级设备状态管理目录加载适配器。

现场资料 APK 为手工离线版，使用独立包名和开发测试签名，可与原 USB 实验版并存。在 Android 6 或以上系统中，用户通过系统文件选择器逐个选择要归档的文件。[下载现场资料手工离线版](https://github.com/123xiaoxin/hospital-maintenance-suite/releases/download/snapshot-2026-11-28/field-collector-offline-0.6.apk)

仓库使用示例配置和教学图。生产数据库、微信群记录、联系人、现场照片、实测点表、抓包、原始工程备份和签名密钥均保留在原工作目录。教学端子编号仅用于演示软件操作。各模块的启动方式、配置和测试命令见对应目录。
