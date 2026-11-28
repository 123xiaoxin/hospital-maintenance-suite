"""Offline copy boundaries, privacy, traceability and known intermediate import."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ecm.honeywell.evidence import inventory, authorized_root
ROOT = Path(__file__).resolve().parents[1]


class EvidenceIndexTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir=ROOT/'.test-temp')
        self.root=Path(self.temp.name)/'authorized-business-copy';self.root.mkdir()
        self.export=self.root/'engineering.json'
        self.export.write_bytes((ROOT/'examples/v02/symmetre-intermediate.json').read_bytes())
        (self.root/'old.exe').write_bytes(b'THIS IS NOT EXECUTABLE; static fixture')
        (self.root/'unknown.bin').write_bytes(b'\x00\xffnot a point table')
        (self.root/'license.lic').write_bytes(b'NEVER READ THIS SECRET')
        (self.root/'settings.ini').write_bytes(b'password=DO_NOT_READ')
        (self.root/'Users').mkdir();(self.root/'Users/private.txt').write_bytes(b'PRIVATE')

    def tearDown(self):self.temp.cleanup()

    def test_explicit_copy_required_and_network_profile_rejected(self):
        for path,authorized in ((self.root,False),('\\\\127.0.0.1\\share',True),(Path.home(),True),(self.root/'Users',True)):
            with self.subTest(path=path),self.assertRaises(ValueError):authorized_root(path,authorized)

    def test_default_index_reads_no_file_content_or_personal_directory(self):
        with patch.object(Path,'open',side_effect=AssertionError('Content must remain unread')):
            result=inventory(self.root,authorized_copy=True)
        self.assertEqual(len(result['files']),5)
        self.assertTrue(all(r['sha256'] is None for r in result['files']))
        self.assertEqual(result['hashed_bytes'],0)
        self.assertNotIn('private.txt',json.dumps(result))
        self.assertNotIn('DO_NOT_READ',json.dumps(result))

    def test_explicit_sanitized_export_hash_known_schema_and_source_unchanged(self):
        before={p:hashlib.sha256(p.read_bytes()).hexdigest() for p in self.root.rglob('*') if p.is_file()}
        result=inventory(self.root,authorized_copy=True,sanitized_files=['engineering.json','unknown.bin','old.exe','license.lic'])
        rows={r['name']:r for r in result['files']}
        self.assertEqual(rows['engineering.json']['format_status'],'ECM_INTERMEDIATE_SCHEMA_VALIDATED')
        self.assertEqual(rows['engineering.json']['sha256'],before[self.export])
        self.assertGreater(rows['engineering.json']['points'],0)
        self.assertEqual(rows['unknown.bin']['format_status'],'UNVERIFIED')
        self.assertIsNone(rows['license.lic']['sha256'])
        self.assertEqual(rows['license.lic']['content_status'],'SECRET_CONTENT_NOT_READ')
        self.assertTrue(all(hashlib.sha256(p.read_bytes()).hexdigest()==digest for p,digest in before.items()))

    def test_unknown_json_and_binary_not_decoded_as_points(self):
        self.export.write_text('{"unknown_format": "not an export"}',encoding='utf-8')
        result=inventory(self.root,authorized_copy=True,sanitized_files=['engineering.json','unknown.bin'])
        self.assertTrue(all(r['format_status']=='UNVERIFIED' for r in result['files']))
        self.assertNotIn('not an export',json.dumps(result))

    def test_relative_allowlist_and_size_entry_bounds(self):
        for selections in (['../outside'],[str(self.export.resolve())],['unknown.bin:stream'],['absent.json']):
            with self.subTest(selections=selections),self.assertRaises(ValueError):
                inventory(self.root,authorized_copy=True,sanitized_files=selections)
        with self.assertRaises(ValueError):inventory(self.root,authorized_copy=True,max_files=2)
        with self.assertRaises(ValueError):inventory(self.root,authorized_copy=True,sanitized_files=['engineering.json'],max_bytes=1)

    def test_hardlink_is_not_read(self):
        os.link(self.root/'unknown.bin',self.root/'alias.bin')
        result=inventory(self.root,authorized_copy=True)
        self.assertNotIn('unknown.bin',[r['name'] for r in result['files']])
        self.assertGreaterEqual(sum(e['reason']=='NONREGULAR_OR_HARDLINK_SKIPPED' for e in result['excluded']),2)

    def test_other_profile_and_secret_root_or_ancestor_rejected(self):
        for relative in ('Users/other-user', 'license-backup', 'vault/copy', 'passwords/copy'):
            path=Path(self.temp.name)/relative;path.mkdir(parents=True,exist_ok=True)
            with self.subTest(path=path),self.assertRaises(ValueError):
                inventory(path,authorized_copy=True)


if __name__=='__main__':unittest.main()
