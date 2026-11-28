# ECM v0.2 发现、拓扑和模拟 API

服务本机地址 `http://127.0.0.1:8767`。软件版本 0.2.0，兼容原 `/api/v1` 查询和管理接口。外部工作台仅 GET 查询，管理 POST 仍需 `/api/v1/session` 的本机会话、同源访问及 `X-ECM-Token`。

## 接口

| 方法与路径（均以 /api/v1 为前缀） | 内容 |
| --- | --- |
| GET /local-interfaces | Windows 本机网卡 IP、掩码、网关、状态及未打开串口；错误独立返回 |
| GET /discovery/providers | Provider 可用状态、只读边界、不可用原因 |
| POST /discovery/run | `{provider_id, config}`；保存候选批次、原始证据，尚不建立监测档案 |
| GET /discovery/batches | 持久化批次及预览 |
| GET /discovery/records?batch_id=… | 身份状态、依据和候选纳入状态 |
| POST /discovery/batches/{id}/adopt | `{confirm_relationships:false}`；事务中复用稳定身份、设备和点表，默认不授权来源 |
| GET /topology | 节点、独立关系、根引用及分类计数 |
| GET /topology/nodes?kind=… | interface / gateway / channel / controller / equipment / point |
| GET /topology/nodes/{id} | 档案、相关对象、关系、点表、最近工况和四种状态 |
| POST /topology/nodes | 登记/核对档案；稳定 source_key + external_id，证据 evidence 数组 |
| GET、POST /topology/relationships | 类型关系、证据、confirmed / unconfirmed / unknown |
| GET /simulation/status?site_id=… | 模拟器持久化状态，不表示真实硬件在线 |
| POST /simulation/start、/simulation/stop | `{site_id:"honeywell-demo"}`；只改变本机模拟运行状态 |
| POST /simulation/collect | `{site_id:"honeywell-demo",authorized:true}`；仅选取已纳入的该模拟场景来源，启动并读取一轮 |
| GET /engineering/schema | 工程中间格式 JSON Schema |
| GET /engineering/example?format=json 或 csv | 可下载模拟工程样本 |
| GET /honeywell/templates | Honeywell 网关/控制器档案模板，不是 C-Bus 通信驱动 |

所有新增功能复用原设备、测点、来源、采样、观察与资产关联表。纳入的 equipment 引用原 device_id，point 引用原 point_id，因而原趋势、观察及工作台查询契约不变。

## 提供器与配置

- `local_interfaces`：读取本机配置；无扫描、串口打开或工业请求。
- `simulation_honeywell`：`{site_id:"honeywell-demo"}`，仅输出身份与映射，发现不产生采样。
- `offline_import`：`{format:"json",content:"…"}`；CSV 还需稳定 `source_key`。JSON 使用文档内来源标识，冲突拒绝。
- `known_gateway`：明确的 `gateway_id`、`address`、型号、协议及 `channels:[{channel_id,…}]`。信息未经过现场通信验证，保留待识别状态。
- `modbus_known` / `bacnet_known`：`source_key`、`driver_id`、`driver_config` 和中间格式的 `records` / `relationships` / `points`；仅静态校验已知资料，不枚举设备。纳入后来源默认停用且未授权。
- `honeywell_c_bus`：不可用，明确返回缺少正式协议、授权驱动及现场证据的原因。

未经确认的关系不作为已确认设备树父级。未知身份不被整体确认操作改写成已识别；unknown 关系需新增可靠核对依据后才能确认。设备允许多控制器引用，身份不因显示名变化重复生成。

## 采样与状态

四种状态：`registered` 表示档案存在；`discovered` 表示从指定来源取得记录；`online` 表示最近读取通信成功；`condition_valid` 表示至少一个测点具有 good 且非空数值。逐测点质量仍分别显示，部分有效不代表所有测点有效。离线 good 历史可以有效，但不标记在线。

原 latest 响应增加 `data_mode: simulation|offline|online`。模拟停止后 latest 动态显示 stale，保留 stored_quality 和原始采样时间；历史接口保存实际入库质量不改写。暂停时采集器跳过该场景，不用 null/bad 新记录覆盖主动暂停前的最近值。恢复后需采集新样本。

采集器在无启用、授权且已映射的运行来源时拒绝启动。启动 ECM 服务只启动本机 API，不自动启动采集；模拟运行状态可以持久化，周期采集启动仍需要独立操作。
