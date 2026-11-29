"""Render one already parsed local JSON message array, without loading media."""

import argparse
import csv
import html
import json
import unicodedata
from pathlib import Path


FIELDS = ('peer_id', 'peer_name', 'timestamp', 'date', 'outgoing', 'text')


def load_rows(source):
    with source.open(encoding='utf-8') as stream:
        records = json.load(stream)
    if not isinstance(records, list):
        raise ValueError('expected a JSON array of messages')
    rows = []
    for index, record in enumerate(records, 1):
        if not isinstance(record, dict):
            raise ValueError(f'message {index}: expected an object')
        row = []
        for key in FIELDS:
            value = record.get(key)
            if isinstance(value, (dict, list)):
                raise ValueError(f'message {index}: expected scalar {key}')
            text = '' if value is None else str(value)
            # Escaped unpaired surrogates are accepted by Python's JSON decoder.
            row.append(text.encode('utf-8', errors='backslashreplace').decode('utf-8'))
        rows.append(row)
    return rows


def html_report(rows, out):
    out.write('''<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Message export</title><style>
body{font:1rem/1.5 system-ui,sans-serif;max-width:64rem;margin:2rem auto;padding:0 1rem}
article{border-top:1px solid;padding-block:1rem}dt{font-weight:bold}dd{margin:0 0 .5rem;white-space:pre-wrap;overflow-wrap:anywhere}
</style></head><body><main><h1>Message export</h1>
''')
    for index, row in enumerate(rows, 1):
        out.write(f'<article><h2>Message {index}</h2><dl>')
        for key, value in zip(FIELDS, row):
            out.write(f'<dt>{key}</dt><dd dir="auto">{html.escape(value)}</dd>')
        out.write('</dl></article>\n')
    out.write('</main></body></html>\n')


def markdown_report(rows, out):
    out.write('# Message export\n')
    for index, row in enumerate(rows, 1):
        out.write(f'\n## Message {index}\n')
        for key, value in zip(FIELDS, row):
            out.write(f'\n{key}:\n\n')
            for line in value.replace('\r\n', '\n').replace('\r', '\n').split('\n'):
                out.write('    ' + line + '\n')


def spreadsheet_text(value):
    # Inspect the normalized prefix, but never normalize the exported content.
    for ch in unicodedata.normalize('NFKC', value):
        if ch in '\r\n\t=+-@':
            return "'" + value
        if not ch.isspace() and unicodedata.category(ch) not in ('Cf', 'Cc'):
            break
    return value


def csv_report(rows, out):
    writer = csv.writer(out, quoting=csv.QUOTE_ALL)
    writer.writerow(FIELDS)
    for row in rows:
        writer.writerow(map(spreadsheet_text, row))


def main():
    writers = {'html': html_report, 'md': markdown_report, 'csv': csv_report}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path, help='local JSON array, e.g. messages.json')
    parser.add_argument('--format', required=True, choices=writers)
    parser.add_argument('--output', required=True, type=Path, help='new output file')
    args = parser.parse_args()
    try:
        rows = load_rows(args.source)
        with args.output.open('x', encoding='utf-8', newline='') as stream:
            writers[args.format](rows, stream)
    except (ValueError, OSError, RecursionError) as error:
        parser.exit(1, f'Export failed: {error}\n')


if __name__ == '__main__':
    main()
