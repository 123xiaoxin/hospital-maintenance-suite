# 维保工作台 ECM 只读适配器

独立 ECM 运行在 `http://127.0.0.1:8767/`。原工作台通过此适配器查询版本化 HTTP API；适配器只发送 GET，不读取 ECM 数据库、不取得管理 token、不复制采集逻辑。

## 开启与回滚

生产工作台下一次启动时读取 `wechat-maintenance-monitor/ecm-integration.json`：

```json
{"enabled": true, "url": "http://127.0.0.1:8767"}
```

修改后需要重新启动工作台服务。运行中的原微信监控服务不会被安装过程自动重启。启用后，“设备与现场”的实际数据与观察来自 ECM，设备、CSV、采集配置和现场验证的写入通过“打开 ECM 管理界面”完成；旧工况写入接口返回409和ECM入口，避免双写。工作台仍独立保存维修工单、待办与工作日志。

回滚时将 `enabled` 改为 `false` 并重新启动工作台。原 `/api/field` 接口、旧表与旧现场界面保留，原数据没有删除。回滚期间的新增旧现场记录需要再次迁移后才能切回 ECM；不要长期并行写入两套工况数据。

环境变量 `ECM_ENABLED=true|false` 与 `ECM_API_URL=http://127.0.0.1:端口` 优先于文件配置。使用非生产临时数据库时只读取该数据库目录下的 `ecm-integration.json`，默认关闭；不会误用生产插件配置。

## 查询与降级

- `GET /api/ecm/status`：启用状态、服务在线状态、版本与入口。
- `GET /api/ecm/field`：工作台兼容曲线和观察视图；质量与采样时间直接来自 ECM，最多返回 800 个覆盖整个时间范围的真实样本。
- 其他 `/api/ecm/*` 仅代理明确允许的查询路径。默认单次 HTTP 请求超时 0.6 秒，禁止代理、远程地址与重定向。

ECM 停止、超时或配置失效时，“设备与现场”明确显示服务不可用，不展示伪造采样，也不会阻止微信监控、工单、待办及工作日志使用。连接失败不自动回退到旧工况数据。

## 资产关联

在 ECM 设备详情中填写外部系统 ID `maintenance-workbench` 与工作台资产的稳定 ID。通过 `external_asset_links` 关联，设备名称不参与唯一匹配。兼容迁移记录中的 `maintenance_workbench` 系统 ID。工作台异常观察只有在关联资产实际存在时才提供“建立维修工单”入口。

## 验证

```powershell
Set-Location equipment-condition-manager
python -m unittest discover -s tests -p test_adapter.py -v
Set-Location ..
node equipment-condition-manager/browser-check.mjs
```

浏览器验收使用 Edge、隔离 SQLite 数据库、随机本机回环端口及真实 Modbus TCP 模拟器，不连接生产控制器。结果与截图保存在独立 `artifacts/browser-时间/` 目录，不覆盖旧工作台验收截图。
