# 迁移与回滚手册

迁移命令从 ECM 目录执行，原库只读，目标是独立库：

```powershell
python -m ecm.migration --source ..\wechat-maintenance-monitor\records.sqlite3 --target data\ecm.sqlite3 --report docs\migration-report.json
python -m ecm.cli check
```

保持旧工作台与ECM数据写入所有权明确：插件模式只读查询ECM，工况修改转到独立管理页。旧 `/api/field` 与原数据表保留用于回滚，不能再作为长期双写同步路径。不要通过数据库直接集成。

回滚插件：在旧工作台新进程启动前设置 `ECM_ENABLED=0`，或把专用插件配置 enabled 设false；停止/重启旧服务应等待微信读取结束。停止ECM不会删除数据库。恢复前先备份当前两套库，避免覆盖切换后的新增记录。

恢复演练恢复到全新目录：

```powershell
python scripts/verify_rollback.py --baseline ..\ecm-backups\baseline --output ..\ecm-backups\rollback-exercise
python scripts/verify_restore.py --directory ..\ecm-backups\ecm-restoration
```

ECM 恢复命令为 `python -m ecm.cli restore --source 备份路径 --output data/recovered.sqlite3`。恢复目标须是新文件。先核对完整性、外键、行数和内容，再安排停机并切换到恢复库。
