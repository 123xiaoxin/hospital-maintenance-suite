# ECM HTTP API v1

服务地址 `http://127.0.0.1:8767`。路由统一 `/api/v1`；此版本仅绑定本机回环地址。GET 查询无需修改令牌；网页通过 `/session` 取得当前进程会话，用 `X-ECM-Token` 加 `Content-Type: application/json` 完成管理操作。适配器不获取令牌，不使用 POST。令牌在重启后更换，浏览器来源及 Host 必须与实际本机端口一致。

列表 `{items:[...]}`；设备详情直接返回对象；latest 返回 `{reading:对象或null}`；历史返回 `{items,total,limit,offset}`。错误 `{error:{code,message},message}`；400 输入无效，403 来源或查询权限，404 缺失，415 类型无效，500 内部错误。v1 只增加兼容字段，破坏性改变将另起 API 版本。

| 方法与路由 | 功能 |
|---|---|
| GET /health, /session | 应用标识、版本、健康状态；本机管理会话 |
| GET /summary | 设备、测点、历史、启用来源、质量与观察计数 |
| GET /devices, /devices/{id} | 设备列表与详情 |
| GET /devices/{id}/points, /points | 设备测点；后者接受 device_id |
| GET /points/{id}/latest | 最新值、时间、质量；缺失为 null |
| GET /points/{id}/readings | 历史，start/end 带时区，quality，limit，offset，downsample |
| GET /points/{id}/export | 完整匹配时间/质量范围 CSV，忽略显示分页，含原始值与映射版本 |
| GET /sources, /profiles, /drivers, /observations, /asset-links | 配置、注册依赖、观察和资产关联 |
| GET /collector/status | 运行状态、其他实例状态、最近50个采集批次 |
| GET /backup | 一致性 SQLite 备份 |
| POST /devices, /points, /sources | 新增或按稳定 id 更新；启用来源需 authorized=true |
| POST /sources/{id}/enable, /disable | 明确启停单个来源 |
| POST /sources/{id}/apply-profile | `{profile_id,version}`；原子建立测点，重复应用幂等 |
| POST /profiles | 加载通过 Schema 的不可变版本配置包 |
| POST /drivers/{id}/enable, /disable | 单独启停驱动，持久化状态与审计 |
| POST /collector/start, /stop, /run | 周期采集或一轮；run可传source_id，禁止与周期并发 |
| POST /imports/preview | `{csv,column_mapping?}`，映射标准字段→源列，整批检查 |
| POST /imports/commit | `{preview_id}`，原子提交预览内容，重复提交幂等 |
| POST /observations, /observations/{id}/resolve | 观察与 `{conclusion,evidence}` 现场验证 |
| POST /asset-links | `{device_id,external_system,external_asset_id}` |
| POST /retention/archive | `{before}` 生成一致性归档，默认不删历史 |
| POST /shutdown | 等待停止采集并关闭服务 |

设备 `{id,name,code,location,manufacturer,model,firmware,enabled}`；测点 `{id,device_id,name,quantity,unit,source_id,mapping,mapping_version,allowed_qualities,enabled}`；来源 `{id,device_id,driver_id,config,authorized,enabled,interval_seconds,timeout_seconds}`。测点ID全局稳定，同一设备测点名称唯一；已有历史单位禁止修改，应建立新测点。

CSV 默认列 `device_id,timestamp,point,value,unit`，支持 record_id、quality、raw_value。默认文件<=3MB、每批<=10000行，时间必须有时区；重复身份但值变化会报冲突，整批回滚。CSV 对在线协议测点不冒充在线来源，应另建离线测点，曲线查询结构相同。

采样 `{device_id,point_id,value,unit,raw_value,quality,source_type,observed_at,ingested_at,mapping_version,source_id,idempotency_key}`，质量 good/uncertain/stale/bad。null 是未获得测量值，数值0为真实零。
