import pathlib
import hashlib
import subprocess
import tempfile
import unittest


SCRIPT = pathlib.Path(__file__).with_name('collector.ps1')


def run(*args):
    return subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(SCRIPT), *map(str, args)], capture_output=True, text=True, encoding='utf-8', errors='replace')


class CollectorTests(unittest.TestCase):
    def test_existing_file_copied_without_modifying_original(self):
        with tempfile.TemporaryDirectory() as temp:
            source = pathlib.Path(temp) / 'source.bin'
            source.write_bytes(b'\0\x1f\xfftest evidence')
            output = pathlib.Path(temp) / 'out'
            result = run('-OutputRoot', output, '-InputPath', source)
            self.assertEqual(result.returncode, 0, result.stderr)
            copies = list(output.glob('*/source.bin'))
            self.assertEqual(len(copies), 1)
            self.assertEqual(copies[0].read_bytes(), source.read_bytes())

            manifest = copies[0].parent / 'COPY_SHA256.txt'
            self.assertTrue(manifest.is_file())
            self.assertIn(hashlib.sha256(source.read_bytes()).hexdigest().upper(), manifest.read_text(encoding='utf-8-sig').upper())

    def test_open_writer_prevents_completed_copy(self):
        with tempfile.TemporaryDirectory() as temp:
            source = pathlib.Path(temp) / 'active.bin'
            source.write_bytes(b'initial')
            output = pathlib.Path(temp) / 'out'
            with source.open('r+b') as writer:
                writer.write(b'changed')
                writer.flush()
                result = run('-OutputRoot', output, '-InputPath', source)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(list(output.glob('*/active.bin')))
            self.assertFalse(list(output.glob('*/COPY_SHA256.txt')))

    def test_file_named_like_manifest_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temp:
            source = pathlib.Path(temp) / 'COPY_SHA256.txt'
            source.write_bytes(b'user evidence')
            output = pathlib.Path(temp) / 'out'
            result = run('-OutputRoot', output, '-InputPath', source)
            self.assertEqual(result.returncode, 0, result.stderr)
            copied = list(output.glob('*/COPY_SHA256.txt'))
            self.assertEqual(len(copied), 1)
            self.assertEqual(copied[0].read_bytes(), b'user evidence')
            self.assertTrue((copied[0].parent / '_COPY_SHA256.txt').is_file())

    def test_missing_source_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            result = run('-OutputRoot', temp, '-InputPath', pathlib.Path(temp) / 'missing.etl')
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(list(pathlib.Path(temp).glob('*/missing.etl')))


if __name__ == '__main__':
    unittest.main()
