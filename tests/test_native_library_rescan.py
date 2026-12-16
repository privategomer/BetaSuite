"""Exercise the native Library rescan against synthetic transcripts."""

import importlib.util
from itertools import permutations
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


def probe_once(app, description, probe):
    result = probe()
    if not result:
        raise RuntimeError(f'waiting for {description} failed')
    return result


def load_library():
    # Load the native test on hosts without AT-SPI or a running desktop.
    atspi = SimpleNamespace(Role=SimpleNamespace(PUSH_BUTTON=1, STATUS_BAR=2),
                            Text=SimpleNamespace(get_text=lambda node, start, end: node.text))
    driver = SimpleNamespace(CATALOG={'library.rescan': 'Rescan',
                                      'library.rescan.complete': 'Scan complete'},
                             Child=None, LOG=None, second_instance=None, wait=probe_once)
    path = Path(__file__).resolve().parents[1] / 'ui/tests/native/library.py'
    spec = importlib.util.spec_from_file_location('native_library', path)
    library = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {'gi': SimpleNamespace(require_version=Mock()),
                                  'gi.repository': SimpleNamespace(Atspi=atspi, GLib=None),
                                  'driver': driver}):
        spec.loader.exec_module(library)
    return library


class NativeLibraryRescanTests(unittest.TestCase):
    def setUp(self):
        self.library = load_library()
        scratch = self.enterContext(TemporaryDirectory())
        self.transcript = Path(scratch) / 'engine-transcript.jsonl'
        self.enterContext(patch.object(self.library, 'TRANSCRIPT', self.transcript))
        self.scan_id = 'a' * 32
        self.command = dict(kind='cmd', name='catalog.rescan', id='ui-2', data={'scan_id': self.scan_id})
        self.reply = dict(kind='result', name='catalog.rescan', id='ui-2', ok=True,
                          data={'scan_id': self.scan_id, 'accepted': True})
        self.completion = dict(kind='event', name='catalog.rescan_finished',
                               data={'scan_id': self.scan_id, 'ok': True})

    def write_messages(self, records, mode):
        with self.transcript.open(mode, encoding='utf-8') as stream:
            for message in records:
                stream.write(json.dumps({'message': message}) + '\n')

    def run_rescan(self, after, *, before=(), status=True):
        self.write_messages(before, 'w')
        ui = Mock()
        ui.click.side_effect = lambda name: self.write_messages(after, 'a')
        node = Mock(text='Scan complete')
        node.get_role.return_value = self.library.Atspi.Role.STATUS_BAR
        node.get_name.return_value = ''
        node.get_interfaces.return_value = ['Text']
        node.get_child_count.return_value = 0
        ui.find.side_effect = lambda predicate: node if status and predicate(node) else None
        self.library.rescan(ui)
        ui.click.assert_called_once_with('Rescan')
        ui.find.assert_called_once()

    def test_accepts_every_fresh_transcript_order(self):
        for records in permutations((self.command, self.reply, self.completion)):
            with self.subTest(order=[record['kind'] for record in records]):
                self.run_rescan(records)

    def test_rejects_records_from_before_the_click(self):
        records = (self.command, self.reply, self.completion)
        for index, description in enumerate(('rescan command', 'rescan acknowledgement', 'rescan completion')):
            with self.subTest(record=description), self.assertRaisesRegex(RuntimeError, description):
                self.run_rescan(records[:index] + records[index + 1:], before=(records[index],))

    def test_rejects_missing_records(self):
        records = (self.command, self.reply, self.completion)
        for index, description in enumerate(('rescan command', 'rescan acknowledgement', 'rescan completion')):
            with self.subTest(record=description), self.assertRaisesRegex(RuntimeError, description):
                self.run_rescan(records[:index] + records[index + 1:])

    def test_preserves_rescan_assertions(self):
        cases = (
            ('invalid rescan scan_id', dict(self.command, data={'scan_id': 'invalid'}), self.reply, self.completion),
            ('rescan acknowledgement', self.command, dict(self.reply, id='ui-1'), self.completion),
            ('rescan request failed', self.command, dict(self.reply, ok=False), self.completion),
            ('was not acknowledged as accepted', self.command,
             dict(self.reply, data=dict(self.reply['data'], scan_id='b' * 32)), self.completion),
            ('was not acknowledged as accepted', self.command,
             dict(self.reply, data=dict(self.reply['data'], accepted=False)), self.completion),
            ('rescan completion', self.command, self.reply,
             dict(self.completion, data=dict(self.completion['data'], scan_id='b' * 32))),
            ('rescan did not succeed', self.command, self.reply,
             dict(self.completion, data=dict(self.completion['data'], ok=False))),
        )
        for description, command, reply, completion in cases:
            with self.subTest(description=description), self.assertRaisesRegex(RuntimeError, description):
                self.run_rescan((command, reply, completion))

    def test_rejects_reused_scan_id(self):
        with self.assertRaisesRegex(RuntimeError, 'reused rescan scan_id'):
            self.run_rescan((self.command, self.reply, self.completion), before=(dict(self.command, id='ui-1'),))

    def test_requires_visible_accessible_status(self):
        with self.assertRaisesRegex(RuntimeError, 'visible rescan status'):
            self.run_rescan((self.command, self.reply, self.completion), status=False)
