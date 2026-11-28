import copy
import json
import unittest
from pathlib import Path

from ecm.drivers.profiles import validate_profile, load_profile

EXAMPLES = Path(__file__).resolve().parents[1] / 'profiles' / 'examples'


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.profile = json.loads((EXAMPLES / 'simulated_ahu_modbus.json').read_text(encoding='utf-8'))

    def test_all_examples_schema_valid_and_only_tested(self):
        for path in EXAMPLES.glob('*.json'):
            with self.subTest(path=path):
                result = load_profile(path)
                self.assertEqual(result['verification_status'], 'tested')
                self.assertTrue(all(e['kind'] == 'simulation' for e in result['evidence']))

    def test_schema_version_rejected_before_any_other_validation(self):
        for value in ('2.0', 2, True, None):
            profile = dict(self.profile, schema_version=value)
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'schema_version'):
                validate_profile(profile)

    def test_integer_schema_version_and_id_alias_compatible(self):
        profile = dict(self.profile, schema_version=1, id=self.profile['profile_id'])
        self.assertIs(validate_profile(profile), profile)
        profile['id'] = 'different-id'
        with self.assertRaises(ValueError):
            validate_profile(profile)

    def test_profile_cannot_carry_site_endpoints_or_credentials(self):
        for field in ('host', 'port', 'com_port', 'password', 'token', 'credentials'):
            with self.subTest(field=field):
                profile = dict(self.profile, **{field: 'site-specific'})
                with self.assertRaises(ValueError):
                    validate_profile(profile)
                profile = copy.deepcopy(self.profile)
                profile['points'][0]['mapping'][field] = 'site-specific'
                with self.assertRaises(ValueError):
                    validate_profile(profile)

    def test_verified_requires_official_authorized_and_manual_evidence(self):
        profile = dict(self.profile, verification_status='verified')
        with self.assertRaises(ValueError):
            validate_profile(profile)
        # This exercises schema policy only; it is not a field verification claim.
        profile['evidence'] = [{'kind': kind, 'reference': 'test-fixture-only'} for kind in
            ('official_point_table', 'authorized_field_test', 'manual_comparison')]
        self.assertEqual(validate_profile(profile)['verification_status'], 'verified')

    def test_tested_requires_timezone_date_and_evidence(self):
        for change in ({'verified_at': None}, {'verified_at': '2026-10-08'},
                       {'verified_at': '2026-10-08T02:00:00'}, {'evidence': []}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_profile(dict(self.profile, **change))

    def test_duplicate_ids_and_invalid_decoder_are_rejected(self):
        profile = copy.deepcopy(self.profile)
        profile['points'].append(copy.deepcopy(profile['points'][0]))
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            validate_profile(profile)
        profile = copy.deepcopy(self.profile)
        profile['points'][0]['mapping']['register_count'] = 2
        with self.assertRaises(ValueError):
            validate_profile(profile)

    def test_driver_and_mapping_protocol_must_agree(self):
        with self.assertRaises(ValueError):
            validate_profile(dict(self.profile, driver_id='bacnet_ip'))

    def test_version_is_positive_integer_and_metadata_allowed(self):
        for version in (0, True, '1.0.0'):
            with self.subTest(version=version), self.assertRaises(ValueError):
                validate_profile(dict(self.profile, version=version))
        self.profile['points'][0]['mapping'].update(profile_id=self.profile['profile_id'], profile_version=1)
        validate_profile(self.profile)

    def test_empty_unit_rejected_and_dimensionless_unit_supported(self):
        self.profile['points'][0]['unit'] = ''
        with self.assertRaises(ValueError):
            validate_profile(self.profile)
        for unit in ('1', 'state'):
            self.profile['points'][0]['unit'] = unit
            validate_profile(self.profile)
