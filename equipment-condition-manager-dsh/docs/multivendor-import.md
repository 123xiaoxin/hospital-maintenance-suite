# 多厂商离线导入实现与验证范围

本文对应 `ecm/multivendor/importers.py`。导入只解析上传正文，不访问文件路径、网址、串口或工业服务器；不向 Kepware、WinCC 或 PLC 发送请求。

## 已支持的输入

- `adapter_id=kepware_csv`：Kepware 文档字段组成的 Tag CSV。必需列 `Tag Name`、`Address`；`Data Type` 缺失或未知会产生警告。`Client Access`、`Scan Rate`、`Scaling`、原始/缩放范围、`Eng. Units`、`Description` 等原列均保留。
- `adapter_id=wincc_csv`：ECM WinCC 变量映射中间 CSV v1；必需列 `Variable Name`、`OPC Item ID`。可包括 `Group`、`Connection`、`Data Type`、`Source`、`Remarks`、`Screen`、`Binding Evidence`。这不是 WinCC `.mcp` 或完整原工程解析器。

PTC 文档说明 Tag CSV 导出发生在选定设备或 Tag 分组中；Tag 名可以含点分隔的组前缀。该文件不保证含全站通道、控制器或物理连线信息。ECM 因此只保留明确给出的上下文及逻辑分组。依据：[PTC CSV Import and Export](https://support.ptc.com/help/kepware/kepware_server/en/kepware/server/csv-import-export.html)，2026-10-09 查阅。

## 调用配置

```json
{
  "adapter_id": "kepware_csv",
  "config": {
    "source_key": "offline:authorized-copy-01",
    "file_name": "device-tags.csv",
    "encoding": "utf-8",
    "delimiter": ",",
    "content": "Tag Name,Address,Data Type\nLabUnitA.LabFloat100,VD100,Float\n",
    "context": {"channel": "DeclaredChannel", "controller": "DeclaredDevice"},
    "column_mapping": {"tag_name": "Tag Name", "address": "Address", "data_type": "Data Type"}
  }
}
```

`content` 与 `content_base64` 必须且只能提供一个。浏览器上传原始字节使用 Base64；接受严格 UTF-8 或 GBK，失败不使用替换字符，也不自动猜编码。逗号和分号均可显式指定。单批上限为 3 MB、10000 行。正文不会被当作脚本、表达式或公式执行。

`context` 可含 `channel`、`controller`、`tag_group`、`connection`、`equipment`。CSV 的自定义上下文列也可通过映射提供；行值与同名全局限定同时非空但不一致时，整批拒绝，要求拆分批次或去除全局限定。Kepware 文档不保证这些上下文列存在。

`column_mapping` 是“ECM 语义字段 → 文件实际表头”的对象。Kepware 使用 `tag_name`、`address`、`data_type`、`engineering_units`、`client_access`、`scan_rate`、`scaling`、`description` 等；WinCC 使用 `variable_name`、`item_id`、`group`、`connection`、`screen`、`binding_evidence` 等。缺列、映射不存在及多表头歧义通过 `ImportValidationError.errors` 返回代码、行号和消息，不进行部分提交。

## 保真、身份与核对

返回统一发现 DTO：`source_key/provider_id/mode/discovered_at/records/relationships/points/samples/raw_evidence`，模式为 `offline`，本模块不生成采样。

- 每行完整原字段保存在 `mapping.imported_fields`，包含空白、未知列、原始类型、声明的访问权限、单位和缩放；`raw_evidence.original_rows` 另存整份文件行及原字节 SHA-256。
- `mapping.native_tag/native_address/full_item_id` 保留原文本。Kepware 若未提供完整 Item，只有明确通道与控制器上下文时才构造 `provided_context_candidate`；这不是已浏览或验证过的服务器 Item。WinCC Item 不会被拆开来猜 PLC 归属。
- 测点初始 `quantity=unknown`、`unit=""`、`semantic_key=null`、`semantic_status=UNVERIFIED`。源 `Eng. Units` 与缩放仅作证据保留，即使 Tag 名叫 Temperature 或地址是 VD100，也不会自动成为温度测点。单位及工况绑定由独立人工核对流程完成。
- 同一来源命名空间 `source_key` 内，Kepware 身份按 `(channel,controller,tag_group,完整Tag名)`，WinCC 按 `(connection,完整变量名)` 生成稳定 ID。不同通道下同名 LabUnitA 不合并；不同原生 Tag 指向同地址也不合并。显示别名上限为 200 字符，原生身份保留。当前上传字段上限为 500 字符，超长 Item 明确拒绝，不截断地址。
- 完全相同原生身份及字段的重复行只保留一次并给出警告；同身份而地址或其他字段冲突则拒绝整批。行顺序变化不改变测点身份或映射。跨批数据库幂等及事务提交由 `Topology` 和导入 API 负责。
- 缺少通道或控制器时不生成对应节点，也不声明物理控制关系。逻辑组使用 `equipment` 候选作为现有模型的承载节点，但 `metadata.logical_only=true/physical_identity_verified=false` 明确表示它尚不是经过核对的物理设备。`identified` 仅表示文件原生身份字段存在。
- 导入关系初始 `unconfirmed`，`metadata.relationship_kind=opc_group/display_group` 区分 OPC 逻辑组和画面组；不造 `physical_link`。人工核对不能把一次导入本身当作实际接线证据。

## 可重复样例

`examples/multivendor/kepware-simulated.csv` 与 `wincc-simulated.csv` 均为根据文档自行构造的纯模拟样本，每份包括两个明确声明的通道、两个控制器、LabUnitA / LabUnitB 两个逻辑组及六点。地址含 M1.1、VD100、VW200，所有名字与 Item 都采用 Sim 前缀。

Kepware 样例在文档字段之外增加 `Channel`、`Device`、`Tag Group`、`Full Item ID`，目的是把两份设备作用域的模拟点表放在一次验收批次中；这些扩展列不是声称厂家导出一定存在的列。导入样例时设置 `simulated=true`，以 `SIMULATED` 标注证据；普通上传默认 `IMPORTED`。

本模块可直接调用：

```python
from ecm.multivendor.importers import parse_kepware, parse_wincc, parse, capabilities
result = parse("kepware_csv", config)
```

专项验证使用 `python -m unittest tests.test_multivendor_importers -v`。测试覆盖字段保真、无语义推断、GBK/UTF-8 校验、缺列、歧义、重复与冲突、原生身份隔离、未知类型、无上下文、无网络/文件调用及凭据拒绝。实际数量以本次工程报告的运行日志为准。

## 外部验证边界

真实 Kepware 导出文件兼容性为 **BLOCKED**：没有获授权的真实导出样本；仅文档字段模拟样本已执行。真实 WinCC 工程转换为 **BLOCKED**：没有合法完整工程、原生导出格式及版本样本。没有登录或导出任何医院生产系统，没有修改生产 OPC 服务，也没有把离线身份登记当作控制器在线通信结果。
