# ECM v0.2 离线工程导入规范

本版可解析 **ECM 中间工程格式 v1** 的 JSON 和 CSV。它用于先把合法取得的设备清单、点表及历史工况转换为明确的身份和关联，再预览、核对并纳入 ECM。它不是 SymmetrE、Quick Builder 或任何 Honeywell 专有数据库的完整解码器。

旧 SymmetrE 电脑送修不影响本版的软件验收。当前示例全部为模拟工程；不得把示例用户地址用来连接医院设备。以后取得授权的工程导出或磁盘副本时，只解析副本，保留原件。

## 可用格式与入口

- Schema：`schemas/engineering-import.schema.json`，Draft 2020-12，校验依赖 `jsonschema==4.26.0`。
- JSON 示例：`examples/v02/symmetre-intermediate.json`。
- CSV 示例：`examples/v02/symmetre-intermediate.csv`。
- Provider：`offline_import`。
- 适配器：`ecm.honeywell.import_adapter.SymmetrEImportAdapter`。

上传接口只接受正文 `content`，最大 3 MB、每类最多 10000 身份/测点/采样。不会读取请求中的本机任意路径、网络共享、网址或原硬盘文件。JSON 允许 UTF-8 BOM；CSV 表头必须唯一、行列数必须相同。

```python
result = Engine().run('offline_import', {
    'format': 'json',
    'content': uploaded_json_text,
})
```

JSON 正文包含 `source_key`。如请求也传 `source_key`，必须与正文一致，防止同一工程意外进入另一个命名空间。CSV 正文没有工程头，所以请求必须传稳定的 `source_key`。

## JSON 字段

顶层必需 `schema_version: 1`、`source_key`、`records`；可选 `source_system`、`relationships`、`points`、`samples`。未知顶层字段会被拒绝。

| 字段 | 必需内容 | 含义 |
|---|---|---|
| `records` | `external_id, kind, name` | `kind` 为 interface/gateway/channel/controller/equipment/point；外部 ID 在整个来源内唯一，不按名称匹配 |
| `relationships` | `source_external_id, target_external_id, relation_type` | 类型 connected_to/contains/controls/has_point；两端需明确存在且不同 |
| `points` | `external_id, equipment_external_id, name, user_address, unit` | 对应一个 point 身份；设备身份必需，controller_external_id 可选；一个设备可引用多个控制器 |
| `samples` | `point_external_id, timestamp, value, unit, record_id` | 带时区 ISO 时间、有限数值、与点表相同单位、上游稳定记录 ID |

身份可以有 `manufacturer, model, address, interface_id, protocol, identification_status, evidence, metadata`。身份状态仅 `identified` 或 `unknown`；没有明确声明时为 `unknown`，保留未知对象与原始证据。`metadata` 可放工程编号、程序标识、来源版本等。不会凭型号、IP 或名称产生缺失控制器及设备。

关系状态可为 `unconfirmed/confirmed/unknown`，缺省 `unconfirmed`。导入声明已确认关系时必须提供非空证据；没有依据的关系留空不声明，或把已有线索声明为 `unknown`。ECM 的人工核对状态与来源文件状态分开保存。

测点可有 `object_type, quantity, mapping`。`user_address` 是原点表的用户地址字符串；未知时填空字符串，并保留待验证状态。未知单位明确填 `unknown`，不替换为温度单位。来源原始地址不会被转换成猜测的 Modbus 地址。

采样支持 `quality: good/uncertain/stale/bad`，缺省 `uncertain`，`raw_value` 可保留原始寄存器值或原记录。数值缺失 `value:null` 时质量必须为 `bad`。状态数值明确写 0/1。NaN、Infinity、无时区时间、重复采样 ID、单位冲突和缺失关联均拒绝导入，不静默跳过。全部时间转换为 UTC。即使文件声明质量 good，来源仍为离线工况，不显示为真实在线通信成功。

## CSV 长表

每行 `record_type` 为 `node/relationship/point/sample`，字段无需使用的留空。基本列如下：

| 行类型 | 必需列 | 其他可用列 |
|---|---|---|
| node | external_id,kind,name | manufacturer,model,address,interface_id,protocol,identification_status,metadata_json,evidence_json |
| relationship | source_external_id,target_external_id,relation_type | confirmation_status,evidence_json |
| point | external_id,name,equipment_id,user_address,unit | controller_id,object_type,quantity,mapping_json,identification_status |
| sample | point_key,timestamp,value,unit,record_id | quality,raw_value |

point 行同时创建同 ID 的 point 身份，不要另加重复 node 行。sample 的 `point_key` 精确引用 point 的 `external_id`。node 的可选 `parent_id` 必须同时显式提供 `relation_type`；不会把所有父关系自动猜成网关包含关系。

## 保存和重导规则

相同工程始终使用同一个 `source_key`，相同设备/控制器/测点始终使用同一个外部 ID。名字可重名、地址可变，身份不会按 IP 数量推断。导入预览不建立实际工况采集；纳入 ECM 后，离线采样按 `source_key + point_external_id + record_id` 去重，重复冲突被拒绝，不覆盖既有历史记录。

来源原始结构与正文 SHA-256 保存在发现证据中，便于追溯；导入不接受明文 password/secret/token/credentials/api_key。设备与点表有任何不明归属，应先整理明确外部 ID，不使用名称自动关联。

## 尚不可用的适配器

`capabilities()` 明确列出 Quick Builder、hardware_definition、ODBC、OPC 为不可用，并解释缺少的样本、官方格式或授权只读接口。获得真实授权资料后，可增加独立适配器输出统一 Discovery DTO，复用现有校验、人工核对与拓扑入库流程。本轮没有启动 ODBC/OPC 服务，也没有读取原 SymmetrE 硬盘。

## 验证

`tests/test_offline_import.py` 覆盖 JSON/CSV 真解析、精确 ID 关联、时区和单位、非有限数、身份/关系缺失、原始证据、幂等记录标识以及专有格式与路径拒绝。示例通过实际适配器解析，示例中的历史时间不伪装成实时采样。
