"""Versioned WinCC type vocabulary. Configuration normalization is not decoding."""
VOCABULARY_VERSION = 'wincc-zh-export-v1'
# These exact TYPE labels are present in the independently exported DmTag rows.
# Keep VARENUM request codes separate from the WinCC internal representation.
WINCC_TYPES = {
    '二进制变量': ('boolean', 'bool', 1),
    '有符号的 16 位值': ('integer', 'int16', 16),
    '32-位浮点数 IEEE 754': ('float', 'float32', 32),
}
OPC_TYPES = {2: 'VT_I2', 4: 'VT_R4', 11: 'VT_BOOL'}


def normalize_wincc_type(raw, requested_opc_type=None, format_adjustment='', scaling=None):
    entry = WINCC_TYPES.get(raw)
    return {
        'vocabulary_version': VOCABULARY_VERSION,
        'original_wincc_type': raw,
        'requested_opc_type_code_raw': requested_opc_type,
        'requested_opc_type_name': OPC_TYPES.get(requested_opc_type, 'UNVERIFIED'),
        'ecm_type': entry[0] if entry else 'unknown',
        'ecm_representation': entry[1] if entry else 'unknown',
        'bit_width': entry[2] if entry else None,
        'normalization_status': 'EXACT_EXPORTED_TYPE_LABEL' if entry else 'UNVERIFIED',
        'basis': 'WinCC DmTag TYPE literal; IEEE754/16-bit/Boolean representation; OPC VARENUM is separate',
        'documentation': 'https://learn.microsoft.com/en-us/windows/win32/api/wtypes/ne-wtypes-varenum',
        'format_adjustment_raw': format_adjustment,
        'linear_scaling': scaling,
        'scaling_policy': {
            'execution': 'NOT_ENABLED',
            'value_domain': 'UNVERIFIED',
            'wincc_internal_value': 'Do not reapply WinCC format adjustment or linear scaling',
            'raw_opc_value': 'Requires separately reviewed domain and decoder; apply at most once',
            'double_scaling_prohibited': True,
        },
        'live_decoding_status': 'UNVERIFIED',
    }
