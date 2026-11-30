"""End-to-end tests using generated, synthetic messages only."""

import csv
import io
import json
import subprocess
import sys
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path


class Document(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []
        self.text = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def handle_data(self, data):
        self.text.append(data)


class OfflineExportTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.source = self.folder / 'messages.json'

    def run_export(self, records, fmt):
        self.source.write_text(json.dumps(records), encoding='utf-8')
        output = self.folder / ('report.' + fmt)
        proc = subprocess.run(
            [sys.executable, '-m', 'tg_core.offline_export', str(self.source),
             '--format', fmt, '--output', str(output)],
            cwd=Path(__file__).resolve().parents[2], capture_output=True, text=True,
        )
        return proc, output

    def test_html_preserves_hostile_text_without_active_markup(self):
        payload = '<img src="https://example.invalid/x"> & </style><script>1</script>'
        proc, output = self.run_export([{'text': payload, 'peer_name': '<svg>',
                                         'media': [{'filename': 'not-exported'}]}], 'html')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = Document()
        doc.feed(output.read_text(encoding='utf-8'))
        self.assertIn(payload, doc.text)
        self.assertIn('<svg>', doc.text)
        self.assertNotIn('not-exported', ''.join(doc.text))
        tags = {t for t, _ in doc.tags}
        self.assertIn('style', tags)
        self.assertTrue(tags.isdisjoint({'img', 'svg', 'script', 'link', 'iframe', 'a'}))
        self.assertFalse(any({'src', 'href'} & attrs.keys() for _, attrs in doc.tags))

    def test_markdown_keeps_every_user_line_in_literal_block(self):
        payload = '```\r\n\r![image](https://example.invalid/x)\n</pre>'
        proc, output = self.run_export([{'text': payload}], 'md')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = output.read_text(encoding='utf-8').splitlines()
        for line in payload.splitlines():
            if line:
                self.assertIn('    ' + line, lines)

    def test_csv_keeps_cell_boundaries_and_neutralizes_formulas_in_all_fields(self):
        values = ['=1', '+2', '-3', '@x', ' \t=4', '\r=5', '\ufeff=6', '＝7']
        literal = 'two, "parts"\nnext ✓'
        proc, output = self.run_export([{'peer_name': v, 'text': v} for v in values]
                                       + [{'text': literal}], 'csv')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rows = list(csv.DictReader(io.StringIO(output.read_bytes().decode(), newline='')))
        for field in ('peer_name', 'text'):
            self.assertEqual([r[field] for r in rows[:-1]], ["'" + v for v in values])
        self.assertEqual(rows[-1]['text'], literal)
        self.assertTrue(all(None not in r for r in rows))

    def test_rejects_invalid_shape_without_creating_export(self):
        proc, output = self.run_export([{'text': 'first'}, 2], 'csv')
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('message 2', proc.stderr)
        self.assertFalse(output.exists())

    def test_empty_export_does_not_overwrite_existing_file_on_retry(self):
        proc, output = self.run_export([], 'csv')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        original = output.read_bytes()
        self.assertIn(b'text', original)
        proc, _ = self.run_export([{'text': 'later'}], 'csv')
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(output.read_bytes(), original)
