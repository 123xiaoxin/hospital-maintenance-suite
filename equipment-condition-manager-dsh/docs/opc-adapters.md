# OPC 适配器与本机隔离实验

本次实现 OPC UA 只读客户端，并使用真实 `asyncua` 本机服务器测试加密会话和读取服务。OPC DA 是独立 Mock 桥契约，未调用 Windows COM，也未连接 Kepware、WinCC 或医院生产设备。模拟结果不等同于现场兼容验收。

## 能力与边界

`ecm.adapters.AdapterRegistry` 提供统一能力目录，声明 `supports_discovery/import/read/subscribe`、`read_only`、`verification_scope`、`production_enabled`。目录不触发连接。当前所有条目 `read_only=true`、`production_enabled=false`，全部订阅能力明确不支持。UA 的发现能力仅指显式 NodeId 下的受控浏览，既不广播也不搜索端点。

| 适配器 | 本地实现 | 生产状态 |
| --- | --- | --- |
| `opc_ua` | 真实 TCP/UA 加密会话、显式 NodeId 读取、有界浏览 | BLOCKED，只允许 `simulation=true` 和数字 `127.0.0.1` |
| `opc_da` | 独立值/质量/时间 Mock 桥 | BLOCKED，无 COM/DCOM 实现 |
| 既有 Modbus/BACnet | 复用原只读驱动 | 现场未验证，沿用显式授权闸门 |

UA 默认要求 `Basic256Sha256`、`SignAndEncrypt`、显式服务器信任证书和匹配的客户端证书/私钥。客户端连接前检查证书有效期、ApplicationUri、用途、RSA 至少 2048 位、签名摘要至少 SHA-256，服务器证书还必须包含 `127.0.0.1` IP SAN。会话校验服务器证书 SHA-256 指纹和返回的 ApplicationUri。不执行自动信任、不读取未指定端点、不从服务器下载证书后直接信任，不自动降级安全策略。

`NoSecurity` 仅当 `simulation=true`、`allow_insecure_lab=true`、`security_policy='NoSecurity'`、`security_mode='None'` 同时显式指定时可用于本机故障实验；不是默认配置。真实/远程 OPC UA 连接在创建客户端前拒绝。

适配器没有 Write、Call 或 PLC 控制 API。实验服务器变量也不向客户端开放写入。服务器内部设置固定模拟值只用于初始化实验地址空间。

## 安装与启动

在 ECM 项目目录运行，依赖仅安装到项目 `.deps`：

```powershell
python -m pip install --target .deps -r requirements-opc.txt
python scripts/opc_lab_server.py --directory .test-temp/opc-lab --manifest .test-temp/opc-lab/manifest.json
```

服务器只监听随机本机端口。清单返回 `root_node_id`、`source_config`、6 个样例点位的映射，可以将 `source_config` 用作 ECM `driver_id='opc_ua'` 的模拟源配置。默认不固定占用 4840 或现有 ECM 端口；如需要可显式传 `--port`。`--duration 10` 用于自动结束实验。

生成的服务器与客户端证书有效期 7 天，私钥是一次性实验材料。目录在 `.test-temp`，不会进入版本控制。实验服务器重启复用已有证书，证书过期时应清理隔离实验目录后重新生成，再明确更新 ECM 信任配置，不会自动接受新证书。不要把这些证书或私钥用于生产部署。

## 驱动契约

`OPCUADriver(DeviceDriver)` 沿用 `async connect/read_points/health_check/disconnect`。典型配置由实验清单生成：

```json
{
  "simulation": true,
  "endpoint": "opc.tcp://127.0.0.1:4840/ecm/lab/",
  "timeout": 3,
  "security_policy": "Basic256Sha256",
  "security_mode": "SignAndEncrypt",
  "server_application_uri": "urn:ecm:local-lab:server",
  "server_certificate": "<实验目录>/server.der",
  "client_certificate": "<实验目录>/client.der",
  "client_private_key": "<实验目录>/client-key.pem",
  "confirmed_node_ids": ["ns=2;s=ECM.Zero", "ns=2;s=ECM.False"]
}
```

测点地址位于 `point.mapping.node_id`；只能读取配置中已明确确认的 NodeId，未知 NodeId 返回 `quality=bad`。NodeId 确认不是物理语义确认：适配器不会把 Float/`VD100` 猜成温度，不自动填单位。数字归一化仅采用明确 `scale/offset`，保留 `raw_value`、`raw_type` 和 `mapping_version`。

`browse(root_node_id, max_depth=2, max_nodes=100)` 必须提供显式根 NodeId；深度范围 0–5，节点范围 1–500，并对整个操作限时。向服务器请求引用时也限制数量；不追随外部服务器 ExpandedNodeId，不继续扩大分页，返回 `truncated`。返回浏览信息始终 `SIMULATED/UNVERIFIED`，需独立审核后才能建档。

采样保留原始 Boolean `false` 和数值 `0`。Boolean 的标准化数值为 0/1，可写入原采样层。UA StatusCode 映射 `good/uncertain/bad`，Bad 标准化值为空；实验 UA 服务器在 Bad 响应中省略原始 Value，因此原始值也诚实为空，不能补成最后正常值。驱动返回来源时间、服务器时间（有则 UTC，无则为空）、状态码及 `sample_origin='SIMULATED'`。当前 SQLite/API 历史持久化原值、raw_type、来源时间、观察/入库时间、归一化质量、来源与采样时语义；服务器时间与完整 UA/DA 状态码暂仅在驱动返回，不宣称已归档。未知类型、非有限值或错误缩放返回 Bad，而不伪造单位或数字。

读取/连接超时或真实断线返回错误，关闭会话；下一次 Collector 周期重新连接同一明确端点。重试与退避由现有 Collector 控制，客户端不自启动扫描或无限重连。实验测试执行服务器停止、坏质量读取、服务器重启、证书不变重新连接和新时间戳读取。

`OPCDABridgeDriver` 的 `mapping.item_id` 只匹配完整显式 Item ID。`mock_items` 每项带 `raw_value/raw_type/quality/source_timestamp`，quality 为 OPC DA 质量字；高两位 `0xC0/0x40/0x00` 映射 Good/Uncertain/Bad。源时间可为空，非空必须有时区。`health_check` 明确返回 `bridge_mode='mock'`、`com_dcom_status='BLOCKED'`。

## 自动化验证与未验证项

```powershell
$env:PYTHONUTF8 = '1'
$env:TEMP = Join-Path (Get-Location) '.test-temp'
$env:TMP = $env:TEMP
python -m unittest discover -s tests -p test_opc_adapters.py -v
```

覆盖真实加密通信、False/0、质量/UTC 来源时间、未知类型、受控浏览上限、未确认 NodeId、原生客户端写入拒绝、错误/过期证书、URI 错误、错误策略、真实无响应 TCP 超时、服务器中断/重启/重新连接，以及 DA 独立 Mock 的值/质量/时间/断开/超时。负向证书/策略测试的 `asyncua` 日志会包含预期解密或策略拒绝，不应把这些预期拒绝解释为生产兼容成功。

真实 Kepware/WinCC OPC UA、用户所用 OPC DA，以及 32/64 位、ProgID、DCOM、账户、许可证、权限、故障恢复均保持 BLOCKED。后续需要授权隔离 Windows 测试机、厂商允许的只读账号、明确端点/信任证书/Item ID、对应版本与位数，以及明确维护窗口。当前没有创建 `Kepware.KEPServerEX.V6` COM 实例，没有改生产 UA 设置、证书或 DCOM 权限。

## 官方依据

锁定 `asyncua==2.0.1` 并按已安装官方源码验证实际 API，使用 `Client.set_security`、证书校验回调、`read_data_value(raise_on_bad_status=False)` 和有界 `BrowseParameters`。其接口定义见 [asyncua 客户端官方文档](https://opcua-asyncio.readthedocs.io/en/latest/api/asyncua.client.html)、[Node 官方文档](https://opcua-asyncio.readthedocs.io/en/latest/api/asyncua.common.html)；版本与变更见 [官方发布记录](https://github.com/FreeOpcUa/opcua-asyncio/releases)，证书与会话处理见 [官方 Client 源码](https://github.com/FreeOpcUa/opcua-asyncio/blob/v2.0.1/asyncua/client/client.py)。
