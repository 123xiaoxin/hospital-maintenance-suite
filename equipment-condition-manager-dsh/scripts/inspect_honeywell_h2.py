"""Index an authorized business backup and parse selected DSP copies, never Runtime.

All source content remains local. Installation media and sensitive clues are
metadata-only. No archive expansion, executable loading or database attachment.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ecm.honeywell.evidence import inventory, authorized_root, _reparse


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)


def inspect(root, output, selected, authorized=False):
    root = authorized_root(root, authorized)
    output = Path(output).resolve()
    if output.exists() or output.is_relative_to(root):
        raise ValueError('Use a new local output directory outside the backup')
    # Restrict writes as well as imports to ignored laboratory artifacts.
    if not output.is_relative_to(ROOT/'artifacts/honeywell-h2'):
        raise ValueError('Output must be under artifacts/honeywell-h2')
    directories = []
    for value in selected:
        p = Path(value)
        if p.is_absolute() or p.drive or '..' in p.parts or ':' in str(p):
            raise ValueError('Selected directories must be relative')
        target = authorized_root(root/p, True)
        if not target.is_relative_to(root):
            raise ValueError('Selection escaped authorized root')
        directories.append(p.as_posix().rstrip('/')+'/')
    metadata = inventory(root, authorized_copy=True, max_files=100000)
    selected_files = [r['relative_path'] for r in metadata['files']
                      if any(r['relative_path'].startswith(d) for d in directories)
                      and Path(r['name']).suffix.lower() in ('.dsp', '.qdb')]
    if not selected_files:
        raise ValueError('No selected engineering files')
    result = inventory(root, authorized_copy=True, sanitized_files=selected_files,
                       max_files=100000, max_bytes=256*1024*1024)
    for row in result['files']:
        row['extension'] = Path(row['name']).suffix.lower()
        row['sensitivity'] = 'EXCLUDED_CONTENT' if row['content_status'] == 'SECRET_CONTENT_NOT_READ' else 'BUSINESS_COPY_LOCAL_ONLY'
        row['relevance'] = ('SELECTED_ENGINEERING' if row['sha256'] else
                            'INSTALLATION_MEDIA_OR_UNREVIEWED_METADATA')
    write(output/'inventory.json', result)
    from ecm.honeywell.dsp import parse_dsp
    parsed, rechecks, formats = [], [], []
    for row in result['files']:
        if not row['sha256']:
            continue
        original = root/row['relative_path']
        if any(_reparse(p) for p in (original, *original.parents)) or original.stat().st_nlink != 1:
            raise ValueError('Source link or identity changed')
        data = original.read_bytes()
        if hashlib.sha256(data).hexdigest() != row['sha256']:
            raise ValueError('Source changed after inventory')
        copy = output/'copies'/row['relative_path']
        copy.parent.mkdir(parents=True, exist_ok=True)
        with copy.open('xb') as stream:
            stream.write(data)
        copied = copy.read_bytes()
        assert hashlib.sha256(copied).hexdigest() == row['sha256']
        if copy.suffix.lower() == '.dsp':
            parsed.append(parse_dsp(copied, row['relative_path']))
        else:
            # Header only: no row contents or credentials exported from QDB.
            formats.append({'file': row['relative_path'], 'sha256': row['sha256'],
                            'format': 'JET_DATABASE' if copied[4:19] == b'Standard Jet DB' else 'UNVERIFIED',
                            'header_offset': 4, 'point_table_status': 'UNVERIFIED'})
        with original.open('rb') as stream:
            after = hashlib.file_digest(stream, 'sha256').hexdigest()
        rechecks.append({'file': row['relative_path'], 'before': row['sha256'], 'after': after,
                         'unchanged': after == row['sha256']})
    write(output/'dsp-analysis.json', parsed)
    write(output/'database-formats.json', formats)
    write(output/'source-integrity.json', rechecks)
    if not all(r['unchanged'] for r in rechecks):
        raise ValueError('Original evidence changed during analysis')
    return {'inventory_files': len(result['files']), 'copied_files': len(rechecks),
            'dsp_files': len(parsed), 'output': str(output), 'network_access': False}


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root', required=True)
    p.add_argument('--output', required=True)
    p.add_argument('--display-directory', action='append', required=True)
    p.add_argument('--authorized-copy', action='store_true')
    a = p.parse_args()
    print(json.dumps(inspect(a.root, a.output, a.display_directory, a.authorized_copy), ensure_ascii=False))
