"""Offline, bounded file inventory. Content access requires an explicit sanitized-file list.

No network, recursive archive expansion, executable loading or proprietary decoding.
License/config/database clues are metadata only unless a non-secret file is reviewed.
"""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import stat

from ..storage import canonical_path

PRIVATE_DIRS = {'users', 'documents and settings', 'appdata', 'windows', '$recycle.bin',
                'system volume information', 'credentials', 'vault', 'protect', '.ssh',
                'browser', 'chrome', 'edge', 'firefox', 'outlook', 'personal', '个人资料'}
SECRET_WORDS = ('password', 'credential', 'secret', 'token', 'privatekey', 'private_key',
                'license', 'licence', 'licensing', 'activation', 'serialkey',
                'registrationcode', 'registrationrequest', '密码', '密钥', '许可证')
SECRET_SUFFIXES = {'.lic', '.key', '.pem', '.pfx', '.p12', '.kdbx', '.pst', '.ost', '.env',
                   '.hrc', '.hrf', '.snk'}


def _reparse(path):
    info = path.lstat()
    return path.is_symlink() or bool(getattr(info, 'st_file_attributes', 0) & 0x400)


def authorized_root(value, authorized_copy):
    if authorized_copy is not True:
        raise ValueError('Explicit authorization of this local business-file copy is required')
    raw = Path(value).absolute()
    if str(raw).startswith(('\\\\', '//')) or '..' in raw.parts:
        raise ValueError('Network and parent-traversing paths are forbidden')
    if os.name == 'nt':
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(str(raw.anchor)) != 3:
            raise ValueError('Use a copy on a local fixed disk; remote/removable drives are not read')
    forbidden_ancestors = PRIVATE_DIRS-{'users'}
    parts = [part.casefold() for part in raw.parts]
    profile_root = any(part == 'users' and index+2 == len(parts) for index, part in enumerate(parts))
    if (not raw.is_dir() or len(raw.parts) < 3 or
            any(part.casefold() in forbidden_ancestors for part in raw.parts) or
            any(word in part.casefold() for part in raw.parts for word in SECRET_WORDS) or
            raw.name.casefold() in PRIVATE_DIRS or
            profile_root or canonical_path(raw) == Path.home().resolve()):
        raise ValueError('Choose a dedicated business-file copy, not a disk, system or profile root')
    for parent in (raw, *raw.parents):
        if _reparse(parent):
            raise ValueError('Reparse points are not valid evidence roots')
    return canonical_path(raw)


def category(path):
    name = path.name.casefold()
    if path.suffix.lower() in SECRET_SUFFIXES or any(w in name for w in SECRET_WORDS):
        return 'SENSITIVE_CLUE_METADATA_ONLY'
    if any(w in name for w in ('license', 'licence', 'activation', '许可证')) or path.suffix.lower() == '.lic':
        return 'LICENSE_CLUE_METADATA_ONLY'
    if path.suffix.lower() in ('.exe', '.dll', '.msi', '.ocx'):
        return 'PROGRAM'
    if path.suffix.lower() in ('.db', '.sqlite', '.sqlite3', '.mdb', '.mdf', '.ldf', '.bak'):
        return 'DATABASE_CANDIDATE'
    if path.suffix.lower() in ('.ini', '.cfg', '.xml', '.config'):
        return 'CONFIGURATION_CANDIDATE'
    if path.suffix.lower() in ('.log', '.evt', '.evtx'):
        return 'LOG_CANDIDATE'
    if path.suffix.lower() in ('.json', '.csv', '.prj', '.qdb', '.pnt'):
        return 'ENGINEERING_CANDIDATE'
    return 'UNKNOWN'


def inventory(root, *, authorized_copy=False, sanitized_files=(), max_files=10000, max_bytes=64*1024*1024):
    root = authorized_root(root, authorized_copy)
    if type(max_files) is not int or not 1 <= max_files <= 100000:
        raise ValueError('File limit must be 1..100000')
    if type(max_bytes) is not int or not 1 <= max_bytes <= 1024*1024*1024:
        raise ValueError('Hash byte limit must be 1..1 GiB')
    approved = set()
    for name in sanitized_files:
        relative = Path(name)
        if relative.is_absolute() or relative.drive or '..' in relative.parts or ':' in str(relative):
            raise ValueError('Sanitized-file selections must be relative paths without streams')
        approved.add(relative.as_posix().casefold())
    records, exclusions = [], []
    pending = [root]
    consumed = visited = 0
    while pending:
        directory = pending.pop()
        for path in sorted(directory.iterdir()):
            visited += 1
            if visited > max_files:
                raise ValueError('Inventory limit exceeded; choose a smaller authorized subset')
            relative = path.relative_to(root).as_posix()
            if _reparse(path):
                exclusions.append({'reason': 'REPARSE_SKIPPED'})
                continue
            info = path.lstat()
            if path.is_dir():
                if path.name.casefold() in PRIVATE_DIRS or any(w in path.name.casefold() for w in SECRET_WORDS):
                    exclusions.append({'reason': 'PRIVATE_OR_SECRET_DIRECTORY_SKIPPED'})
                else:
                    pending.append(path)
                continue
            if len(records)+len(exclusions) >= max_files:
                raise ValueError('Inventory limit exceeded; choose a smaller authorized subset')
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                exclusions.append({'reason': 'NONREGULAR_OR_HARDLINK_SKIPPED'})
                continue
            sensitive = (path.suffix.lower() in SECRET_SUFFIXES or
                         any(w in path.name.casefold() for w in SECRET_WORDS))
            record = {'relative_path': relative, 'name': path.name, 'size': info.st_size,
                'mtime_utc': datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat(),
                'category': category(path), 'sha256': None, 'format_status': 'UNVERIFIED',
                'content_status': 'SECRET_CONTENT_NOT_READ' if sensitive else 'NOT_APPROVED_FOR_CONTENT_READ'}
            if relative.casefold() in approved and not sensitive:
                if consumed+info.st_size > max_bytes:
                    raise ValueError('Hash byte budget exceeded')
                consumed += info.st_size
                with path.open('rb') as stream:
                    opened = os.fstat(stream.fileno())
                    if (opened.st_ino != info.st_ino or opened.st_nlink != 1 or _reparse(path)):
                        raise ValueError('Evidence file identity changed')
                    record['sha256'] = hashlib.file_digest(stream, 'sha256').hexdigest()
                after = path.stat()
                if (info.st_size, info.st_mtime_ns, info.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
                    raise ValueError('Source changed while hashing; no consistent evidence inventory')
                record['content_status'] = 'HASHED_EXPLICIT_SANITIZED_COPY'
                if path.suffix.lower() == '.json' and info.st_size <= 3_000_000:
                    # Recognize only the documented ECM intermediate schema. Never
                    # return source text or exception messages containing file values.
                    from .import_adapter import SymmetrEImportAdapter
                    try:
                        content = path.read_bytes()
                        if hashlib.sha256(content).hexdigest() != record['sha256']:
                            raise ValueError('Changed source')
                        parsed = SymmetrEImportAdapter().parse({'format': 'json', 'content': content.decode('utf-8-sig')})
                        record.update(format_status='ECM_INTERMEDIATE_SCHEMA_VALIDATED',
                                      parser='SymmetrEImportAdapter (ECM schema only)',
                                      records=len(parsed['records']), points=len(parsed['points']))
                    except (ValueError, UnicodeError, KeyError):
                        record['format_status'] = 'UNVERIFIED'
            records.append(record)
    missing = approved-{r['relative_path'].casefold() for r in records}
    if missing:
        raise ValueError('Approved file missing or excluded; review selection')
    return {'schema_version': 1, 'source_root': str(root), 'data_origin': 'OFFLINE_EVIDENCE',
            'created_at': datetime.now(timezone.utc).isoformat(), 'files': records,
            'excluded': exclusions, 'hashed_bytes': consumed,
            'proprietary_decoding': False, 'network_access': False, 'database_modified': False,
            'privacy_policy': 'Metadata only by default; content only from explicitly reviewed sanitized files; secrets never read.'}
