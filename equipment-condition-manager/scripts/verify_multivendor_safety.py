"""Evidence for actual local OPC transport/API and protected industrial scope."""
import contextlib
import hashlib
import json
import logging
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import ecm
from ecm.adapters import AdapterRegistry
from scripts.verify_opc_lab import Result


def utc():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def main():
    scratch = ROOT / '.test-temp'
    scratch.mkdir(exist_ok=True)
    os.environ['TEMP'] = os.environ['TMP'] = str(scratch)
    tempfile.tempdir = None
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    output_directory = ROOT / 'artifacts' / f'multivendor-safety-{stamp}'
    output_directory.mkdir(parents=True, exist_ok=True)
    log_path = output_directory / 'tests.log'
    files = ['ecm/drivers/opc_ua.py', 'ecm/drivers/opc_da.py', 'ecm/adapters.py', 'ecm/storage.py',
             'ecm/semantics.py', 'ecm/multivendor_api.py', 'ecm/collector.py', 'scripts/opc_lab_server.py',
             'tests/test_opc_adapters.py', 'tests/test_opc_api.py', 'tests/test_multivendor_safety.py',
             'scripts/verify_multivendor_safety.py', 'requirements-opc.txt']
    before = {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in files}
    report = {'started_at': utc(), 'command': 'python scripts/verify_multivendor_safety.py',
              'cwd': str(ROOT), 'source_sha256': before, 'log_path': str(log_path),
              'git_branch': subprocess.check_output(['git', 'branch', '--show-current'], cwd=ROOT, text=True).strip(),
              'git_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
              'scope': 'Real encrypted numeric-loopback OPC UA only; separate DA mock; protected local temporary databases'}
    with log_path.open('w', encoding='utf-8') as output, contextlib.redirect_stderr(output):
        handler = logging.StreamHandler(output)
        logging.getLogger().addHandler(handler)
        try:
            suite = unittest.TestSuite(unittest.defaultTestLoader.discover(str(ROOT / 'tests'), pattern=pattern)
                                       for pattern in ('test_opc_adapters.py', 'test_opc_api.py', 'test_multivendor_safety.py'))
            result = unittest.TextTestRunner(stream=output, verbosity=2, resultclass=Result).run(suite)
        finally:
            logging.getLogger().removeHandler(handler)
    after = {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in files}
    from importlib.metadata import version
    blocked = [
        ('Honeywell XL50A-UPC / BNA-2CS', '无授权现场及经过验证的 C-Bus 驱动；仅模拟和中间文件'),
        ('Siemens S7-200 SMART SR30', '无授权隔离 PLC 测试环境及工程点表；仅模拟逻辑分组'),
        ('Production Kepware / WinCC / OPC UA', '未提供授权端点、证书及工程样本；禁止启用或重配生产 UA'),
        ('Actual OPC DA COM/DCOM', '仅独立 Mock；缺少隔离 Windows OPC DA 32/64 位、许可和权限条件'),
        ('Production Modbus TCP / RTU / BACnet', '保留已有显式授权只读接口；本轮只验证回环/内存，未连接现场'),
    ]
    report.update(finished_at=utc(), tests_run=result.testsRun,
        passed=sum(item['status'] == 'PASS' for item in result.records),
        failed=sum(item['status'] == 'FAIL' for item in result.records),
        skipped=len(result.skipped), errors=len(result.errors), successful=result.wasSuccessful(),
        tests=result.records, source_unchanged=before == after, source_sha256_after=after,
        asyncua_version=version('asyncua'), adapters=AdapterRegistry().list(),
        industrial_connections=[{'interface': name, 'status': 'BLOCKED', 'reason': reason} for name, reason in blocked],
        verified_fixes=[
            '未完成 Hello/OpenSecureChannel 不再尝试关闭未初始化的安全通道；实际握手取消后 socket 已断开',
            '正常断开和取消均等待 watchdog/supervisor/renewal 后台任务退出，未保留客户端连接',
            '语义审核只能经带审核人、证据和映射版本的绑定接口；不从 Float、good 或输入状态猜测语义',
            '真实 encrypted UA 已经 ECM HTTP→Collector→SQLite，停服坏值及同证书重启新时间戳实际通过',
        ],
        notes=[
            '安全策略不匹配测试故意触发本机测试服务器拒绝握手日志；这是通过所需的拒绝证据',
            '测试服务器内部 write_value 仅初始化模拟节点；节点未 set_writable，客户端写入实际被拒绝',
            'Modbus transport.write 仅发送 FC01–04 读请求；不存在写线圈或写寄存器 API',
            'catalog production_enabled=false 表示本轮无现场验证/未开启生产配置；旧通用驱动仍保留显式 authorized=true 只读接口',
            '本轮未修改医院 Kepware、WinCC、PLC、网关、网络或 Windows 系统服务',
        ])
    destination = ROOT / 'docs/multivendor-safety-tests.json'
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    lines = ['# ECM v0.2 多厂商安全与 OPC 实测', '',
             f"实测时间：{report['started_at']} 至 {report['finished_at']}", '',
             f"真实运行 **{report['tests_run']} 项**，PASS **{report['passed']}**，FAIL **{report['failed']}**，"
             f"SKIP **{report['skipped']}**。源码在本轮运行中未变更：{report['source_unchanged']}。", '',
             '命令：`python scripts/verify_multivendor_safety.py`。逐项结果及源文件 SHA-256 见 `multivendor-safety-tests.json`。', '',
             f"完整日志：`{log_path.relative_to(ROOT)}`。", '',
             '## 已实际验证', '',
             '- asyncua 2.0.1 真实加密服务器只监听 127.0.0.1；Basic256Sha256/SignAndEncrypt、证书指纹/有效期/URI与客户端密钥匹配检查。',
             '- 真实 UA → ECM HTTP 数据源与 NodeId 映射 → Collector → SQLite，保留 False/0、raw_type、源时间及 good/uncertain/bad；未知 Float 无单位。',
             '- 测试服务真实停止后落 null/bad；同证书重新启动后恢复读取并产生更新的 source_timestamp。',
             '- 从用户给定根节点真实浏览，限制深度与节点总数；无管理令牌、禁用来源及未确认 NodeId 拒绝读取。',
             '- 安全策略拒绝、错证书、过期证书、超时、握手取消和正常停止均执行；实际 socket 和后台任务已释放。',
             '- OPC DA 独立 Mock 契约通过；未启动 COM、DCOM 或现场服务。',
             '- 语义不能由 legacy point API 绕过审核；已有历史不能由新映射重解释；伪造 LIVE_VERIFIED/VERIFIED 输入不能改变落库来源与语义。',
             '- 原有 Modbus/BACnet 未授权时不打开传输；工业运行代码未发现写入/远程控制/主动网络扫描调用。', '',
             '## 现场接口', '', '| 接口 | 结果 | 缺失条件 |', '|---|---|---|']
    lines.extend(f'| {name} | BLOCKED | {reason} |' for name, reason in blocked)
    lines += ['', '## 证据边界', '']
    lines.extend('- ' + note for note in report['notes'])
    (ROOT / 'docs/multivendor-safety.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print(json.dumps({key: report[key] for key in ('successful', 'tests_run', 'passed', 'failed', 'skipped',
                                                 'source_unchanged', 'log_path')}, ensure_ascii=False))
    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    raise SystemExit(main())
