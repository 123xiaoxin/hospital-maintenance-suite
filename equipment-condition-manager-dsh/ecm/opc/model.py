"""One lossless OPC envelope; transport validity never verifies physical meaning."""
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import math
import struct

from ..storage import normalize_time, utc_now

RULE_VERSION = 'opc-normalization-0.3.0'
DOMAINS = ('OPC_RAW_VALUE', 'WINCC_INTERNAL_VALUE', 'SIMULATED_ENGINEERING')
TYPES = {'Boolean': 'boolean', 'Bool': 'boolean', 'Int16': 'int16',
         'Float': 'float32', 'Float32': 'float32'}


def normalize(point, incoming, source_id, protocol, *, domain='OPC_RAW_VALUE',
              stale_seconds=5, now=None, event_id=None):
    if protocol not in ('opc_ua', 'opc_da_mock', 'honeywell_sim') or domain not in DOMAINS:
        raise ValueError('Only explicitly classified local OPC test values are enabled')
    simulated = protocol == 'honeywell_sim'
    if simulated != (domain == 'SIMULATED_ENGINEERING'):
        raise ValueError('Simulation and OPC value domains cannot be interchanged')
    now = normalize_time(now or utc_now())
    raw = incoming.get('raw_value')
    raw_type = incoming.get('raw_type', 'Null')
    code = incoming.get('source_status_code')
    timestamp_error = ''
    timestamps = {}
    for key in ('source_timestamp', 'server_timestamp'):
        value = incoming.get(key)
        try:
            timestamps[key] = normalize_time(value) if value is not None else None
        except ValueError:
            timestamps[key] = None
            timestamp_error = 'INVALID_'+key.upper()
    quality = incoming.get('quality', 'bad')
    if quality not in ('good', 'uncertain', 'bad', 'stale'):
        quality = 'bad'
    error = str(incoming.get('error', ''))
    valid_code=not simulated and type(code) is int and 0<=code<=(0xffffffff if protocol=='opc_ua' else 0xffff)
    native_quality='UNVERIFIED'
    if valid_code:
        masked=code & (0xc0000000 if protocol=='opc_ua' else 0xc0)
        native_quality=({0:'good',0x40000000:'uncertain'}.get(masked,'bad') if protocol=='opc_ua'
                        else {0xc0:'good',0x40:'uncertain'}.get(masked,'bad'))
        quality=native_quality
    elif not simulated and quality in ('good','uncertain'):
        quality,error='bad','MISSING_OR_INVALID_RAW_QUALITY_CODE'
    if simulated and (code is not None or incoming.get('server_timestamp') is not None):
        raise ValueError('In-process Honeywell simulator cannot manufacture wire quality/timestamps')
    value = None
    source_type = TYPES.get(raw_type, 'unknown')
    mapping = point['mapping']
    typ = mapping.get('type_conversion', {})
    expected = typ.get('ecm_representation', 'unknown')
    scale = mapping.get('linear_scaling') or {}
    if simulated and scale.get('enabled'):
        raise ValueError('Simulated engineering values cannot apply unknown physical scaling')
    format_adjustment = mapping.get('format_adjustment_raw', '')
    if quality in ('good', 'uncertain'):
        try:
            if source_type == 'boolean' and type(raw) is bool:
                value = int(raw)
            elif source_type == 'int16' and type(raw) is int and -32768 <= raw <= 32767:
                value = raw
            elif source_type == 'float32' and type(raw) in (int, float) and math.isfinite(raw):
                value = struct.unpack('<f', struct.pack('<f', raw))[0]
                if not math.isfinite(value):
                    raise ValueError('NONFINITE_FLOAT32')
            else:
                raise ValueError('RAW_TYPE_OR_VALUE_MISMATCH')
            allowed = expected == source_type or (expected in ('bool','boolean') and source_type=='boolean') or (expected == 'float32' and source_type == 'int16'
                and domain == 'OPC_RAW_VALUE' and format_adjustment == 'FloatToSignedWord')
            if not allowed:
                raise ValueError('EXPECTED_TYPE_MISMATCH')
            if scale.get('enabled') and domain == 'OPC_RAW_VALUE':
                # Pure conversion using the reviewed configuration, once only.
                value = float(Decimal(str(value))*Decimal(scale['coefficient'])+Decimal(scale['offset']))
            if timestamp_error:
                raise ValueError(timestamp_error)
            if timestamps['source_timestamp'] is None:
                raise ValueError('MISSING_SOURCE_TIMESTAMP')
            age = (datetime.fromisoformat(now.replace('Z','+00:00'))-
                   datetime.fromisoformat(timestamps['source_timestamp'].replace('Z','+00:00'))).total_seconds()
            if age < -10:
                raise ValueError('SOURCE_TIMESTAMP_IN_FUTURE')
            if age > stale_seconds:
                quality, value, error = 'stale', None, 'SOURCE_NOT_UPDATED'
        except (ValueError, TypeError, KeyError, OverflowError, struct.error) as exc:
            quality, value, error = 'bad', None, str(exc)
    if quality in ('bad', 'stale'):
        value = None
    raw_json = raw
    if type(raw) is float and not math.isfinite(raw):
        raw_json = {'non_finite': repr(raw)}
    conversion = {'rule_version': 'honeywell-simulation-1' if simulated else RULE_VERSION, 'value_domain': domain,
                  'native_quality':native_quality,
                  'wire_source_timestamp':incoming.get('source_timestamp'),
                  'wire_server_timestamp':incoming.get('server_timestamp'),
                  'wincc_type_raw': typ.get('original_wincc_type'),
                  'requested_opc_type_code_raw': typ.get('requested_opc_type_code_raw'),
                  'ecm_type': expected, 'format_adjustment_raw': format_adjustment,
                  'linear_scaling': scale,
                  'scaling_applied': bool(scale.get('enabled') and domain == 'OPC_RAW_VALUE' and value is not None),
                  'application_count': int(bool(scale.get('enabled') and domain == 'OPC_RAW_VALUE' and value is not None)),
                  'live_decoding_status': 'ISOLATED_TEST_ONLY', 'physical_role_status': 'UNVERIFIED'}
    identity_conversion={k:v for k,v in conversion.items() if not k.startswith('wire_')}
    identity = [source_id, mapping['mapping_id'], point['mapping_version'], protocol,
                timestamps['source_timestamp'], raw_json, raw_type, code, quality, identity_conversion]
    if timestamps['source_timestamp'] is None:
        identity.append(event_id or now)
    event_key = hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False,
                                        allow_nan=False, separators=(',',':')).encode()).hexdigest()
    return {'mapping_id': mapping['mapping_id'], 'point_id': point['id'],
            'device_id': point['device_id'], 'source_id': source_id, 'protocol': protocol,
            'raw_value': raw_json, 'raw_type': raw_type, 'value': value,
            'raw_quality_code': code, 'quality': quality, **timestamps,
            'ingested_at': now, 'observed_at': timestamps['source_timestamp'] if quality in ('good','uncertain') else now,
            'unit': point.get('unit') or '', 'semantic_status': 'UNVERIFIED',
            'physical_role_status': 'UNVERIFIED', 'sample_origin': 'SIMULATED',
            'mapping_version': point['mapping_version'], 'conversion': conversion,
            'event_key': event_key, 'error': error}
