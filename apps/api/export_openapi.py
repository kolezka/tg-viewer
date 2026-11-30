"""Export the API contract without starting a server or loading user data."""
import argparse
import json
from pathlib import Path

from api.app import create_app


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='Fail if the committed contract differs')
    parser.add_argument('--output', type=Path, default=Path('openapi.json'))
    args = parser.parse_args()
    contract = json.dumps(create_app().openapi(), indent=2, sort_keys=True, ensure_ascii=False) + '\n'
    if args.check:
        if not args.output.exists() or args.output.read_bytes() != contract.encode('utf-8'):
            parser.exit(1, f'Stale or missing contract: {args.output}\n')
    else:
        args.output.write_text(contract, encoding='utf-8')


if __name__ == '__main__':
    main()
