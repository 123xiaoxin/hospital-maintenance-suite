# 多厂商模型与接口

本轮在旧 schema 1/2 上增量增加 schema 3。旧表、主键、外部资产关联、CSV、观察和历史采样不重建。迁移只增加以下表：

| 表 | 用途 | 不变量 |
| --- | --- | --- |
| source_imports | 文件哈希、编码、适配器、批次、原始字段与警告索引 | 预览不建资产；确认事务失败不部分建档 |
| point_semantics | 每个 mapping_version 的物理语义、审核人、证据、单位 | 旧版本不覆盖；修改使用乐观版本检查 |
| reading_metadata | 原始类型、源时间、来源类别、采样时语义和错误 | 源时间缺失为 null；不把采集时间冒充设备时间 |

拓扑继续使用 interface/gateway/channel/controller/equipment/point。导入 CSV 的设备和组是逻辑资料，`logical_only=true`、`physical_identity_verified=false`；用户确认 OPC 分组关联不会自动证明控制器管理物理机组。关系多对多，不按名称强制合并。稳定 ID 同时包含 source_key、适配器与原始层级身份。

三条状态独立：身份识别，采样质量 good/uncertain/stale/bad，物理语义 UNVERIFIED/REVIEWED/VERIFIED。good 只表示采样正常。`states.raw_data_available` 表示存在可用原始数值；`states.condition_valid` 还要求当前点及其最新样本的语义均 VERIFIED，且映射版本一致。

Kepware/WinCC 新导入点默认为 quantity=unknown、semantic_key=null、未知单位。为保留 v1 API，内部和旧 `unit` 字段使用空字符串；新增 `display_unit=null` 表达未确认单位。`Float`、`VD100` 不产生温度或摄氏度推断。人工确认必须保存审核人、非空证据及期望版本；新采样使用新单位，旧样本保留旧单位与语义。普通测点编辑不能绕过审核，已审核地址变更必须先撤销确认。

`sample_origin`/`data_origin` 为 SIMULATED、IMPORTED，或尚未经现场验证的 UNVERIFIED。LIVE_VERIFIED 保留用于未来已授权且已验证的现场接入，本轮不会生成该标记。客户端伪造的来源/语义状态不会被采样写入接口采用。false 的原始值保留为 JSON false，数值用于图表为 0；零值是有效样本。

新增 API 均在 `/api/v1`，保留旧 API：

| 方法与路径 | 功能 |
| --- | --- |
| GET /adapters | 实际能力目录，含可用性与生产连接 BLOCKED 原因 |
| POST /sources/imports/preview | adapter_id + config（文件原字节 base64 或文本、编码、列映射、上下文） |
| POST /sources/imports/commit | 已保存 batch_id，关系人工确认选项 |
| GET /sources/imports | 分页导入历史 |
| GET /gateways、/controllers、/equipments | 分页拓扑实体 |
| GET /equipments/{拓扑ID}/points、/relationships | 实际关联数据 |
| GET/POST /points/{ID}/semantics | 审核历史 / 创建新审核版本 |
| POST /simulation/attach-import | authorized=true，停止采集器后，仅为已纳入离线点附加内存模拟 |
| POST /simulation/reset | confirm=true，仅指定自有模拟场景，保护其他来源、观察、验证及资产关联 |
| POST /opc/browse | 已启用授权的本机 UA 来源；指定根、深度和数量上限 |
| GET /audits | page/page_size 分页审计 |

未知路径为 not_found；一般输入错误为 invalid_input；文件字段/编码错误为 IMPORT_VALIDATION_FAILED 并返回逐项 errors。所有修改继续经过本机会话 token、Host 和 Origin 检查。

统一薄接口为 `AdapterRegistry.create()`，支持 import_file、discover、connect/read_points/disconnect。未支持的能力明确拒绝；订阅全部为 false，不把轮询宣称为订阅。旧测量 CSV 通过其原 Store 预览契约复用。Modbus/BACnet 的原只读 Driver SPI 保留，Collector 继续使用该 SPI；导入与 UA 浏览已使用统一 Adapter。
