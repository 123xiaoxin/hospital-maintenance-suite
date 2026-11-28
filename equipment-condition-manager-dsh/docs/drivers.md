# ECM 只读工业驱动与设备配置包

此版本支持 Modbus TCP、Modbus RTU 和 BACnet/IP。驱动均只提供连接、读取、健康状态和断开；不提供控制器写入、设备启停、网络扫描或广播发现接口。现场接入前必须拿到真实点表并获得现场授权。

## 接口与注册

```python
from ecm.drivers.registry import Registry

registry = Registry()
driver = registry.create('modbus_tcp', {
    'host': '127.0.0.1', 'port': 15020, 'unit_id': 1,
    'simulation': True, 'authorized': False, 'timeout': 3
})
await driver.connect()
rows = await driver.read_points(points)
health = await driver.health_check()
await driver.disconnect()
```

`simulation` 必须显式填布尔值。`simulation:false` 的连接要求 `authorized:true`。即使 TCP 模拟模式也需要实际启动模拟服务；读取来自真实回环通信，不能直接返回预设的最新值。

`Registry.list()` 返回驱动 ID、驱动版本、启用状态、禁用原因、依赖包及实际安装版本、生产可用状态与模拟可用状态。`available:false` 不代表模拟模式不可用：RTU/BACnet 内建模拟器不依赖硬件库。`disable(driver_id, reason)` 和 `enable(driver_id)` 控制单个注册表实例中的驱动；服务 API 使用统一实例。新增驱动使用 `register(driver_id, factory, version, dependencies)`。依赖元组为 `(发行包名, 导入模块名, 锁定版本)`，重复注册被拒绝。

核心配置包校验依赖锁定 `jsonschema==4.26.0`；可选现场驱动依赖锁定 `pyserial==3.5`、`bacpypes3==0.0.107`。缺失或版本不匹配会明确报告该驱动不可用，其余驱动不受影响。Modbus TCP 使用 Python 标准库，只实现四个只读功能码。

输入测点为 `{id, device_id, name, unit, source_id, mapping_version, mapping}`。结果至少包含 `{point_id, value, raw_value, quality, unit, observed_at, mapping_version}`。`observed_at` 是采集主机的 UTC 读取时间，并非控制器内部时间。布尔点的 `value` 为 0/1，原始值可保留布尔类型。异常返回 `quality:bad`、`value:null`、`raw_value:null` 和错误描述，不能沿用旧值伪装新采样。调度器负责在采集批次记录失败并退避。

## Modbus TCP

配置字段：`host` 数字 IP、`port` 默认 502、`unit_id` 1～247、`timeout` 0.05～30 秒。必须使用明确的已知单播地址；不解析域名，不允许组播、未指定地址、全局广播及潜在 `.255` 定向广播。模拟模式限定回环 IP。

测点映射示例：

```json
{
  "function_code": 3,
  "address": 40001,
  "address_base": 40001,
  "data_type": "int16",
  "byte_order": "big",
  "word_order": "big",
  "scale": 0.1,
  "offset": 0
}
```

线上地址计算固定为 `address - address_base`，不会猜测厂家 0/1/40001 起始习惯。协议允许 FC01 coils、FC02 discrete inputs、FC03 holding registers、FC04 input registers。FC01/02 使用 `bool`，其他使用 `uint16`、`int16`、`uint32`、`int32`、`float32`。16 位需要 1 个寄存器，32 位需要 2 个；显式 `register_count` 必须匹配。`byte_order` 控制每个 16 位字中的字节顺序，`word_order` 控制 32 位值的两个字顺序，均仅接受 `big/little`。数值换算为 `raw * scale + offset`，NaN/Infinity 被标记为 bad。

同一站号和功能码仅合并配置中相邻或重叠的连续地址，不跨未配置地址空隙；每次最多 125 个寄存器或 2000 位。验证 TCP MBAP 的事务 ID、协议 ID、站号、长度，验证功能码和响应字节数。断线、超时或损坏头部关闭连接，由调度器重连。

模拟服务：

```powershell
python scripts/simulate_modbus.py --port 15020
```

模拟站号为 1，寄存器 0=186、1=234、2=500、3～4 为 float32 12.5，位 0=true、1=false、2=true。模拟器只监听回环地址；未知地址返回真实 Modbus 异常，不填零。

## Modbus RTU

配置示例：

```json
{
  "port": "COM3", "baudrate": 9600, "parity": "E",
  "bytesize": 8, "stopbits": 1, "unit_id": 17,
  "timeout": 3, "simulation": false, "authorized": true
}
```

支持 `com_port`、`data_bits`、`stop_bits`、`station_id` 同义字段。校验位为 N/E/O，数据位为 8，停止位 1/2。共享 Modbus 解码规则；使用 RTU 站号、CRC16（低字节先发送）、分段串口读取及帧间等待。站号 0 被禁止。底层 `serial.write` 仅用于发送只读请求报文，不代表设备控制写指令。

同一 COM 总线由 Collector 统一串行调度；驱动内部也序列化自身操作。串口读取有有限截止时间；取消采集时等待当前串口线程结束后释放锁和关闭串口。模拟模式使用字节接口而非真实 COM，仍验证实际 CRC 和 framing，可通过 `registers/coils` 对象配置模拟数值。物理 USB/RS-485 电气连接、Windows 串口兼容性和现场点表需另行实测。

## BACnet/IP

生产配置为 `host`、`port`（默认 47808）、`local_address`（本机数字 IPv4[:UDP端口]）、可选 `local_device_id`、可选已知 `device_instance` 与 `vendor_id`。本机端口可填 0 使用临时端口。首版只支持 IPv4、已知同一 IP 网络上的直接单播；不实现 BBMD/外部设备注册、网络路由发现或订阅。

```json
{
  "host": "192.0.2.20", "port": 47808,
  "local_address": "192.0.2.10:0", "local_device_id": 4190000,
  "device_instance": 12345, "vendor_id": 0,
  "simulation": false, "authorized": true, "timeout": 3
}
```

这只是格式示例，不是已核验现场连接。

测点映射为：

```json
{"object_type":"analog-input","object_instance":1,"property":"presentValue","read_quality":true,"scale":1,"offset":0}
```

支持 Analog Input/Value、Binary Input/Value、Multi-state Input/Value；厂商数字对象类型 128～1023 保留适配入口，但需要安装正确厂商对象扩展，不能承诺自动识别私有对象。使用 BACpypes3 实际 `read_property()`，对明确配置目标地址发送 `ReadPropertyRequest`。已知设备实例/厂商 ID 被绑定到库缓存；当前锁定库即使无缓存也仅采用标准 ASHRAE 对象解释，不发 WhoIs。应用层明确拒绝所有写入及发现 APDU，并忽略外来服务请求。

读取 `presentValue` 后，默认尝试 `statusFlags`、`reliability`，模拟/标准模拟量对象还读取 `units`。可靠性正常且 flags 无报警、故障、覆盖、停用时为 good；fault/outOfService 或异常 reliability 为 bad；inAlarm/overridden、缺失品质属性、关闭品质读取或单位不一致为 uncertain。通讯成功不等于数值品质正常。保留 device_unit/status_flags/reliability 元数据；不在单位不匹配时偷偷转换物理量。

此版本直接使用 BACpypes3 的 UDP 初始化任务以确保连接超时和取消时也释放端口。该适配代码与 0.0.107 锁定版本配套；升级需重新运行真实回环读取与关闭测试。

## 配置包与版本

`profiles/schema.json` 是 Draft 2020-12 JSON Schema，调用 `validate_profile(profile)` 做 Schema 与协议语义校验。支持 `schema_version:1` 或 `"1.0"`，其他版本拒绝。`profile_id` 是稳定包 ID，可附相同 `id` 兼容存储；`version` 为从 1 起递增整数。每个测点有独立 `mapping_version`。

必填厂商、型号、固件范围、驱动、测点、验证状态、验证时间、证据。禁止在配置包及嵌套映射里携带 host、COM、端口、凭据等现场信息。设备实例连接配置单独保存。`evidence` 是 `{kind, reference}` 数组；`tested/verified` 必须有带时区时间和证据，`verified` 还必须有 `official_point_table`、`authorized_field_test` 和 `manual_comparison` 三类证据引用。字段校验无法代替人工核验真实证据。

示例包 `simulated_ahu_modbus.json`、`simulated_ahu_bacnet.json` 均为 tested，仅说明模拟测试。不能用示例地址或名称猜测真实厂商点表。修改映射须递增版本，历史记录保留原映射版本；同一配置包版本和映射版本由存储层保持不可变。

## 2026-10-08 实测证据与范围

`tests/test_drivers.py` 已执行：TCP 真实回环服务器覆盖 FC01/02/03/04、分段响应、连续合并、signed/unsigned/float32、字节序/字序/比例、异常、断线、超时、事务和字节计数损坏；RTU 字节串口覆盖请求/回复 CRC、指定站号、短帧、超时、帧分段和取消关闭；BACnet mock 覆盖六类对象规则和品质转换。

`test_real_bacpypes3_udp_loopback_read_property_no_discovery` 使用实际 bacpypes3 0.0.107 本机 UDP 模拟 DDC。驱动实际发送 presentValue/statusFlags/reliability/units 四个 ReadProperty，读取约 18.6，quality=good。服务收到的请求均断言为 ReadProperty；写入和 WhoIs 被拒绝的测试也通过。该结果证明锁定库与只读客户端的本机通信，不构成真实 DDC 厂商或现场验证。

`tests/test_profiles.py` 覆盖全部示例 Schema、版本兼容、重复测点、协议混用、日期时区、禁止现场连接信息、verified 证据门槛及映射宽度。

本次未连接生产 PLC/DDC，未做实体 RTU 串口、电气、真实 BACnet 网络及厂商点表验收。Windows 受限执行环境可能阻塞 asyncio 的内部回环 socketpair；本机通信测试须在明确允许回环通信的环境运行。

## 协议与库依据

- [Modbus Organization 协议与实现指南](https://www.modbus.org/modbus-specifications)
- [Modbus Application Protocol V1.1b3](https://modbus.org/docs/Modbus_Application_Protocol_V1_1b3.pdf)：FC01/02/03/04、零起始协议地址、寄存器读取限制。
- [pySerial 官方 API](https://pyserial.readthedocs.io/en/latest/pyserial_api.html)：串口设置、有限 read/write timeout 与分段读取。
- [pySerial 3.5 发行包](https://pypi.org/project/pyserial/3.5/)
- [BACpypes3 0.0.107 发行包](https://pypi.org/project/bacpypes3/0.0.107/)
- [BACpypes3 官方 ReadProperty 示例](https://github.com/JoelBender/BACpypes3/blob/main/samples/read-property.py)

文档依据于 2026-10-08 查询官方来源，并在安装的锁定版本源码及回环测试上核查实际调用方式。
