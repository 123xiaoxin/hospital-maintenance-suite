# ECM 设备工况管理器 · DSH 扩展版

Windows 本机 Python + SQLite + Web 独立工况管理器，默认 **http://127.0.0.1:8767/**。本轮多厂商版在原代码和数据库上升级，默认首页为“设备接入与发现”。支持 Honeywell、Siemens 两套模拟现场、Kepware Tag CSV、WinCC 中间变量表、人工语义审核和本机加密 OPC UA 只读实验。原 CSV、历史曲线、质量、观察验证、配置包及工作台插件继续可用。

双击 [启动ECM.cmd](启动ECM.cmd) 开始使用；关闭网页后服务继续运行。[停止ECM.cmd](停止ECM.cmd) 安全停止。首次使用没有虚构现场设备或数据，采集默认关闭。

```powershell
python -m pip install --target .deps -r requirements.txt -r requirements-protocols.txt -r requirements-opc.txt
python -m ecm.cli init
python -m ecm.server
```

设备型号配置与实例 IP/COM 分离。Modbus TCP/RTU仅使用四个只读功能码；BACnet/IP按已知对象读取，不默认发现。模拟测试与真实现场验证分开记录。

首页选择“模拟 Honeywell BNA-2CS / XL50 现场”并继续接入，预览后核对关系、确认纳入，再勾选模拟授权并读取工况，即可查看 5 台设备的 35 个测点与历史。此场景没有物理通信。真实 C-Bus 在线接口仍不可用；Quick Builder、ODBC、OPC 等需合法样本与正式读取资料。

选择 Siemens / Kepware / WinCC 模拟场景可发现 2 通道、2 控制器、LabUnitA/LabUnitB 和 8 个原始 Tag。工程页提供 Kepware/WinCC 示例下载与 UTF-8/GBK 上传、列映射、上下文、预览和人工确认。导入的逻辑分组不证明物理控制关系。可明确授权将已纳入 Tag 附加本机内存模拟，再读取、查看历史。VD100/Float 默认未知语义和单位；详情页保存审核人及证据后创建新映射版本，旧历史不改写。good 不代表物理含义已验证。

模拟清理仅作用于指定自有场景，须停止采集并明确确认；已有观察、验证、其他来源或工作台资产关联时拒绝清理。OPC UA 只连接数字回环地址的测试服务器，默认要求证书和 Basic256Sha256/SignAndEncrypt。真实医院连接不启用，OPC DA 仅独立 Mock 桥契约。实际 KEPServerEX、DCOM、WinCC 原生工程与 Honeywell C-Bus 未通过现场验收。

独立演示库可运行 `python scripts/load_multivendor_simulation.py`，默认写入 `data/demo-multivendor.sqlite3`，然后 `python -m ecm.server --port 8768 --db data/demo-multivendor.sqlite3`。重复载入不会重复建设备/测点，新增采样进入原历史层。原 `data/ecm.sqlite3` 不受默认演示脚本影响。

原工作台继续在8766端口，插件通过HTTP GET访问ECM；ECM离线显示服务不可用，工单和日志仍可用。旧数据表和原接口保留用于回滚，插件启用后工况修改进入ECM独立页面。

- [Windows安装与启动](docs/windows.md)
- [架构与数据所有权](docs/architecture.md)
- [API契约](docs/api.md)
- [设备接入](docs/onboarding.md)
- [迁移与回滚](docs/migration.md)
- [驱动与配置包规范](docs/drivers.md)
- [发现与拓扑 API](docs/v02-api.md)
- [多厂商导入](docs/multivendor-import.md)
- [OPC 测试环境](docs/opc-adapters.md)

上面的安装命令包含 OPC 测试依赖。`requirements-opc-v03.txt` 为历史实验使用的独立版本清单。测试前在当前目录运行下列命令。

```powershell
New-Item -ItemType Directory -Force .test-temp | Out-Null
python -m unittest discover -s tests -v
```

本源码包保留模拟示例。现场工程资产、台账、报文及依赖这些资料的历史验收脚本仅在本地保存。

此版本还提供 Honeywell 离线工程导入与本机模拟监控。运行 `python scripts/start_honeywell_lab.py` 可启动独立实验服务，浏览器地址为 <http://127.0.0.1:8771/#honeywell-live>。离线工程入口为 `python scripts/start_honeywell_h2.py`。
