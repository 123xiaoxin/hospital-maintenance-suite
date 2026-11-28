# 设备接入与隔离验证

1. 登记设备厂家、型号、固件、位置及稳定资产ID，保存照片或说明书的本机证据引用。
2. 根据官方手册确定通信接口与点表，记录地址起点、数据类型、单位、字序、比例；没有点表时保持 draft。
3. 使用配置包 JSON Schema，分别保存共享型号语义与现场设备连接；配置包不包含 IP、COM 或凭据。
4. 在隔离模拟器验证协议、零值、浮点和字序，核对数据质量。示例包是 tested，不能作为现场已验证证明。
5. 授权现场验证前保持来源停用，核对 IP/COM、站号、采集周期、超时与网管要求。
6. 取得明确设备管理方授权后，在网页中确认 authorized，再启用来源。单次读取和周期采集共用只读路径。
7. 对照控制器原显示值与 ECM 原始/换算值，保存 official_point_table、authorized_field_test、manual_comparison 证据，再递增配置包版本并标记 verified。
8. 验证断线显示 bad/null、过期显示 stale、恢复产生新采样；历史仍保留原映射版本。

本机 Modbus 模拟器：`python scripts/simulate_modbus.py --port 15020`。模拟 TCP 来源 config 为 `{"host":"127.0.0.1","port":15020,"unit_id":1,"simulation":true}`；加载模拟 AHU 配置包后明确授权并启用。RTU 模拟使用 `port:"COM-SIMULATED",simulation:true`，字节级模拟串口经过真实 CRC 校验；BACnet 模拟使用 `host:"127.0.0.1",simulation:true`，只读对象模拟，不是实机验证。

Modbus TCP只支持FC01/02/03/04；RTU额外配置baudrate/parity/bytesize/stopbits/unit_id。同 COM 总线串行调度。BACnet生产配置需要明确远端地址与local_address，不执行广播发现。只允许 presentValue 和支持时的 units/statusFlags/reliability；质量信息不足标 uncertain。

ECM没有控制器写入、远程启停、模式设定、程序下载、固件升级、闭环控制或AI控制接口。未知厂商对象扩展需要官方定义与实验验证，不猜测寄存器语义。
