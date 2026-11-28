"""Offline importer boundary tests use invented samples, no industrial endpoints."""
import base64
import hashlib
from pathlib import Path
import unittest
from unittest.mock import patch

from ecm.multivendor.importers import (
    ImportValidationError, MAX_BYTES, capabilities, external_id, importer_registry,
    parse, parse_kepware, parse_wincc,
)

ROOT = Path(__file__).resolve().parents[1]


def kepware(content='Tag Name,Address,Data Type\nLabUnitA.LabFloat100,VD100,Float\n', **config):
    return {'source_key': 'test:offline-kepware', 'content': content, **config}


class MultivendorImporterTests(unittest.TestCase):
    def test_documented_kepware_sample_retains_fields_without_assigned_semantics(self):
        config = kepware((ROOT / 'examples/multivendor/kepware-simulated.csv').read_text(encoding='utf-8'), simulated=True)
        result = parse_kepware(config)
        self.assertEqual(result['mode'], 'offline')
        self.assertEqual(len(result['points']), 6)
        self.assertEqual(len([r for r in result['records'] if r['kind'] == 'channel']), 2)
        self.assertEqual(len([r for r in result['records'] if r['kind'] == 'controller']), 2)
        self.assertEqual({r['name'] for r in result['records'] if r['kind'] == 'equipment'}, {'LabUnitA', 'LabUnitB'})
        float_point = next(p for p in result['points'] if p['user_address'] == 'VD100')
        self.assertEqual(float_point['quantity'], 'unknown')
        self.assertEqual(float_point['unit'], '')
        self.assertEqual(float_point['mapping']['semantic_status'], 'UNVERIFIED')
        self.assertIsNone(float_point['mapping']['semantic_key'])
        self.assertEqual(float_point['mapping']['imported_fields']['Client Access'], 'Read/Write')
        self.assertTrue(float_point['mapping']['read_only'])
        self.assertEqual(result['samples'], [])
        self.assertTrue(result['raw_evidence']['simulated'])
        self.assertTrue(all(r['confirmation_status'] == 'unconfirmed' for r in result['relationships']))

    def test_wincc_intermediate_sample_keeps_item_id_and_display_groups(self):
        text = (ROOT / 'examples/multivendor/wincc-simulated.csv').read_text(encoding='utf-8')
        result = parse_wincc({'source_key': 'test:wincc', 'content': text, 'simulated': True})
        self.assertEqual(len(result['points']), 6)
        self.assertEqual({r['name'] for r in result['records'] if r['kind'] == 'equipment'}, {'LabUnitA', 'LabUnitB'})
        point = next(p for p in result['points'] if p['name'] == 'LabFloat100_B2')
        self.assertEqual(point['mapping']['full_item_id'], 'SimChannel2.SimPLC2.LabUnitB.LabFloat100')
        self.assertEqual(point['mapping']['native_address'], point['mapping']['full_item_id'])
        self.assertEqual(point['mapping']['screen'], '模拟LabUnitB画面')
        self.assertEqual(point['mapping']['sample_origin'], 'SIMULATED')
        self.assertTrue(any(r['metadata']['relationship_kind'] == 'display_group' for r in result['relationships']))
        self.assertFalse(result['raw_evidence']['proprietary_decoding'])

    def test_missing_context_does_not_invent_channels_or_controllers(self):
        result = parse_kepware(kepware())
        self.assertFalse(any(r['kind'] in ('channel', 'controller') for r in result['records']))
        self.assertFalse(any(r['relation_type'] == 'controls' for r in result['relationships']))
        self.assertNotIn('controller_external_id', result['points'][0])
        self.assertEqual(result['points'][0]['mapping']['full_item_id'], '')
        self.assertEqual(result['raw_evidence']['context_missing'], ['channel', 'controller'])
        self.assertTrue(next(r for r in result['records'] if r['kind'] == 'equipment')['metadata']['logical_only'])

    def test_user_context_is_evidence_not_a_verified_link(self):
        result = parse_kepware(kepware(context={'channel': 'C1', 'controller': 'D1', 'tag_group': 'LabUnitA'}))
        self.assertEqual(result['points'][0]['mapping']['full_item_id'], 'C1.D1.LabUnitA.LabUnitA.LabFloat100')
        self.assertEqual(result['points'][0]['mapping']['full_item_id_source'], 'provided_context_candidate')
        self.assertTrue(all(r['metadata'].get('physical_identity_verified') is False for r in result['records']))
        self.assertTrue(all(r['confirmation_status'] == 'unconfirmed' for r in result['relationships']))

    def test_conflicting_context_reports_row_without_accepting_an_ambiguous_scope(self):
        with self.assertRaises(ImportValidationError) as caught:
            parse_kepware(kepware('Tag Name,Address,Channel\nX,M1.1,C2\n', context={'channel': 'C1'}))
        self.assertEqual(caught.exception.errors[0]['row'], 2)
        self.assertIn('context.channel', str(caught.exception))

    def test_strict_utf8_gbk_base64_and_original_file_hash(self):
        text = 'Tag Name,Address,Data Type\n新LabUnitB.状态,M1.1,Boolean\n'
        raw = text.encode('gbk')
        config = {'source_key': 'test:gbk', 'content_base64': base64.b64encode(raw).decode(), 'encoding': 'gbk'}
        result = parse_kepware(config)
        self.assertEqual(result['points'][0]['mapping']['native_tag'], '新LabUnitB.状态')
        self.assertEqual(result['raw_evidence']['content_sha256'], hashlib.sha256(raw).hexdigest())
        self.assertEqual(result['raw_evidence']['encoding'], 'gbk')
        config['encoding'] = 'utf-8'
        with self.assertRaisesRegex(ValueError, '严格有效'):
            parse_kepware(config)
        config['encoding'] = 'gbk'; config['content_base64'] = 'invalid%'
        with self.assertRaises(ValueError):
            parse_kepware(config)

    def test_bom_semicolon_quoted_delimiter_and_cell_text_are_preserved(self):
        result = parse_kepware(kepware('\ufeffTag Name;Address;Description\nX;M1.1;" 中文;备注 "\n', delimiter=';'))
        self.assertEqual(result['points'][0]['mapping']['imported_fields']['Description'], ' 中文;备注 ')
        self.assertEqual(result['raw_evidence']['original_rows'][0]['Description'], ' 中文;备注 ')

    def test_column_mapping_supports_versioned_or_localized_headers(self):
        result = parse_kepware(kepware('点名,原地址,格式\nA.B,VD100,Float32\n',
                                      column_mapping={'tag_name': '点名', 'address': '原地址', 'data_type': '格式'}))
        self.assertEqual(result['points'][0]['mapping']['native_address'], 'VD100')
        self.assertEqual(result['points'][0]['object_type'], 'float')
        self.assertEqual(result['raw_evidence']['column_mapping']['tag_name'], '点名')

    def test_missing_required_columns_and_invalid_mapping_are_structured(self):
        for config, code in ((kepware('Data Type\nFloat\n'), 'MISSING_REQUIRED_COLUMN'),
                             (kepware(column_mapping={'tag_name': 'absent'}), 'MISSING_MAPPED_COLUMN'),
                             (kepware(column_mapping={'unknown': 'Address'}), 'UNKNOWN_MAPPING_FIELD')):
            with self.subTest(config=config), self.assertRaises(ImportValidationError) as caught:
                parse_kepware(config)
            self.assertTrue(any(e['code'] == code for e in caught.exception.errors))

    def test_ambiguous_headers_require_explicit_mapping(self):
        text = 'Tag Name,TagName,Address\nX,Y,M1.1\n'
        with self.assertRaises(ImportValidationError) as caught:
            parse_kepware(kepware(text))
        self.assertEqual(caught.exception.errors[0]['code'], 'AMBIGUOUS_COLUMN')
        result = parse_kepware(kepware(text, column_mapping={'tag_name': 'TagName'}))
        self.assertEqual(result['points'][0]['name'], 'Y')

    def test_identical_tag_duplicates_skip_and_conflicting_duplicates_report_all(self):
        content = 'Tag Name,Address,Data Type\nX,M1.1,Boolean\nX,M1.1,Boolean\n'
        result = parse_kepware(kepware(content))
        self.assertEqual(len(result['points']), 1)
        self.assertEqual(result['raw_evidence']['duplicate_rows_skipped'], 1)
        self.assertEqual(result['raw_evidence']['rows_count'], 2)
        with self.assertRaises(ImportValidationError) as caught:
            parse_kepware(kepware(content + 'X,M2.1,Boolean\nX,M3.1,Boolean\n'))
        self.assertEqual([error['row'] for error in caught.exception.errors], [4, 5])

    def test_same_names_across_native_scopes_never_merge(self):
        content = 'Tag Name,Address,Channel,Device\nLabUnitA.X,M1.1,C1,D1\nLabUnitA.X,M1.1,C2,D2\n'
        result = parse_kepware(kepware(content))
        self.assertEqual(len(result['points']), 2)
        self.assertEqual(len({p['external_id'] for p in result['points']}), 2)
        self.assertEqual(len({p['equipment_external_id'] for p in result['points']}), 2)
        self.assertEqual({r['name'] for r in result['records'] if r['kind'] == 'equipment'}, {'LabUnitA'})

    def test_native_identity_is_independent_of_row_order_and_import_file_hash(self):
        a = parse_kepware(kepware('Tag Name,Address\nX,M1.1\nY,VD100\n'))
        b = parse_kepware(kepware('Tag Name,Address\nY,VD100\nX,M1.1\n'))
        by_id = lambda data: {point['external_id']: point for point in data['points']}
        self.assertEqual(by_id(a), by_id(b))
        self.assertNotEqual(a['raw_evidence']['content_sha256'], b['raw_evidence']['content_sha256'])
        self.assertEqual(a['points'][0]['external_id'], external_id('kepware_csv', 'point', '', '', '', 'X'))

    def test_unknown_type_and_engineering_unit_are_retained_without_inference(self):
        result = parse_kepware(kepware('Tag Name,Address,Data Type,Eng. Units,Scaling,Raw Low\nTemperature,VD100,SecretPLCType,degC,Linear,0\n'))
        point = result['points'][0]
        self.assertEqual((point['quantity'], point['unit'], point['object_type']), ('unknown', '', 'unknown'))
        self.assertEqual(point['mapping']['source_engineering_units'], 'degC')
        self.assertEqual(point['mapping']['source_scaling'], {'scaling': 'Linear', 'raw_low': '0'})
        self.assertTrue(any(w['code'] == 'UNKNOWN_DATA_TYPE' for w in result['raw_evidence']['warnings']))

    def test_wincc_does_not_derive_a_plc_from_the_item_text(self):
        result = parse_wincc({'source_key': 'test:wincc', 'content':
            'Variable Name,OPC Item ID,Group,Connection\nLabFloat100_B1,Chan.PLC.LabUnitB.LabFloat100,LabUnitB,kep\n'})
        self.assertFalse(any(r['kind'] in ('channel', 'controller') for r in result['records']))
        self.assertEqual(result['points'][0]['mapping']['native_tag'], 'LabFloat100_B1')
        self.assertEqual(result['points'][0]['mapping']['full_item_id'], 'Chan.PLC.LabUnitB.LabFloat100')
        self.assertEqual(result['points'][0]['mapping']['semantic_status'], 'UNVERIFIED')

    def test_row_column_count_errors_are_reported_together(self):
        with self.assertRaises(ImportValidationError) as caught:
            parse_kepware(kepware('Tag Name,Address\nX,M1.1,extra\nY\nZ,\n'))
        self.assertEqual([error['row'] for error in caught.exception.errors], [2, 3, 4])
        self.assertEqual(caught.exception.errors[0]['code'], 'COLUMN_COUNT_MISMATCH')

    def test_invalid_body_paths_credentials_and_oversize_are_rejected(self):
        cases = [{}, kepware(content=''), kepware(encoding='latin-1'), kepware(content_base64='WA=='),
                 kepware(path='C:/production.mcp'), kepware(url='https://industrial.local/'),
                 kepware(context={'password': 'never-store'}), kepware(simulated='true'),
                 kepware(delimiter='|'), kepware('x' * (MAX_BYTES + 1)),
                 kepware('Tag Name,Tag Name,Address\nX,X,M1.1\n')]
        for config in cases:
            with self.subTest(config_keys=list(config)), self.assertRaises(ValueError):
                parse_kepware(config)

    def test_registry_is_offline_and_parsing_opens_no_network_or_files(self):
        self.assertEqual(set(importer_registry()), {'kepware_csv', 'wincc_csv'})
        self.assertTrue(all(not c['network_access'] and not c['supports_read'] for c in capabilities()))
        with patch('socket.socket', side_effect=AssertionError('no network')), patch('builtins.open', side_effect=AssertionError('no files')):
            result = parse('kepware_csv', kepware())
        self.assertFalse(result['raw_evidence']['network_scanned'])
        self.assertEqual(result['raw_evidence']['real_export_compatibility'], 'BLOCKED')
        with self.assertRaisesRegex(ValueError, '未知'):
            parse('mcp', kepware())

    def test_long_names_use_bounded_alias_without_losing_native_identity(self):
        native = 'A.' + 'X' * 240
        result = parse_kepware(kepware(f'Tag Name,Address\n{native},VD100\n'))
        self.assertLessEqual(len(result['points'][0]['name']), 200)
        self.assertEqual(result['points'][0]['mapping']['native_tag'], native)

    def test_credential_columns_cannot_be_preserved_in_raw_import_evidence(self):
        with self.assertRaises(ImportValidationError) as caught:
            parse_kepware(kepware('Tag Name,Address,Password\nX,M1.1,never-store\n'))
        self.assertEqual(caught.exception.errors[0]['code'], 'CREDENTIAL_COLUMN_REJECTED')
        self.assertNotIn('never-store', str(caught.exception))

    def test_exact_item_whitespace_is_preserved_in_mapping_and_evidence(self):
        result = parse_wincc({'source_key': 'test:item', 'content': 'Variable Name,OPC Item ID\nX,"  C.D.G.Item  "\n'})
        self.assertEqual(result['points'][0]['mapping']['full_item_id'], '  C.D.G.Item  ')
        self.assertEqual(result['raw_evidence']['original_rows'][0]['OPC Item ID'], '  C.D.G.Item  ')


if __name__ == '__main__':
    unittest.main()
