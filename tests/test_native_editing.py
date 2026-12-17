"""Exercise reverse editing across AT-SPI tree replacements."""

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


class StaleNode(Exception):
    pass


class ReachedCheckbox(Exception):
    pass


def node(name, role, *children, showing=True):
    control = Mock()
    control.get_name.return_value = name
    control.get_role.return_value = role
    control.get_child_count.return_value = len(children)
    control.get_child_at_index.side_effect = children.__getitem__
    control.get_state_set.return_value.contains.side_effect = lambda state: (
        state == 'focused' or (showing and state == 'showing'))
    return control


class NativeEditingTests(unittest.TestCase):
    def setUp(self):
        native = Path(__file__).resolve().parents[1] / 'ui/tests/native'
        atspi = Mock()
        atspi.StateType = SimpleNamespace(FOCUSED='focused', CHECKED='checked', SHOWING='showing')
        with patch.object(sys, 'path', [str(native), *sys.path]), patch.dict(sys.modules, {
                'gi': Mock(), 'gi.repository': SimpleNamespace(Atspi=atspi, GLib=SimpleNamespace(Error=StaleNode))}):
            for module in ('editing', 'driver', 'library'):
                sys.modules.pop(module, None)
            import driver
            import editing
        self.editing = editing
        clock = Mock()
        clock.monotonic.side_effect = range(100)
        clock.sleep.side_effect = [None] * 30  # Bound retries even if the deadline check breaks.
        self.enterContext(patch.object(driver, 'time', clock))
        self.enterContext(patch.object(editing, 'messages', return_value=[]))
        self.ui = editing.Desktop(Mock(pid=42), Mock())
        self.ui.app.poll.return_value = None
        catalog = editing.CATALOG
        name = catalog['hide.tile.choice'].format(label=catalog['label.face_masc.name'],
                                                  choice=catalog['hide.tile.clear'])
        role = atspi.Role
        nav = node(catalog['nav.what_to_hide'], role.PUSH_BUTTON)
        mode = node(catalog['hide.mode.reverse'], role.RADIO_BUTTON)
        self.stale = node('', role.PANEL)
        self.stale.get_child_count.side_effect = StaleNode('application no longer exists')
        old = node('', role.APPLICATION, nav, mode, self.stale)
        nav.get_parent.return_value = old
        self.target = node(name, role.CHECK_BOX, showing=False)
        self.other = node(name, role.CHECK_BOX)
        foreign = node('', role.APPLICATION, self.other)
        foreign.get_process_id.return_value = 99
        similar = node(name + ' extra', role.CHECK_BOX)
        fresh = node('', role.APPLICATION, similar, self.target)
        old.get_process_id.return_value = fresh.get_process_id.return_value = 42
        self.desktop = node('', role.DESKTOP_FRAME, foreign, old)
        atspi.get_desktop.return_value = self.desktop
        self.replacement = (foreign, fresh)
        self.ui.pointer.key.side_effect = [None, ReachedCheckbox()]

    def test_reacquires_owned_offscreen_checkbox(self):
        def replace_tree():
            self.desktop.get_child_at_index.side_effect = self.replacement.__getitem__
            raise StaleNode('application no longer exists')

        self.stale.get_child_count.side_effect = replace_tree
        with self.assertRaises(ReachedCheckbox):
            self.editing.reverse_window(self.ui)
        self.target.grab_focus.assert_called_once_with()
        self.other.grab_focus.assert_not_called()
        self.assertIsNone(self.ui.find(lambda n: n is self.target))

    def test_permanently_stale_tree_times_out(self):
        with self.assertRaisesRegex(RuntimeError, 'app exit=None'):
            self.editing.reverse_window(self.ui)
        self.assertGreater(self.stale.get_child_count.call_count, 1)

    def test_other_errors_propagate(self):
        self.stale.get_child_count.side_effect = ValueError('invalid child')
        with self.assertRaisesRegex(ValueError, 'invalid child'):
            self.editing.reverse_window(self.ui)

    def test_exit_stops_retry(self):
        def exit_app():
            self.ui.app.poll.return_value = 7
            raise StaleNode()

        self.stale.get_child_count.side_effect = exit_app
        with self.assertRaisesRegex(RuntimeError, 'app exit=7'):
            self.editing.reverse_window(self.ui)
        self.stale.get_child_count.assert_called_once_with()
