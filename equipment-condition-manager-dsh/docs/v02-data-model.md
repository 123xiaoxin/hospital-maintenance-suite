# ECM v0.2 发现与拓扑数据契约

## 存储边界与迁移

`Store` 仍是唯一数据库连接边界。打开数据库时依次保证 v1 schema、执行 `ecm/schema_v02.py:migrate_v02()`。v2 DDL、初次 v1 档案投影、`schema_versions.version=2` 标记在同一个事务内执行；中途失败整批回滚，下次可重试。v2 只添加表，原设备、来源、测点、映射版本、历史采样、观察验证、配置包、工作台关联和导入记录不搬迁、不替换。

新增表：

| 表 | 用途与身份 |
| --- | --- |
| `topology_nodes` | 接口、网关、通道、控制器、物理设备、测点；`source_key + external_id` 唯一 |
| `topology_relationships` | 独立有向关系；`source_id + target_id + relation_type` 唯一 |
| `discovery_batches` | 每次发现的 Provider、模式、时间、完整标准化 DTO 和原始证据 |
| `discovery_records` | 批次候选；`batch_id + external_id` 唯一，保留 pending/adopted 和关联节点 |
| `ecm_simulation_runtime` | 每个模拟现场的运行/停止状态与时间；与 SiteRuntime 独立初始化兼容 |

`equipment.device_id` 引用原 `monitoring_devices`；`point.point_id` 引用原 `measurement_points`。设备及测点原 ID 和历史关联继续可用。控制器是独立节点，不创建监测设备来冒充物理设备。

所有原档案都按 `legacy:v01` 命名空间投影为设备和测点；真实 `measurement_points.device_id` 形成有证据的 `has_point` 关系。没有原始控制器、网关或通道资料时，不新增这些对象。`Topology.project_legacy()` 可重复调用，并补上在 v2 启动后由 v1 API/CSV 新增的档案。有 `device_id` 或 `point_id` 的已采纳模拟/离线节点不会再生成 legacy 副本。`Topology.topology()` 自动执行该投影。

## 发现 Provider DTO

```json
{
  "source_key": "simulation:honeywell-demo",
  "provider_id": "simulation_honeywell",
  "mode": "simulation",
  "discovered_at": "2026-10-08T00:00:00Z",
  "records": [
    {
      "external_id": "or-01",
      "kind": "equipment",
      "name": "模拟手术室机组 01",
      "manufacturer": "",
      "model": "",
      "address": "",
      "interface_id": "",
      "protocol": "simulation",
      "identification_status": "identified",
      "evidence": [{"source": "simulation fixture"}],
      "metadata": {"site_id": "honeywell-demo", "equipment_id": "or-01"}
    },
    {
      "external_id": "or-01.temperature",
      "kind": "point",
      "name": "温度",
      "protocol": "simulation",
      "identification_status": "identified",
      "evidence": ["模拟点表"],
      "metadata": {}
    }
  ],
  "relationships": [],
  "points": [
    {
      "external_id": "or-01.temperature",
      "equipment_external_id": "or-01",
      "name": "温度",
      "user_address": "SIM/OR01/TEMP",
      "object_type": "analog_input",
      "quantity": "temperature",
      "unit": "degC",
      "mapping": {"simulation_key": "temperature"}
    }
  ],
  "samples": [],
  "raw_evidence": {"site_id": "honeywell-demo"}
}
```

模式只允许 `simulation`、`offline`、`known_protocol`；已登记的原档案节点模式是 `registered`。节点种类只允许 `interface`、`gateway`、`channel`、`controller`、`equipment`、`point`。批次内外部 ID 必须唯一；更改名称不会更改身份；同命名空间的相同外部 ID 不能在之后变成其他种类。

关系 DTO 使用 `source_external_id`、`target_external_id`、`relation_type`、`confirmation_status`、`evidence`。关系端点必须出现在当前批次中，且必须有非空证据；未取得的端点关系留空，不用猜测补齐。

测点 DTO 的 `external_id` 必须对应 `point` 记录，`equipment_external_id` 必须对应 `equipment` 记录；可选 `controller_external_id` 必须对应 `controller` 记录。这些字段只接受明确点表资料，不从 IP 数量或名称推断归属。

测点明确提供的 `controller_external_id`、`controller_node_id` 同时保存至 point mapping 和节点 metadata，并形成独立的 controller → point `has_point` 关系，保留同台设备不同测点来自不同控制器的依据。若控制器身份待识别，该关系保持 unknown。

离线采样使用 `point_external_id`、`timestamp`、`value`、`unit`、`quality`、`record_id`，可带 `raw_value`。`timestamp` 必须为带时区 ISO 8601；`record_id` 是原始资料中的稳定采样身份，不是每次导入随机生成的 ID。数值必须有限，缺失值只能是 bad/uncertain。

## 预览、纳入与安全默认值

`save_discovery(result)` 只保存发现批次和候选，不创建设备、采集来源、测点或采样。返回标准化 DTO、`batch_id`、`records_count`、`points_count`、`relationships_count`。`discovery_batches()` 提供 `result` 内完整预览，`discovery_records(batch_id)` 把候选字段、来源字段和候选状态展开在顶层。

`adopt_batch(batch_id, {"confirm_relationships": false})` 在一个事务中纳入节点、物理设备档案、来源、测点、关系及离线采样。任何映射、单位、历史幂等键、证据或关系校验失败时，全部修改回滚；预览保留供核对。返回新增/既有数量、`source_ids`、`node_ids`、`device_ids`、`point_ids`、`pending_records`。同批次再次纳入返回 `already_adopted: true`，不重复写入。

待识别对象保存为 `identification_status=unknown`、`confirmed=false` 的拓扑节点，候选保持 pending；不为待识别设备创建工况档案或采集源。`confirm_relationships=true` 只确认有证据、两端都已识别且原状态为 unconfirmed 的关系。原 `unknown` 关系始终保留 unknown，须另行补充依据并人工编辑。

新来源一律 `enabled=false`、`authorized=false`，纳入不启动采集。模拟来源是 `simulation_site`，配置含 `simulation:true`、明确 `site_id` 和 `equipment_id`，原模拟 `mapping.simulation_key` 完整保留。离线来源是 `csv`，配置带 `offline:true`、`namespace` 和 `provenance`，与在线来源区分。已知协议来源保留 Provider 经校验的 `record.metadata.driver_id` 和 `metadata.config`，仍默认禁用和未授权。

离线采样仅在明确确认纳入时写入 v1 历史表，幂等键由 `source_key + point_external_id + record_id` 决定。重复资料跳过；相同原始身份对应不同值时整批失败。发现来源不会把未知协议连接当作在线通信，也不把离线采样当作在线工况。

## 关系语义与公开节点

| 关系 | 端点与约束 |
| --- | --- |
| `contains` | 接口、网关、通道、控制器和设备之间有证据的层级 |
| `connected_to` | 有证据的入口/通信连接；与 contains 联合阻止有向循环 |
| `controls` | controller → equipment；支持多对多 |
| `has_point` | equipment/controller → point |

关系独立记录 `confirmation_status`、`evidence`、`metadata`、`created_at`、`updated_at`。已确认关系端点必须已识别。节点确认并不自动确认关系。`save_relationship()` 可独立保存状态与证据；不存在的节点、循环、无证据或错误端点类型拒绝写入。

`nodes(kind=None)` / `node(id)` DTO 包含 `id`、`external_id`、`source_key`、`kind`、`name`、厂商型号地址、协议、模式、识别状态、`confirmed`、`device_id`、`point_id`、`evidence`、`metadata`、创建更新时间。测点 `user_address`、`object_type` 同时在顶层和 metadata 可用。`registered` 只表示关联工况档案，`discovered` 只表示来自发现批次；不据此声明在线或工况有效。

`topology()` 返回 `{nodes, relationships, roots, summary}`；`roots` 是无入边节点 ID，未知或独立对象仍可显示。树形展示只是一种视图，完整多对多关系以独立边保存。`summarize()` 返回 interfaces/gateways/channels/controllers/equipment/points/unknown/unconfirmed_relationships/discovery_batches。

## 验证证据

`tests/test_topology.py` 验证预览无档案副作用、关闭的来源、测点映射、控制器与设备多对多、未知身份/关系、重复发现/纳入、命名空间隔离、稳定身份冲突、证据和引用约束、混合层级循环、整批回滚、离线历史幂等、映射冲突和后续 v1 档案投影。

`tests/test_v02_migration.py` 直接创建真正的 v1 schema fixture，再打开 v2 Store。比较 15 个原始数据表的内容哈希和行数，保留原 CSV 历史、观察验证、配置包、资产关联和其他原始记录；验证重复迁移、重启、迁移失败 DDL 回滚和备份恢复。
