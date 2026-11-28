# Windows 文件交接

双击 `02-copy-file.cmd` 并输入已保存的本地文件路径。工具将一个文件复制到 `output/session-…` 下新建的目录，分别计算复制前的原件、复制后的原件与副本的 SHA-256，三者一致后写入 `COPY_SHA256.txt`。文件正被写入时，复制会失败。如果原文件也叫 `COPY_SHA256.txt`，校验清单改为 `_COPY_SHA256.txt`。

要直接输出到可移动磁盘，可以在 PowerShell 中指定本地磁盘上的目标目录。运行示例前先把路径换成自己的文件和盘符。

```powershell
.\collector.ps1 -InputPath "C:\资料\示例.txt" -OutputRoot "E:\文件交接"
```

如果手机使用 MTP 文件传输，先用这个工具生成本地副本和清单，再从 Windows 资源管理器手动复制到手机。安卓“现场资料”应用可以导入副本。对照清单和手机上显示的 SHA-256 即可验证两端文件一致。Windows 端用 `python test_collector.py` 运行文件交接测试。
