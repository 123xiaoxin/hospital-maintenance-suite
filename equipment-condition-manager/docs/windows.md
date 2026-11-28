# Windows 安装与运行

需要 Python 3.12 或更新版本。ECM 的核心 HTTP、CSV、SQLite、Modbus TCP 使用标准库；JSON Schema、RTU串口和BACnet是明确版本的依赖。

从 ECM 目录运行：

```powershell
python -m pip install --target .deps -r requirements.txt -r requirements-protocols.txt
python -m ecm.cli init
python -m ecm.cli load-profile --file profiles/examples/simulated_ahu_modbus.json
python -m ecm.cli load-profile --file profiles/examples/simulated_ahu_bacnet.json
```

双击 `启动ECM.cmd`，网页打开 `http://127.0.0.1:8767/`。服务在后台运行；关网页不会停止服务。双击 `停止ECM.cmd` 安全停止。可执行 `scripts/health.ps1` 检查应用标识及健康状态。故障先检查 `data/ecm.log`，停止后重新启动；不自动修改控制器配置。

直接运行方式：

```powershell
python -m ecm.server --port 8767 --db data/ecm.sqlite3
python -m ecm.cli health
python -m ecm.cli collector-start
python -m ecm.cli collector-stop
python -m ecm.cli stop
```

配置文件为 `config/ecm.json`，服务默认只监听 127.0.0.1；当前版本拒绝远程绑定。首次安装没有设备、没有启用来源、没有自动采集。v0.2 从“设备接入与发现”首页导入模拟现场或合法工程副本，核对身份/关系后确认纳入。也可继续手动登记设备及导入 CSV。缺协议依赖会显示具体包与版本，不影响独立设备、CSV 和观察功能。

## v0.2 使用与恢复

模拟验收：选择 Honeywell 模拟现场 → 继续接入 → 核对关系及点表 → 确认纳入 → 勾选仅授权模拟采集 → 读取一轮。发现不启用来源。停止模拟现场后最近工况为过期，恢复后重新读取。关闭或重启服务保留设备、关系、映射和历史，周期采集仍默认关闭。

本机网卡查询需要 Windows 允许本机网络配置读取；拒绝或超时时显示实际错误，不用空列表伪装成功。串口只枚举可用端口；登记波特率、校验位、站号不会打开串口。

SQLite Schema 2 在打开数据库时自动增量迁移。升级前应保存源码和一致性数据库备份。原表和旧 v1 API 保持兼容。

运行概览可下载一致性数据库备份。恢复始终使用新文件，不覆盖现有库：

```powershell
python -m ecm.cli restore --source path/to/ecm-backup.sqlite3 --output data/ecm-restored.sqlite3
python -m ecm.cli --db data/ecm-restored.sqlite3 check
scripts/start.ps1 -Port 18767 -Database data/ecm-restored.sqlite3 -NoBrowser
scripts/stop.ps1 -Port 18767
```

检查恢复库后再受控切换。若回退 v0.1，使用升级前源码 zip 与相配的升级前数据库副本恢复到独立目录；无需清理或改写当前 v0.2 数据库。恢复演练结果见 `docs/v02-recovery.json`。

可选当前用户登录启动：先运行 `scripts/register-startup.ps1` 查看说明；自行加 `-Apply` 注册计划任务，`-Remove -Apply` 移除。任务只启动 API，Collector 默认仍停用。本轮没有为用户更改开机自启动。

旧工作台插件：专用 `ecm-integration.json` 设置生产工作台默认启用，临时测试库默认关闭。用 `$env:ECM_ENABLED='1'` 或 `'0'` 覆盖，再运行旧目录 `python server.py`。`ECM_API_URL` 默认 `http://127.0.0.1:8767`；可显式选择其他本机端口。环境变量只影响新启动的进程。已经运行的旧服务需要停止/重新启动才能加载适配器。生产微信监控应由用户安排受控重启，安装过程不替用户操作桌面。
