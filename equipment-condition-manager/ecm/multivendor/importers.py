"""Evidence-preserving CSV imports, not proprietary project decoders.

Kepware field names and export scope follow PTC's CSV Import and Export help.
WinCC input is ECM's documented intermediate format, not a native .mcp parser.
"""
import base64
import binascii
import csv
import hashlib
import io
import json

from ..drivers.base import utc_now
from ..storage import reject_secrets
from ..wincc_types import WINCC_TYPES, normalize_wincc_type

MAX_BYTES = 3_000_000
MAX_ROWS = 10_000
PTC_CSV_DOCUMENTATION = 'https://support.ptc.com/help/kepware/kepware_server/en/kepware/server/csv-import-export.html'


class ImportValidationError(ValueError):
    """All encountered CSV errors are reviewable before anything is committed."""
    def __init__(self, errors):
        self.errors = errors
        self.code = 'IMPORT_VALIDATION_FAILED'
        super().__init__('；'.join(
            f"第 {error['row']} 行：{error['message']}" if error.get('row') else error['message']
            for error in errors))


def external_id(adapter_id, kind, *native_identity):
    """Stable within source_key; raw native identifiers never become display IDs."""
    identity = json.dumps(list(native_identity), ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    return f'{adapter_id}:{kind}:' + hashlib.sha256(identity.encode('utf-8')).hexdigest()[:32]


def _error(code, message, row=None, **details):
    return {'code': code, 'message': message, **({'row': row} if row is not None else {}), **details}


def _text(value, field, required=False, maximum=500):
    if not isinstance(value, str) or len(value) > maximum or (required and not value.strip()):
        raise ValueError(f'{field} 为空、不是文本或超过 {maximum} 字符')
    return value


def _content(config):
    if not isinstance(config, dict):
        raise ValueError('导入配置必须为对象')
    reject_secrets(config)
    if any(config.get(key) for key in ('path', 'file_path', 'url', 'endpoint')):
        raise ValueError('离线导入只接受上传正文，不读取路径、网址或工业端点')
    _text(config.get('source_key', ''), 'source_key', True)
    if ('content' in config) == ('content_base64' in config):
        raise ValueError('必须且只能提供 content 或 content_base64')
    encoding = config.get('encoding', 'utf-8')
    if not isinstance(encoding, str):
        raise ValueError('encoding 必须是 utf-8 或 gbk')
    encoding = encoding.lower().replace('_', '-')
    encoding = {'utf8': 'utf-8', 'utf-8-sig': 'utf-8', 'cp936': 'gbk'}.get(encoding, encoding)
    if encoding not in ('utf-8', 'gbk'):
        raise ValueError('encoding 仅支持 utf-8 或 gbk，不自动猜测编码')
    try:
        if 'content_base64' in config:
            encoded = config['content_base64']
            if not isinstance(encoded, str) or len(encoded) > (MAX_BYTES + 2) // 3 * 4:
                raise ValueError('Base64 正文格式无效或超过 3 MB')
            raw = base64.b64decode(encoded, validate=True)
            content = raw.decode(encoding, errors='strict')
        else:
            content = config['content']
            if not isinstance(content, str):
                raise ValueError('content 必须为文本')
            raw = content.encode(encoding, errors='strict')
    except (UnicodeError, binascii.Error):
        raise ValueError(f'上传正文不是严格有效的 {encoding} / Base64；请明确选择正确编码') from None
    if not raw or len(raw) > MAX_BYTES or not content.strip():
        raise ValueError('上传正文为空或超过 3 MB')
    if 'simulated' in config and type(config['simulated']) is not bool:
        raise ValueError('simulated 必须为布尔值')
    delimiter = config.get('delimiter', ',')
    delimiter = {'comma': ',', 'semicolon': ';'}.get(delimiter, delimiter) if isinstance(delimiter, str) else delimiter
    if delimiter not in (',', ';'):
        raise ValueError('delimiter 仅支持逗号或分号')
    return content.lstrip('\ufeff'), raw, encoding, delimiter


COMMON_FIELDS = {
    'channel': ('Channel', 'Channel Name', '通道'),
    'controller': ('Device', 'Controller', 'Device Name', '控制器'),
    'tag_group': ('Tag Group', 'TagGroup', 'Tag 分组'),
    'equipment': ('Equipment', 'Equipment Name', '设备分组'),
    'full_item_id': ('Full Item ID', 'Item ID', 'OPC Item ID'),
}
KEPWARE_FIELDS = {
    **COMMON_FIELDS,
    'tag_name': ('Tag Name', 'TagName'), 'address': ('Address',),
    'data_type': ('Data Type', 'DataType'), 'respect_data_type': ('Respect Data Type',),
    'client_access': ('Client Access',), 'scan_rate': ('Scan Rate',),
    'scaling': ('Scaling',), 'raw_low': ('Raw Low',), 'raw_high': ('Raw High',),
    'scaled_low': ('Scaled Low',), 'scaled_high': ('Scaled High',),
    'scaled_data_type': ('Scaled Data Type',), 'clamp_low': ('Clamp Low',),
    'clamp_high': ('Clamp High',), 'engineering_units': ('Eng. Units', 'Engineering Units'),
    'description': ('Description',), 'negate_value': ('Negate Value',),
}
WINCC_FIELDS = {
    **COMMON_FIELDS,
    'variable_name': ('Variable Name', 'Variable', '变量名'),
    'group': ('Group', 'Group Name', '分组'),
    'connection': ('Connection', 'Connection Name', '连接名'),
    'item_id': ('OPC Item ID', 'Item ID', 'Full Item ID', '原始 OPC Item ID'),
    'data_type': ('Data Type', 'DataType', '数据类型'),
    'source': ('Source', '来源'), 'remarks': ('Remarks', 'Remark', '备注'),
    'screen': ('Screen', 'Screen Name', '对应画面'),
    'binding_evidence': ('Binding Evidence', '绑定证据'),
}


def _columns(columns, aliases, explicit, required):
    if not isinstance(explicit, dict) or any(not isinstance(key, str) or not isinstance(value, str)
                                              for key, value in explicit.items()):
        raise ValueError('column_mapping 必须为语义字段到 CSV 表头的文本对象')
    errors, mapping = [], {}
    for field, column in explicit.items():
        if field not in aliases:
            errors.append(_error('UNKNOWN_MAPPING_FIELD', f'未知列映射字段：{field}'))
        elif column not in columns:
            errors.append(_error('MISSING_MAPPED_COLUMN', f'映射表头不存在：{column}', field=field))
        else:
            mapping[field] = column
    normalized = {}
    for column in columns:
        normalized.setdefault(column.strip().casefold(), []).append(column)
    for field, choices in aliases.items():
        if field in explicit:
            continue
        matches = [column for choice in choices for column in normalized.get(choice.casefold(), [])]
        matches = list(dict.fromkeys(matches))
        if len(matches) > 1:
            errors.append(_error('AMBIGUOUS_COLUMN', f'{field} 对应多个表头，请显式列映射', columns=matches))
        elif matches:
            mapping[field] = matches[0]
    for field in required:
        if field not in mapping:
            errors.append(_error('MISSING_REQUIRED_COLUMN', f'缺少必需列：{aliases[field][0]}', field=field))
    if errors:
        raise ImportValidationError(errors)
    return mapping


def _csv_rows(content, delimiter):
    try:
        reader = csv.DictReader(io.StringIO(content, newline=''), delimiter=delimiter, strict=True)
        columns = reader.fieldnames or []
        if not columns or any(not column.strip() for column in columns) or len(columns) != len(set(columns)):
            raise ValueError('CSV 需要非空且唯一的表头')
        # Stop as soon as the documented row bound is exceeded.
        rows = []
        for row in reader:
            rows.append(row)
            if len(rows) > MAX_ROWS:
                raise ValueError('CSV 每批最多 10000 行')
    except csv.Error as exc:
        raise ImportValidationError([_error('INVALID_CSV', f'CSV 格式无效：{exc}')]) from None
    if not rows:
        raise ValueError('CSV 至少需要一行 Tag / 变量')
    return columns, rows


TYPE_IDS = {
    'boolean': 'boolean', 'bool': 'boolean', 'bit': 'boolean',
    'byte': 'integer', 'char': 'integer', 'word': 'integer', 'short': 'integer',
    'dword': 'integer', 'long': 'integer', 'llong': 'integer', 'bcd': 'integer',
    'l bcd': 'integer', 'lbcd': 'integer', 'int': 'integer', 'integer': 'integer',
    'int16': 'integer', 'int32': 'integer', 'int64': 'integer', 'uint16': 'integer',
    'uint32': 'integer', 'uint64': 'integer', 'unsigned16': 'integer', 'unsigned32': 'integer',
    'signed16': 'integer', 'signed32': 'integer', 'float': 'float', 'float32': 'float',
    'float64': 'float', 'double': 'float', 'real': 'float', 'string': 'string',
}


def _display_name(native, identity):
    # Native full strings remain in mapping/evidence. Only the display alias is bounded.
    if len(native) <= 200:
        return native
    return native[:165] + ' [' + identity[-32:] + ']'


def _parse(config, adapter_id):
    content, raw, encoding, delimiter = _content(config)
    kepware = adapter_id == 'kepware_csv'
    aliases = KEPWARE_FIELDS if kepware else WINCC_FIELDS
    required = ('tag_name', 'address') if kepware else ('variable_name', 'item_id')
    columns, rows = _csv_rows(content, delimiter)
    mapping = _columns(columns, aliases, config.get('column_mapping', {}), required)
    context = config.get('context', {})
    if not isinstance(context, dict):
        raise ValueError('context 必须为对象')
    for field in ('channel', 'controller', 'tag_group', 'equipment', 'connection'):
        if field in context:
            _text(context[field], f'context.{field}')
    simulated = config.get('simulated', False)
    origin = 'SIMULATED' if simulated else 'IMPORTED'
    content_hash = hashlib.sha256(raw).hexdigest()
    source_key = config['source_key']
    records, relationships, points = {}, {}, {}
    warnings, errors, native_points = [], [], {}
    missing_context = set()
    duplicate_rows = 0

    def node(kind, native_identity, name, proof, address='', **metadata):
        identifier = external_id(adapter_id, kind, *native_identity)
        if identifier not in records:
            records[identifier] = {
                'external_id': identifier, 'kind': kind,
                'name': _display_name(name, identifier), 'address': address,
                'protocol': 'opc_logical_configuration', 'identification_status': 'identified',
                'evidence': [proof], 'metadata': {'adapter_id': adapter_id, 'offline': True,
                    'logical_only': True, 'physical_identity_verified': False,
                    'data_origin': origin, 'verification_status': 'UNVERIFIED',
                    'native_identity': list(native_identity), **metadata}}
        return identifier

    def relation(source, target, relation_type, proof, relation_kind):
        key = source, target, relation_type
        if key not in relationships:
            relationships[key] = {'source_external_id': source, 'target_external_id': target,
                'relation_type': relation_type, 'confirmation_status': 'unconfirmed',
                'evidence': [proof], 'metadata': {'relationship_kind': relation_kind,
                    'physical_link_verified': False, 'verification_status': 'UNVERIFIED'}}

    for line, row in enumerate(rows, 2):
        if None in row or any(value is None for value in row.values()):
            errors.append(_error('COLUMN_COUNT_MISMATCH', '列数与表头不符', line))
            continue
        try:
            reject_secrets(row)
        except ValueError as exc:
            errors.append(_error('CREDENTIAL_COLUMN_REJECTED', str(exc), line))
            continue
        values = {field: row[column] for field, column in mapping.items()}
        native = values.get('tag_name' if kepware else 'variable_name', '')
        address = values.get('address' if kepware else 'item_id', '')
        try:
            _text(native, '原生 Tag / 变量名', True, 500)
            _text(address, '原始地址 / OPC Item ID', True, 500)
            selected_context = {}
            for field in ('channel', 'controller', 'tag_group', 'equipment', 'connection'):
                row_value = values.get(field, '')
                context_value = context.get(field, '')
                if row_value.strip() and context_value.strip() and row_value != context_value:
                    raise ValueError(f'行 {field} 与提供的 context.{field} 不一致；请拆分批次或移除全局限定')
                selected_context[field] = _text(row_value if row_value.strip() else context_value, field)
            full_item = values.get('full_item_id', '') if kepware else address
            if full_item:
                _text(full_item, '完整 Item ID', True, 500)
            raw_type = values.get('data_type', '')
            _text(raw_type, 'Data Type', False, 200)
        except ValueError as exc:
            errors.append(_error('INVALID_ROW', str(exc), line))
            continue
        channel, controller, tag_group = (selected_context[field] for field in ('channel', 'controller', 'tag_group'))
        connection = selected_context['connection']
        native_identity = (channel, controller, tag_group, native) if kepware else (connection, native)
        point_id = external_id(adapter_id, 'point', *native_identity)
        previous = native_points.get(point_id)
        if previous is not None:
            if previous['row'] != row:
                errors.append(_error('CONFLICTING_DUPLICATE_TAG', '同一原生身份的 Tag / 变量字段冲突，不能覆盖', line,
                                     first_row=previous['line'], native_tag=native))
            else:
                duplicate_rows += 1
                warnings.append(_error('DUPLICATE_ROW_SKIPPED', '完全相同的原生 Tag 行仅保留一次', line,
                                       first_row=previous['line'], native_tag=native))
            continue
        native_points[point_id] = {'row': row, 'line': line}
        proof = {'kind': 'simulated_offline_csv' if simulated else 'offline_csv_import',
            'reference': source_key, 'content_sha256': content_hash, 'row': line,
            'adapter_id': adapter_id, 'native_tag': native,
            'note': '原生身份来自上传文本；不代表物理链路或工况语义已核对'}
        if kepware:
            prefix = native.rsplit('.', 1)[0] if '.' in native else ''
            group = '.'.join(value for value in (tag_group, prefix) if value) or '待补设备归属'
            group_kind = 'opc_group'
        else:
            group = values.get('group', '') or '待补设备归属'
            group_kind = 'display_group'
        equipment_name = selected_context['equipment'] or group
        equipment_identity = ((channel, controller, equipment_name) if kepware
                              else (connection, equipment_name))
        equipment_id = node('equipment', equipment_identity, equipment_name, proof,
                            logical_group=True, relationship_kind=group_kind,
                            context_missing=not bool(selected_context['equipment']))
        channel_id = node('channel', (channel,), channel, proof, declared_context=True) if channel else None
        controller_id = node('controller', (channel, controller), controller, proof,
                             declared_context=True) if controller else None
        if channel_id and controller_id:
            relation(channel_id, controller_id, 'contains', proof, 'opc_group')
        if controller_id:
            relation(controller_id, equipment_id, 'contains', proof, group_kind)
        elif channel_id:
            relation(channel_id, equipment_id, 'contains', proof, group_kind)
        for field in ('channel', 'controller'):
            if not selected_context[field]:
                missing_context.add(field)
        if not group or group == '待补设备归属':
            missing_context.add('tag_group' if kepware else 'group')
        if kepware and not full_item and channel and controller:
            # PTC defines dot-separated group prefixes. The proposed full Item is
            # context-derived configuration, not a verified live server Item.
            full_item = '.'.join(part for part in (channel, controller, tag_group, native) if part)
            full_item_source = 'provided_context_candidate'
        else:
            full_item_source = 'explicit_csv' if full_item else 'missing'
        object_type = TYPE_IDS.get(raw_type.strip().lower(), 'unknown')
        if not kepware and raw_type in WINCC_TYPES:
            object_type = normalize_wincc_type(raw_type)['ecm_type']
        if object_type == 'unknown':
            warnings.append(_error('UNKNOWN_DATA_TYPE', '数据类型未知或缺失；原文字段保留，不推断物理语义', line,
                                   native_tag=native, raw_type=raw_type))
        point_mapping = {'native_tag': native, 'native_address': address,
            'full_item_id': full_item, 'full_item_id_source': full_item_source,
            'raw_type': raw_type, 'semantic_key': None, 'semantic_status': 'UNVERIFIED',
            'quantity': 'unknown', 'unit': '', 'adapter_id': adapter_id,
            'imported_fields': dict(row), 'source_context': selected_context,
            'sample_origin': origin,
            'source_engineering_units': values.get('engineering_units', ''),
            'source_scaling': {field: values[field] for field in ('scaling', 'raw_low', 'raw_high',
                'scaled_low', 'scaled_high', 'scaled_data_type', 'clamp_low', 'clamp_high', 'negate_value') if field in values},
            'read_only': True, 'binding_evidence': values.get('binding_evidence', ''),
            'screen': values.get('screen', ''), 'connection': connection}
        point_name = _display_name(native, point_id)
        if not kepware and raw_type in WINCC_TYPES:
            point_mapping['type_conversion'] = normalize_wincc_type(raw_type)
        records[point_id] = {'external_id': point_id, 'kind': 'point', 'name': point_name,
            'address': address, 'protocol': 'opc_logical_configuration', 'identification_status': 'identified',
            'evidence': [proof], 'metadata': {'offline': True, 'adapter_id': adapter_id,
                'native_tag': native, 'native_address': address, 'full_item_id': full_item,
                'raw_type': raw_type, 'data_origin': origin, 'semantic_status': 'UNVERIFIED',
                'verification_status': 'UNVERIFIED', 'physical_identity_verified': False}}
        point = {'external_id': point_id, 'equipment_external_id': equipment_id,
            'name': point_name, 'user_address': address, 'object_type': object_type,
            'quantity': 'unknown', 'unit': '', 'mapping': point_mapping}
        if controller_id:
            point['controller_external_id'] = controller_id
            relation(controller_id, point_id, 'has_point', proof, 'opc_group')
        points[point_id] = point
        relation(equipment_id, point_id, 'has_point', proof, group_kind)
    if errors:
        raise ImportValidationError(errors)
    if missing_context:
        warnings.append(_error('CONTEXT_MISSING', '缺失上下文仅保留逻辑候选，不推测物理拓扑',
                               fields=sorted(missing_context)))
    warnings.append(_error('SEMANTICS_UNVERIFIED', '工程单位及缩放保留为证据，所有测点物理语义与单位待人工绑定'))
    return {'source_key': source_key, 'provider_id': 'offline_import', 'mode': 'offline',
        'discovered_at': utc_now(), 'records': list(records.values()),
        'relationships': list(relationships.values()), 'points': list(points.values()), 'samples': [],
        'raw_evidence': {'adapter_id': adapter_id, 'source_system': config.get('source_system',
            'Kepware documented Tag CSV' if kepware else 'ECM WinCC intermediate CSV v1'),
            'content_sha256': content_hash, 'encoding': encoding, 'delimiter': delimiter,
            'filename': config.get('filename', config.get('file_name', '')), 'columns': columns,
            'column_mapping': mapping, 'provided_context': context, 'original_rows': rows,
            'warnings': warnings, 'errors': [], 'duplicate_rows_skipped': duplicate_rows,
            'context_missing': sorted(missing_context), 'rows_count': len(rows),
            'points_count': len(points), 'simulated': simulated, 'data_origin': origin,
            'documentation_url': PTC_CSV_DOCUMENTATION if kepware else None,
            'proprietary_decoding': False, 'network_scanned': False, 'live_sampling': False,
            'physical_topology_verified': False, 'real_export_compatibility': 'BLOCKED'}}


def parse_kepware(config):
    """Import manufacturer-documented Tag CSV with explicitly supplied context."""
    return _parse(config, 'kepware_csv')


def parse_wincc(config):
    """Import ECM's WinCC variable-map intermediate CSV, never an .mcp file."""
    return _parse(config, 'wincc_csv')


def importer_registry():
    return {'kepware_csv': parse_kepware, 'wincc_csv': parse_wincc}


def parse(adapter_id, config):
    try:
        importer = importer_registry()[adapter_id]
    except (KeyError, TypeError):
        raise ValueError(f'未知离线导入适配器：{adapter_id}') from None
    return importer(config)


def capabilities():
    return [{'adapter_id': identifier, 'available': True, 'supports_import': True,
             'supports_discovery': False, 'supports_read': False, 'supports_subscribe': False,
             'network_access': False, 'real_export_compatibility': 'BLOCKED'}
            for identifier in importer_registry()]
