"""Index one explicitly selected authorized, sanitized local business-file copy."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
if (ROOT/'.deps').exists():
    sys.path.insert(0, str(ROOT/'.deps'))
from ecm.honeywell.evidence import inventory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--authorized-copy', action='store_true')
    parser.add_argument('--sanitized-file', action='append', default=[], help='Exact relative file reviewed as containing no secrets or personal data')
    args = parser.parse_args()
    output, root = Path(args.output).resolve(), Path(args.root).resolve()
    if output.is_relative_to(root) or output.exists():
        parser.error('Write a new inventory outside the original copy; never overwrite evidence')
    result = inventory(args.root, authorized_copy=args.authorized_copy, sanitized_files=args.sanitized_file)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open('x', encoding='utf-8') as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
    print(json.dumps({'output': str(output), 'files': len(result['files']), 'content_bytes': result['hashed_bytes']}))


if __name__ == '__main__':
    main()
