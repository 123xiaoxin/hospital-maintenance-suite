"""Restore the original workbench to a NEW directory and run its regression suite."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
from ecm.cli import restore


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--baseline', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--report', default=str(PROJECT/'docs'/'rollback-report.json'))
    args = parser.parse_args()
    baseline, output = Path(args.baseline).absolute(), Path(args.output).absolute()
    if output.exists():
        raise ValueError('恢复演练输出已存在，请指定新目录')
    output.mkdir(parents=True)
    manifest = json.loads((baseline/'manifest.json').read_text(encoding='utf-8'))
    with zipfile.ZipFile(baseline/'original-source.zip') as archive:
        for item in archive.infolist():
            relative = Path(item.filename)
            if relative.is_absolute() or '..' in relative.parts:
                raise ValueError('源码备份路径无效')
            archive.extract(item, output)
    for name, digest in manifest['files'].items():
        if hashlib.sha256((output/name).read_bytes()).hexdigest() != digest:
            raise ValueError('恢复源码哈希不一致')
    source_database = baseline/'wechat-maintenance-monitor'/'records.sqlite3'
    recovered = output/'wechat-maintenance-monitor'/'records.sqlite3'
    database = restore(source_database, recovered)
    temp = output/'test-temp'
    temp.mkdir()
    environment = dict(os.environ, TMP=str(temp), TEMP=str(temp), PYTHONUTF8='1', ECM_ENABLED='0')
    run = subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-q'],
                         cwd=output/'wechat-maintenance-monitor', env=environment, capture_output=True, text=True)
    report = {'source_files_verified': len(manifest['files']), 'database': database,
              'original_application_regression_exit_code': run.returncode, 'test_output': run.stdout+run.stderr,
              'original_workspace_overwritten': False, 'recovered_directory': str(output)}
    Path(args.report).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if run.returncode:
        sys.exit(run.returncode)


if __name__ == '__main__':
    main()
