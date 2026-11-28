"""JSON Schema validation plus protocol-specific semantic validation."""
import json
from datetime import datetime
from pathlib import Path
from .base import ConfigurationError, DependencyError
from .decoding import validate_mapping
from .bacnet_ip import validate_bacnet_mapping

SCHEMA_PATH = Path(__file__).resolve().parents[2] / 'profiles' / 'schema.json'


def validate_profile(profile):
    if not isinstance(profile, dict):
        raise ConfigurationError('profile must be an object')
    if isinstance(profile.get('schema_version'), bool) or profile.get('schema_version') not in (1, '1.0'):
        raise ConfigurationError('unsupported profile schema_version (expected 1.0)')
    if profile.get('id') and profile['id'] != profile.get('profile_id'):
        raise ConfigurationError('profile id aliases must agree')
    try:
        from jsonschema import Draft202012Validator, FormatChecker
    except ImportError as exc:
        raise DependencyError('profile validation requires jsonschema==4.26.0') from exc
    checker = FormatChecker()
    @checker.checks('date-time', raises=(ValueError, TypeError))
    def zoned_datetime(value):
        if not isinstance(value, str):
            return True
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return 'T' in value.upper() and parsed.tzinfo is not None and parsed.utcoffset() is not None
    schema = json.loads(SCHEMA_PATH.read_text(encoding='utf-8'))
    errors = sorted(Draft202012Validator(schema, format_checker=checker).iter_errors(profile),
                    key=lambda error: str(list(error.path)))
    if errors:
        error = errors[0]
        location = '.'.join(str(part) for part in error.path) or 'profile'
        raise ConfigurationError(f'{location}: {error.message}')
    seen = set()
    for point in profile['points']:
        if point['id'] in seen:
            raise ConfigurationError(f'duplicate profile point id: {point["id"]}')
        seen.add(point['id'])
        if profile['driver_id'] in ('modbus_tcp', 'modbus_rtu'):
            validate_mapping(point['mapping'])
        else:
            validate_bacnet_mapping(point['mapping'])
    # No profile key, including mappings, accepts site endpoints or credentials.
    # Schema additionalProperties=false protects every nested object.
    return profile


def load_profile(path):
    return validate_profile(json.loads(Path(path).read_text(encoding='utf-8-sig')))
