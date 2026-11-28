# BNA 抓包离线分析

脚本从本地 pcapng 读取用户指定的一条 IPv4/TCP 连接，重组双向数据并显示候选帧边界。运行前请用抓包中的地址和端口替换下面的文档示例值。

```powershell
python tools/bna-offline/offline_frame_decoder.py capture.pcapng --client-ip 192.0.2.10 --client-port 50000 --server-ip 192.0.2.20 --server-port 50001
python -m unittest discover -s tools/bna-offline -p test_offline_frame_decoder.py -v
```

分析支持 Ethernet 与原始 IPv4 链路类型，遇到未知报头、序列缺失或重传冲突时会报错。输出仅描述候选边界和长度，不解释设备点位或实时值。
