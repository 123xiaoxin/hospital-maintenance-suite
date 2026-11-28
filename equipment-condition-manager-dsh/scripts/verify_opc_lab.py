"""Repeatable OPC acceptance with real test results, log and source hashes."""
import contextlib
import hashlib
import json
import logging
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import ecm


def utc():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


class Result(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.records = []
        self.started = {}
        self.outcomes = {}

    def startTest(self, test):
        self.started[test.id()] = time.monotonic()
        super().startTest(test)

    def addSuccess(self, test):
        self.outcomes[test.id()] = {'status': 'PASS'}
        super().addSuccess(test)

    def addFailure(self, test, error):
        self.outcomes[test.id()] = {'status': 'FAIL', 'failure': self._exc_info_to_string(error, test)}
        super().addFailure(test, error)

    def addError(self, test, error):
        self.outcomes[test.id()] = {'status': 'FAIL', 'error': self._exc_info_to_string(error, test)}
        super().addError(test, error)

    def addSkip(self, test, reason):
        self.outcomes[test.id()] = {'status': 'NOT_TESTED', 'reason': reason}
        super().addSkip(test, reason)

    def addSubTest(self, test, subtest, error):
        if error is not None:
            self.outcomes[test.id()] = {'status': 'FAIL', 'error': self._exc_info_to_string(error, test)}
        super().addSubTest(test, subtest, error)

    def stopTest(self, test):
        self.records.append({'test_id': test.id(), **self.outcomes.get(test.id(), {'status': 'NOT_TESTED'}),
                             'elapsed_seconds': round(time.monotonic() - self.started[test.id()], 3)})
        super().stopTest(test)


def main():
    folder = ROOT / '.test-temp'
    folder.mkdir(exist_ok=True)
    os.environ['TMP'] = os.environ['TEMP'] = str(folder)
    tempfile.tempdir = None
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    artifacts = ROOT / 'artifacts' / f'opc-lab-{stamp}'
    artifacts.mkdir(parents=True, exist_ok=True)
    log_path = artifacts / 'tests.log'
    files = ['ecm/drivers/opc_ua.py', 'ecm/drivers/opc_da.py', 'ecm/adapters.py',
             'scripts/opc_lab_server.py', 'scripts/verify_opc_lab.py', 'tests/test_opc_adapters.py',
             'requirements-opc.txt', 'docs/opc-adapters.md']
    digests = {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in files}
    report = {'started_at': utc(), 'command': 'python scripts/verify_opc_lab.py',
              'cwd': str(ROOT), 'source_sha256': digests, 'log_path': str(log_path),
              'scope': 'real encrypted OPC UA loopback and independent OPC DA mock, no production connection',
              'git_branch': subprocess.check_output(['git', 'branch', '--show-current'], cwd=ROOT, text=True).strip(),
              'git_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()}
    with log_path.open('w', encoding='utf-8') as output, contextlib.redirect_stderr(output):
        handler = logging.StreamHandler(output)
        handler.setLevel(logging.WARNING)
        logging.getLogger().addHandler(handler)
        try:
            suite = unittest.defaultTestLoader.discover(str(ROOT / 'tests'), pattern='test_opc_adapters.py')
            result = unittest.TextTestRunner(stream=output, verbosity=2, resultclass=Result).run(suite)
        finally:
            logging.getLogger().removeHandler(handler)
    from importlib import metadata
    report.update(finished_at=utc(), tests_run=result.testsRun,
        passed=sum(row['status'] == 'PASS' for row in result.records),
        failed=sum(row['status'] == 'FAIL' for row in result.records),
        skipped=len(result.skipped), errors=len(result.errors), tests=result.records,
        successful=result.wasSuccessful(), asyncua_version=metadata.version('asyncua'),
        source_unchanged=digests == {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in files},
        real_opc_ua={'status': 'BLOCKED', 'reason': 'no authorized industrial endpoint/certificate/account supplied'},
        real_opc_da={'status': 'BLOCKED', 'reason': 'no authorized isolated Windows COM/DCOM test environment'})
    destination = ROOT / 'docs' / 'opc-lab-test-results.json'
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({key: report[key] for key in ('successful', 'tests_run', 'passed', 'failed', 'skipped', 'source_unchanged', 'log_path')}))
    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    raise SystemExit(main())
