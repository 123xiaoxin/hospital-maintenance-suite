"""CSV/JSON normalization of authorized exports, never proprietary decoding."""
import csv
from datetime import datetime, timezone
import hashlib
import io
import json
import math
from pathlib import Path

from ..drivers.base import utc_now

SCHEMA_PATH = Path(__file__).resolve().parents[2] / 'schemas' / 'engineering-import.schema.json'
MAX_BYTES = 3_000_000


def _zoned_time(value):
    if not isinstance(value, str) or 'T' not in value:
        raise ValueError('采样时间必须为带时区的 ISO 8601 时间')
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError()
        return parsed.astimezone(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
    except (ValueError, OverflowError):
        raise ValueError('采样时间必须为带时区的 ISO 8601 时间') from None


def _finite_json(value, depth=0):
    if depth > 100:
        raise ValueError('工程内容嵌套层级超过 100')
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError('导入内容不能含 NaN 或 Infinity')
    if isinstance(value, dict):
        for key, item in value.items():
            if key.lower() in ('password', 'secret', 'token', 'credentials', 'api_key') and item:
                raise ValueError('工程导入不接受明文凭据')
            _finite_json(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _finite_json(item, depth + 1)


def _json_object(value, field, default):
    if not value:
        return default
    try:
        result = json.loads(value)
    except (json.JSONDecodeError, RecursionError):
        raise ValueError(f'{field} 必须是 JSON') from None
    if not isinstance(result, type(default)):
        raise ValueError(f'{field} 类型错误')
    return result


class SymmetrEImportAdapter:
    """The supported formats are our documented intermediate CSV/JSON only."""
    adapter_id = 'symmetre_intermediate'

    def capabilities(self):
        return [
            {'format': 'json', 'available': True, 'description': 'ECM 中间工程 JSON v1（需先从合法导出转换）'},
            {'format': 'csv', 'available': True, 'description': 'ECM 中间工程长表 CSV v1'},
            {'format': 'quick_builder', 'available': False, 'reason': '未取得真实 Quick Builder 样本及官方格式说明'},
            {'format': 'hardware_definition', 'available': False, 'reason': '未取得真实硬件定义样本及官方格式说明'},
            {'format': 'odbc', 'available': False, 'reason': '未取得授权数据库副本、架构和已验证只读接口'},
            {'format': 'opc', 'available': False, 'reason': '未取得授权 OPC 服务和经过验证的只读接口'},
        ]

    def parse(self, config):
        if not isinstance(config, dict):
            raise ValueError('工程导入配置必须是对象')
        format_id = config.get('format', 'json')
        if format_id not in ('json', 'csv'):
            raise ValueError(f'{format_id} 尚不可用：本版只解析已确认的 ECM 中间 CSV / JSON，不解码 SymmetrE 专有工程')
        content = config.get('content')
        if not isinstance(content, str) or not content.strip() or len(content.encode('utf-8')) > MAX_BYTES:
            raise ValueError('上传正文为空或超过 3 MB；导入只接受正文，不读取任意文件路径或网址')
        if format_id == 'json':
            try:
                document = json.loads(content.lstrip('\ufeff'))
            except (json.JSONDecodeError, RecursionError):
                raise ValueError('工程 JSON 格式无效') from None
            if not isinstance(document, dict):
                raise ValueError('工程 JSON 顶层必须为对象')
        else:
            document = self._csv(content, config)
        source_key = config.get('source_key')
        if source_key:
            if document.get('source_key') and document['source_key'] != source_key:
                raise ValueError('请求和工程正文的 source_key 不一致')
            document['source_key'] = source_key
        _finite_json(document)
        self._validate(document)
        normalized = json.loads(json.dumps(document, ensure_ascii=False, allow_nan=False))
        proof = {'kind': 'offline_engineering_import',
                 'reference': document['source_key'], 'format': format_id}
        for node in normalized['records']:
            node.setdefault('identification_status', 'unknown')
            node.setdefault('protocol', 'unknown')
            node.setdefault('evidence', [proof])
            node.setdefault('metadata', {})
            node['metadata'].update(source_system=document.get('source_system', 'authorized_export'), offline=True)
        for relationship in normalized.get('relationships', []):
            relationship.setdefault('confirmation_status', 'unconfirmed')
            relationship.setdefault('evidence', [proof])
        for point in normalized.get('points', []):
            point.setdefault('object_type', 'unknown')
            point.setdefault('quantity', 'unknown')
            point.setdefault('mapping', {})
            point['mapping'].update(user_address=point['user_address'], point_key=point['external_id'])
        for sample in normalized.get('samples', []):
            sample['timestamp'] = _zoned_time(sample['timestamp'])
            sample.setdefault('quality', 'uncertain')
            sample.setdefault('raw_value', sample['value'])
        return {'source_key': normalized['source_key'], 'provider_id': 'offline_import', 'mode': 'offline',
                'discovered_at': utc_now(), 'records': normalized['records'],
                'relationships': normalized.get('relationships', []), 'points': normalized.get('points', []),
                'samples': normalized.get('samples', []),
                'raw_evidence': {'format': format_id, 'adapter_id': self.adapter_id,
                                 'source_system': document.get('source_system', 'authorized_export'),
                                 'content_sha256': hashlib.sha256(content.encode('utf-8')).hexdigest(),
                                 'original': document, 'proprietary_decoding': False,
                                 'network_scanned': False, 'live_sampling': False}}

    @staticmethod
    def _validate(document):
        try:
            from jsonschema import Draft202012Validator, FormatChecker
        except ImportError as exc:
            raise ValueError('工程导入 Schema 校验需要 jsonschema==4.26.0') from exc
        checker = FormatChecker()
        @checker.checks('date-time', raises=(ValueError, TypeError))
        def zoned_datetime(value):
            if not isinstance(value, str):
                return True
            _zoned_time(value)
            return True
        errors = sorted(Draft202012Validator(json.loads(SCHEMA_PATH.read_text(encoding='utf-8')),
                        format_checker=checker).iter_errors(document), key=lambda error: str(list(error.path)))
        if errors:
            error = errors[0]
            raise ValueError(f'工程导入 {".".join(map(str, error.path)) or "document"}: {error.message}')
        nodes = {}
        for record in document['records']:
            identifier = record['external_id']
            if not identifier.strip():
                raise ValueError('external_id 不能只含空白')
            if identifier in nodes:
                raise ValueError(f'重复外部身份：{identifier}')
            nodes[identifier] = record
        seen_relationships = set()
        for relationship in document.get('relationships', []):
            source, target = relationship['source_external_id'], relationship['target_external_id']
            if source not in nodes or target not in nodes or source == target:
                raise ValueError('关系必须引用不同且存在的 external_id；缺失归属请不声明关系')
            identity = (source, target, relationship['relation_type'])
            if identity in seen_relationships:
                raise ValueError('工程文件包含重复关系')
            seen_relationships.add(identity)
            if relationship.get('confirmation_status') == 'confirmed' and not relationship.get('evidence'):
                raise ValueError('已确认的导入关系必须提供证据')
        points = {}
        for point in document.get('points', []):
            identifier = point['external_id']
            if identifier in points:
                raise ValueError(f'重复测点身份：{identifier}')
            if nodes.get(identifier, {}).get('kind') != 'point':
                raise ValueError(f'测点 {identifier} 缺少对应 point 身份记录')
            equipment = point['equipment_external_id']
            if nodes.get(equipment, {}).get('kind') != 'equipment':
                raise ValueError(f'测点 {identifier} 必须明确引用存在的 equipment_external_id')
            controller = point.get('controller_external_id')
            if controller and nodes.get(controller, {}).get('kind') != 'controller':
                raise ValueError(f'测点 {identifier} 的控制器关联不存在或类型错误')
            if not point['unit'].strip():
                raise ValueError('单位不可空白；未知单位请明确填 unknown')
            points[identifier] = point
        samples = {}
        for sample in document.get('samples', []):
            identifier = sample['point_external_id']
            if identifier not in points or sample['unit'] != points[identifier]['unit']:
                raise ValueError('采样必须引用本批测点且单位一致')
            if sample['value'] is None and sample.get('quality', 'uncertain') != 'bad':
                raise ValueError('无数值采样必须明确标为 bad')
            if isinstance(sample['value'], bool):
                raise ValueError('采样值必须为数值；状态请明确使用 0 或 1')
            key = (identifier, sample['record_id'])
            if key in samples:
                raise ValueError('同一测点的 record_id 重复')
            samples[key] = sample

    @staticmethod
    def _csv(content, config):
        try:
            reader = csv.DictReader(io.StringIO(content.lstrip('\ufeff'), newline=''), strict=True)
            columns, rows = reader.fieldnames or [], list(reader)
        except csv.Error:
            raise ValueError('工程 CSV 格式无效') from None
        if not columns or len(columns) != len(set(columns)) or 'record_type' not in columns:
            raise ValueError('工程 CSV 需唯一表头且包含 record_type')
        if not 1 <= len(rows) <= 10000:
            raise ValueError('工程 CSV 每批需要 1–10000 行')
        document = {'schema_version': 1, 'source_key': config.get('source_key', ''),
                    'source_system': config.get('source_system', 'SymmetrE intermediate export'),
                    'records': [], 'relationships': [], 'points': [], 'samples': []}
        for index, raw in enumerate(rows, 2):
            if None in raw or any(value is None for value in raw.values()):
                raise ValueError(f'CSV 第 {index} 行列数与表头不符')
            row = {key: value.strip() for key, value in raw.items()}
            record_type = row.get('record_type')
            proof = [{'kind': 'offline_engineering_import', 'reference': f'CSV row {index}'}]
            if record_type == 'node':
                record = {key: row.get(key, '') for key in ('external_id', 'kind', 'name')}
                for key in ('manufacturer', 'model', 'address', 'interface_id', 'protocol', 'identification_status'):
                    if row.get(key):
                        record[key] = row[key]
                record['metadata'] = _json_object(row.get('metadata_json'), 'metadata_json', {})
                record['evidence'] = _json_object(row.get('evidence_json'), 'evidence_json', proof)
                document['records'].append(record)
                if row.get('parent_id'):
                    if not row.get('relation_type'):
                        raise ValueError(f'CSV 第 {index} 行 parent_id 必须同时声明 relation_type')
                    document['relationships'].append({'source_external_id': row['parent_id'],
                        'target_external_id': row['external_id'], 'relation_type': row['relation_type'],
                        'confirmation_status': row.get('confirmation_status') or 'unconfirmed', 'evidence': proof})
            elif record_type == 'relationship':
                document['relationships'].append({'source_external_id': row.get('source_external_id', ''),
                    'target_external_id': row.get('target_external_id', ''), 'relation_type': row.get('relation_type', ''),
                    'confirmation_status': row.get('confirmation_status') or 'unconfirmed',
                    'evidence': _json_object(row.get('evidence_json'), 'evidence_json', proof)})
            elif record_type == 'point':
                point = {'external_id': row.get('external_id', ''),
                    'equipment_external_id': row.get('equipment_id', ''), 'name': row.get('name', ''),
                    'user_address': row.get('user_address', ''), 'unit': row.get('unit', ''),
                    'object_type': row.get('object_type') or 'unknown', 'quantity': row.get('quantity') or 'unknown',
                    'mapping': _json_object(row.get('mapping_json'), 'mapping_json', {})}
                if row.get('controller_id'):
                    point['controller_external_id'] = row['controller_id']
                document['points'].append(point)
                document['records'].append({'external_id': point['external_id'], 'kind': 'point',
                    'name': point['name'], 'address': point['user_address'], 'evidence': proof,
                    'identification_status': row.get('identification_status') or 'unknown'})
            elif record_type == 'sample':
                try:
                    value = float(row.get('value', '')) if row.get('value') else None
                except ValueError:
                    raise ValueError(f'CSV 第 {index} 行采样数值无效') from None
                document['samples'].append({'point_external_id': row.get('point_key', ''),
                    'timestamp': row.get('timestamp', ''), 'value': value, 'unit': row.get('unit', ''),
                    'quality': row.get('quality') or 'uncertain', 'record_id': row.get('record_id', ''),
                    'raw_value': row.get('raw_value') or value})
            else:
                raise ValueError(f'CSV 第 {index} 行 record_type 需为 node/relationship/point/sample')
        return document
