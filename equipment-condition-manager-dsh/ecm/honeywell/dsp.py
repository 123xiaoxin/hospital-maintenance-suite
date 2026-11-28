"""Conservative observations of a DSP binary family, not a full format decoder.

Only bounded LE32-length/NUL-terminated strings and contiguous triples are
recognized. Unknown byte fields are never assigned meaning. Nothing executes.
"""
import hashlib
import re
import struct

HEADERS = {bytes.fromhex('db'+v+'000000009311') for v in ('34', '2b', '33', '32', '2f')}
PROPERTIES = {'PV', 'PointValue', 'PointState'}
NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_.:-]{0,199}\Z')
METHOD = 'OBSERVED_LE32_LENGTH_INCLUDING_NUL_CP936_V1'


def frame(data, offset):
    if offset < 0 or offset+4 > len(data):
        return None
    size = struct.unpack_from('<I', data, offset)[0]
    end = offset+4+size
    if not 1 <= size <= 8192 or end > len(data) or data[end-1] != 0:
        return None
    raw = data[offset+4:end-1]
    if b'\0' in raw:
        return None
    try:
        text = raw.decode('gbk')
    except UnicodeError:
        return None
    if any(not c.isprintable() and c not in '\r\n\t' for c in text):
        return None
    return {'text': text, 'byte_offset': offset+4, 'length_offset': offset,
            'byte_length': len(raw), 'end_offset': end, 'raw_hex': raw.hex(),
            'encoding': 'cp936', 'method': METHOD}


def parse_dsp(data, relative_path):
    if not isinstance(data, bytes) or len(data) > 8*1024*1024:
        raise ValueError('DSP must be bounded bytes (8 MiB maximum)')
    result = {'file': relative_path, 'sha256': hashlib.sha256(data).hexdigest(),
              'size': len(data), 'header_hex': data[:8].hex(), 'parser_version': 1,
              'format': 'UNVERIFIED', 'bindings': [], 'labels': [], 'references': [],
              'scripts': [], 'unbound_properties': [], 'execution': False,
              'unknowns': ['Full binary schema and activation conditions UNVERIFIED',
                           'Labels do not prove units, role, identity or communication address']}
    if data[:8] not in HEADERS:
        return result
    result['format'] = 'OBSERVED_DSP_BINARY_FAMILY_PARTIAL'
    frames = {}
    for offset in range(max(0, len(data)-4)):
        value = frame(data, offset)
        if value is not None:
            frames[offset] = value
    by_end = {v['end_offset']: v for v in frames.values()}
    for offset, value in frames.items():
        text = value['text']
        proof = dict(value, file=relative_path, sha256=result['sha256'])
        if text in PROPERTIES:
            before = by_end.get(offset)
            after = frames.get(value['end_offset'])
            if not before or not NAME.fullmatch(before['text']):
                result['unbound_properties'].append({'property': text, 'evidence': proof,
                                                     'status': 'UNVERIFIED'})
                continue
            object_frame = after
            if after and after['text'] == 'Combobox':
                object_frame = frames.get(after['end_offset'], after)
            result['bindings'].append({'logical_name': before['text'], 'property': text,
                'object_hint': object_frame['text'] if object_frame else None,
                'object_status': 'STATIC_ADJACENCY_ONLY', 'activation_status': 'UNVERIFIED',
                'evidence_level': 'POINT_REFERENCE_FOUND',
                'evidence': [dict(before, file=relative_path, sha256=result['sha256']), proof]
                            + ([dict(object_frame, file=relative_path, sha256=result['sha256'])] if object_frame else [])})
        elif re.fullmatch(r'[^\r\n]{1,240}\.dsp', text, re.I):
            result['references'].append({'reference': text, 'evidence': proof,
                                         'status': 'DISPLAY_ONLY'})
        elif ('\n' in text or '\r' in text) and re.search(r'\b(?:Sub|Then|End If|Function)\b', text, re.I):
            # Static source is preserved only locally; never interpreted as ECM commands.
            if not re.search(r'password|credential|license|secret|token', text, re.I):
                result['scripts'].append({'evidence': proof, 'status': 'STATIC_SCRIPT_NOT_EXECUTED',
                                          'trigger': 'UNVERIFIED'})
        elif text and len(text) <= 200 and (any('\u4e00' <= c <= '\u9fff' for c in text)
                                              or re.fullmatch(r'(?:AHU|PAU)\d+', text, re.I)):
            result['labels'].append({'text': text, 'evidence': proof, 'status': 'DISPLAY_ONLY',
                                     'point_semantics': 'UNVERIFIED'})
    return result
