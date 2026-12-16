"""Drive the editing guard, bundled Help and icon picker in the Linux desktop."""

from contextlib import ExitStack
from pathlib import Path
import subprocess
import sys

from driver import CATALOG, Child, LOG, wait
from library import Atspi, Desktop, GLib, Input, messages, nodes
from tools.release.installer_smoke import require


def checked(node):
    return node.get_state_set().contains(Atspi.StateType.CHECKED)


def text_of(node):
    if 'Text' in node.get_interfaces():
        return Atspi.Text.get_text(node, 0, -1)
    return node.get_name()


def focused(node):
    return node.get_state_set().contains(Atspi.StateType.FOCUSED)


def guard_apply(node):
    if (node.get_role() != Atspi.Role.PUSH_BUTTON or node.get_name() != CATALOG['unsaved.apply']
            or not node.get_state_set().contains(Atspi.StateType.SENSITIVE)):
        return False
    parent = node.get_parent()
    while parent is not None:
        if parent.get_role() == Atspi.Role.DIALOG:
            return (parent.get_name() == CATALOG['unsaved.title']
                    and parent.get_state_set().contains(Atspi.StateType.SHOWING))
        parent = parent.get_parent()
    return False


def tile(ui, name):
    # The grid extends below the viewport. AT-SPI can focus an offscreen tile.
    root = ui.named(CATALOG['nav.what_to_hide'], Atspi.Role.PUSH_BUTTON)
    while root.get_role() != Atspi.Role.APPLICATION:
        root = root.get_parent()
    return wait(ui.app, f'tile {name!r}', lambda: next((
        node for node in nodes(root)
        if node.get_name() == name and node.get_role() == Atspi.Role.CHECK_BOX), None))


def exercise(ui):
    labels = ['exposed_breast', 'exposed_vulva']
    target = CATALOG['label.exposed_vulva.name']
    hide = CATALOG['nav.what_to_hide']
    settings = CATALOG['nav.all_settings']
    guard = CATALOG['unsaved.title']
    ui.wire('preview.look', lambda data: len(data['previews']) >= 18)
    toggle = tile(ui, target)
    require(not checked(toggle) and toggle.grab_focus(), 'the unsaved tile must be keyboard focusable')
    ui.pointer.key('space')
    wait(ui.app, 'Space toggles the focused tile', lambda: checked(toggle))
    ui.wire('config.set', lambda data: data['dry_run'] and not data['written'])
    require(not Path('local.py').exists(), 'a pending selection was written')

    ui.close()
    ui.named(guard)
    ui.click(CATALOG['unsaved.stay'])
    wait(ui.app, 'Stay keeps the selection', lambda: checked(tile(ui, target)))
    require(not Path('local.py').exists(), 'Stay wrote pending changes')

    ui.click(settings)
    ui.named(guard)
    ui.click(CATALOG['unsaved.discard'])
    ui.named(CATALOG['settings.search_label'])
    require(not Path('local.py').exists(), 'Discard wrote pending changes')

    ui.click(hide)
    toggle = tile(ui, target)
    require(not checked(toggle), 'Discarded selection came back')
    require(toggle.grab_focus(), 'could not refocus the tile after Discard')
    ui.pointer.key('space')
    wait(ui.app, 'Space restores the pending selection', lambda: checked(toggle))
    since = len(messages())
    ui.click(settings)
    ui.named(guard, Atspi.Role.DIALOG)
    # The dry-run cost notice can replace an AT-SPI child between polls.
    apply = wait(ui.app, 'guard Apply after the dry run', lambda: ui.find(guard_apply))
    require(apply.grab_focus(), 'could not focus guard Apply')
    wait(ui.app, 'keyboard focus on reviewed Apply', lambda: ui.find(
        lambda node: guard_apply(node) and focused(node)))
    ui.pointer.key('Return')
    ui.named(CATALOG['settings.search_label'])
    ui.wire('config.set', lambda data: data['written'] and not data['dry_run'], since=since)
    require(Path('local.py').exists(), 'Apply did not write the scratch config')

    quality_help = 'quality target as CRF for software encoding'
    ui.click(CATALOG['settings.learn_more'])
    ui.named(CATALOG['help.close'])
    def quality_page():
        return ui.find(lambda node: quality_help in text_of(node))
    wait(ui.app, 'the matching bundled Quality Help page', quality_page)
    ui.click(CATALOG['help.contents'])
    ui.click(CATALOG['help.back'])
    wait(ui.app, 'Back restores the Quality Help page', quality_page)
    ui.click(CATALOG['help.close'])
    search = wait(ui.app, 'the editable settings search after closing Help', lambda: ui.find(
        lambda node: node.get_state_set().contains(Atspi.StateType.EDITABLE)
        and (node.get_name() == CATALOG['settings.search_label'] or text_of(node) == 'encode_crf')))
    require(search.grab_focus(), 'could not focus the icon search')
    ui.pointer.key('End')
    for _ in 'encode_crf':
        ui.pointer.key('BackSpace')
    for char in 'app icon':
        ui.pointer.key('space' if char == ' ' else char)
    since = len(messages())
    current = ui.named(CATALOG['app_icon.censored_play'], Atspi.Role.RADIO_BUTTON)
    require(checked(current) and current.grab_focus(), 'the current icon must be keyboard focusable')
    ui.pointer.key('Right')
    next_icon = ui.named(CATALOG['app_icon.bars_shield'], Atspi.Role.RADIO_BUTTON)
    wait(ui.app, 'arrow selects the next icon', lambda: focused(next_icon) and checked(next_icon))
    caption = CATALOG['settings.icon.tray_preview'].format(name=CATALOG['app_icon.bars_shield'])
    wait(ui.app, 'tray preview for the selected icon', lambda: ui.find(lambda node: caption in text_of(node)))
    ui.wire('config.set', lambda data: data['dry_run'] and not data['written'], since=since)
    ui.wire('config.set', lambda data: data['written'] and not data['dry_run'], since=since)
    ui.log(r'app icon: bars_shield')
    require(focused(next_icon) and checked(next_icon), 'automatic save lost icon selection or focus')
    ui.named(CATALOG['settings.reset'])
    ui.pointer.key('Tab')
    wait(ui.app, 'Tab goes to icon Reset', lambda: ui.find(
        lambda node: node.get_name() == CATALOG['settings.reset'] and focused(node)))
    ui.pointer.key('Return')
    ui.wire('config.reset', lambda data: data['dry_run'] and not data['written'], since=since)
    ui.wire('config.reset', lambda data: data['written'] and not data['dry_run'], since=since)
    wait(ui.app, 'automatic reset restores the original icon', lambda: checked(current))

    ui.click(hide)
    ui.wire('config.get', lambda data: any(
        row['path'] == 'items_to_censor' and set(row['value']) == set(labels) and row['source'] == 'local'
        for row in data['settings']), since=since)
    require(checked(tile(ui, target)), 'navigation lost the saved selection')
    for name in ('config.set', 'config.reset'):
        results = [msg['data'] for msg in messages()[since:]
                   if msg['kind'] == 'result' and msg['name'] == name and msg.get('ok')]
        require([data['dry_run'] for data in results] == [True, False],
                f'{name} did not check and save the icon exactly once')
    covered_look(ui)
    reverse_window(ui)
    ui.close()


def covered_look(ui):
    # Focusing a covered part must switch to the clothed art. A preset
    # changes the preview immediately, then Apply refreshes the saved side.
    label = 'covered_breast'
    path = f'item_overrides.{label}.censor_style'
    target = tile(ui, CATALOG[f'label.{label}.name'])
    since = len(messages())
    require(not checked(target) and target.grab_focus(), 'could not focus the unchecked covered tile')

    def pixels(batch, i):
        # The cache key includes the switch list, even for an identical tile.
        return Path(batch['previews'][i]['path']).read_bytes()

    def clothed(data):
        return len(data['previews']) >= 18 and any(box['label'] == label for box in data['previews'][0]['boxes'])

    before = ui.wire('preview.look', clothed, since=since)
    since = len(messages())
    ui.pointer.key('space')
    wait(ui.app, 'covered selection', lambda: checked(target))
    enabled = ui.wire('preview.look', clothed, since=since)
    require(pixels(before, 0) != pixels(enabled, 0), 'selection reused the off figure')
    since = len(messages())
    preset_start = since
    ui.pointer.key('Tab')
    wait(ui.app, 'preset focus', lambda: ui.find(lambda n: focused(n) and n.get_role() == Atspi.Role.COMBO_BOX))
    for char in CATALOG['look.preset.bars'][:2].lower():
        ui.pointer.key(char)
    change = ui.wire('preview.look', lambda data: data.get('overrides', {}).get(path, {}).get('type') == 'bar',
                     since=since, kind='cmd')
    drawn = ui.wire('preview.look', clothed, since=since)
    index = next(i for i, entry in enumerate(change['previews']) if entry['art']['item'] == f'tile.{label}.female')
    for i in (0, index):
        require(pixels(drawn, i) != pixels(enabled, i), 'preset reused the previous look')
    ui.pointer.key('Tab')
    wait(ui.app, 'Manage stickers on the selected censor before its first tag', lambda: ui.find(
        lambda n: focused(n) and n.get_name() == CATALOG['hide.sticker.manage_for'].format(label=CATALOG[f'label.{label}.name'])))
    ui.pointer.key('Tab')
    wait(ui.app, 'Customize on the active tile', lambda: ui.find(
        lambda n: focused(n) and n.get_name() == CATALOG['hide.customize.go'].format(label=CATALOG[f'label.{label}.name'])))
    ui.pointer.key('Return')
    panel = ui.named(CATALOG['hide.customize'], Atspi.Role.LANDMARK)
    compare = next(node for node in nodes(panel) if node.get_name() == CATALOG['hide.preview.compare'])
    require(compare.grab_focus(), 'comparison is not keyboard accessible')
    since = len(messages())
    ui.pointer.key('Return')

    def sample(data):
        return len(data['previews']) == 1 and data['previews'][0]['boxes'][0]['label'] == label

    saved = ui.wire('preview.look', sample, since=since)
    require(pixels(saved, 0) == pixels(before, index) == pixels(enabled, index), 'saved look includes a pending preset')
    ui.wire('config.set', lambda data: data['dry_run'] and any(
        row['path'] == path and row['value']['type'] == 'bar' for row in data['draft']['settings']), since=preset_start)
    since = len(messages())
    ui.click(CATALOG['hide.pending.apply'])
    ui.wire('config.get', lambda data: any(row['path'] == path and row['source'] == 'local'
            and row['value']['type'] == 'bar' for row in data['settings']), since=since)
    refreshed = ui.wire('preview.look', sample, since=since)
    require(pixels(refreshed, 0) == pixels(drawn, index), 'saved sample did not refresh')


def expected_new_show_window(label, *, feather):
    return {f'reverse.windows.{label}.censor_style': {'type': 'show', 'feather': feather},
            f'reverse.windows.{label}.activates_background': True}


def reverse_window(ui):
    """A saved window keeps its edited look through a full keyboard cycle."""
    path = 'reverse.windows.face_masc.censor_style'
    # Feather changes pixels on a curved edge. A solid box fills its mask.
    saved = {'type': 'show', 'shape': 'ellipse'}
    look = dict(saved, feather=0.25)
    root = ui.named(CATALOG['nav.what_to_hide'], Atspi.Role.PUSH_BUTTON)
    while root.get_role() != Atspi.Role.APPLICATION:
        root = root.get_parent()

    def focus(name):
        target = wait(ui.app, name, lambda: next((n for n in nodes(root) if n.get_name() == name), None))
        require(target.grab_focus(), f'could not focus {name}')
        wait(ui.app, name, lambda: focused(target))
        return target

    def switch_part(choice, selected, label='face_masc'):
        name = CATALOG['hide.tile.choice'].format(label=CATALOG[f'label.{label}.name'],
                                                  choice=CATALOG[f'hide.tile.{choice}'])
        target = focus(name)
        require(target.get_role() == Atspi.Role.CHECK_BOX and checked(target) != selected,
                f'unexpected starting state for {name}')
        ui.pointer.key('space')
        wait(ui.app, name, lambda: focused(target) and checked(target) == selected)
        return target

    def resolved(data):
        return any(label['label'] == 'face_masc' and label['window']
                   and label['fields']['censor_style']['source'] == path
                   and label['fields']['censor_style']['value'] == look for label in data['labels'])

    def sample(since, overrides, item='tile.face_masc.male'):
        def pixels():
            batch = messages()[since:]
            for cmd in batch:
                if cmd['kind'] != 'cmd' or cmd['name'] != 'preview.look':
                    continue
                data = cmd['data']
                if data.get('overrides', {}) != overrides or data.get('resets'):
                    continue
                for i, request in enumerate(data['previews']):
                    if request['art']['item'] != item or request.get('mode') != 'reverse':
                        continue
                    return next((Path(reply['data']['previews'][i]['path']).read_bytes() for reply in batch
                                 if reply['kind'] == 'result' and reply['id'] == cmd['id'] and reply.get('ok')), None)
            return None
        return wait(ui.app, 'reverse face sample', pixels)

    focus(CATALOG['hide.mode.reverse'])
    ui.pointer.key('space')
    since = len(messages())
    switch_part('clear', True)
    focus('Style shape')
    ui.pointer.key('e')
    ui.wire('config.set', lambda data: data['dry_run'] and any(
        row['path'] == path and row['value'] == saved for row in data['draft']['settings']), since=since)
    since = len(messages())
    ui.click(CATALOG['hide.pending.apply'])
    ui.wire('config.get', lambda data: any(row['path'] == path and row['source'] == 'local'
                                         for row in data['settings']), since=since)
    original = sample(since, {})
    focus('Feather')
    since = len(messages())
    for key in ('0', 'period', '2', '5'):
        ui.pointer.key(key)
    ui.wire('config.set', lambda data: data['dry_run'] and resolved(data['draft']), since=since)
    edited = sample(since, {path: look})
    require(edited != original, 'the feathered ellipse did not change the sample')
    switch_part('censor', True)
    switch_part('censor', False)
    since = len(messages())
    switch_part('clear', True)
    ui.wire('config.set', lambda data: data['dry_run'] and resolved(data['draft']), since=since)
    require(sample(since, {path: look}) == edited, 'cycling lost the edited sample')
    since = len(messages())
    ui.click(CATALOG['hide.pending.apply'])
    ui.wire('config.set', lambda data: data == {'values': {path: look}, 'dry_run': False}, since=since, kind='cmd')
    ui.wire('config.get', resolved, since=since)
    require(sample(since, {}) == edited, 'the saved sample differs from the restored preview')

    # Replacing the tile images during a redraw must not scroll the focused
    # controls below the grid out of view. Start with the images present.
    alt = CATALOG['hide.tile.alt'].format(label=CATALOG['label.face_masc.name'])

    def tile_drawn():
        try:
            return any(n.get_name() == alt and n.get_role() == Atspi.Role.IMAGE for n in nodes(root))
        except GLib.Error:
            return False  # WebKit replaces the placeholder during traversal.

    wait(ui.app, 'saved tile drawn', tile_drawn)
    # Enter the section at its switch. WebKit can report focus on an
    # offscreen number field without scrolling to it.
    switch = focus(CATALOG['hide.person.switch'])
    require(switch.get_state_set().contains(Atspi.StateType.SHOWING), 'person switch is out of view')
    strength = focus('Strength')
    require(strength.get_state_set().contains(Atspi.StateType.SHOWING), 'frame strength is out of view before editing')
    since = len(messages())
    ui.pointer.key('Up')
    ui.wire('config.set', lambda data: data['dry_run'] and 'reverse.frame_style' in data['values'],
            since=since, kind='cmd')
    ui.wire('config.set', lambda data: data['dry_run'] and not data['written'], since=since)
    ui.wire('preview.look', lambda data: len(data['previews']) >= 18, since=since)
    wait(ui.app, 'frame edit reviewed', lambda: ui.find(lambda n: n.get_name() == CATALOG['hide.pending.apply']
         and n.get_state_set().contains(Atspi.StateType.SENSITIVE)))
    wait(ui.app, 'tile redrawn after frame edit', tile_drawn)
    bar = ui.named(CATALOG['hide.pending.region'], Atspi.Role.LANDMARK).get_extents(Atspi.CoordType.SCREEN)
    field = strength.get_extents(Atspi.CoordType.SCREEN)
    require(focused(strength) and strength.get_state_set().contains(Atspi.StateType.SHOWING),
            'redrawing the tiles hid the focused frame strength')
    require(field.y + field.height <= bar.y, 'the draft bar covered the focused frame strength')
    ui.click(CATALOG['hide.pending.discard'])

    # A keyboard user can opt out immediately after adding a censor.
    # Check the actual focused boxes against the review bar at both widths.
    def face_choice(key):
        return CATALOG['hide.tile.choice'].format(label=CATALOG['label.face_femme.name'],
                                                  choice=CATALOG[f'hide.tile.{key}'])

    def keyboard_flow(width, height):
        # Xvfb routes keys to the window under the pointer after resize.
        ui.pointer.move(150, 150)
        ui.pointer.resize(CATALOG['app.window_title'], width, height)
        wait(ui.app, f'window width {width}', lambda: ui.find(
            lambda node: node.get_role() == Atspi.Role.FRAME
            and node.get_extents(Atspi.CoordType.SCREEN).width == width))
        focus(face_choice('trigger'))
        focus(CATALOG['hide.figure.tiles'])
        ui.pointer.key('Return')
        trigger = tile(ui, face_choice('trigger'))
        wait(ui.app, 'figure shortcut to selected part', lambda: focused(trigger))
        require(not checked(trigger), 'unexpected initial trigger')
        wait(ui.app, 'focused trigger in view', lambda: trigger.get_state_set().contains(Atspi.StateType.SHOWING))
        ui.pointer.key('Tab')
        censor = tile(ui, face_choice('censor'))
        wait(ui.app, f'Tab to censor at {width}', lambda: focused(censor)
             and censor.get_state_set().contains(Atspi.StateType.SHOWING))
        ui.pointer.key('space')
        wait(ui.app, 'first censor also triggers', lambda: checked(trigger) and checked(censor) and focused(censor))
        review = ui.named(CATALOG['hide.pending.region'], Atspi.Role.LANDMARK)

        def visible(node):
            box = node.get_extents(Atspi.CoordType.SCREEN)
            bar = review.get_extents(Atspi.CoordType.SCREEN)
            return (focused(node) and node.get_state_set().contains(Atspi.StateType.SHOWING)
                    and 0 <= box.x < box.x + box.width <= width
                    and 0 <= box.y < box.y + box.height <= bar.y < height)

        wait(ui.app, f'visible censor at {width}', lambda: visible(censor))
        since = len(messages())
        switch_part('trigger', False, 'face_femme')
        ui.wire('config.set', lambda data: data['dry_run'] and any(
            row['label'] == 'face_femme' and row['rendered'] and not row['window'] and not row['triggers_effect']
            for row in data['draft']['labels']), since=since)
        ui.wire('preview.look', lambda data: len(data['previews']) >= 18, since=since)
        wait(ui.app, f'visible trigger after redraw at {width}', lambda: visible(trigger))
        require(checked(censor) and not checked(trigger), 'trigger opt-out changed the censor')
        if width == 1280:
            customize_and_remove(trigger)
        since = len(messages())
        ui.click(CATALOG['hide.pending.discard'])
        wait(ui.app, 'discard restores both controls', lambda: not checked(censor) and not checked(trigger))
        ui.wire('preview.look', lambda data: len(data['previews']) >= 18, since=since)

    def customize_and_remove(trigger):
        # A pending custom look must leave the renderer in the same
        # transaction as the censor, with a populated tile and usable Apply.
        style = 'reverse.censor.overrides.face_femme.censor_style'
        item = 'tile.face_femme.female'
        ui.pointer.key('Tab')
        wait(ui.app, 'censor before Look', lambda: focused(tile(ui, face_choice('censor'))))
        ui.pointer.key('Tab')
        wait(ui.app, 'reverse Look picker', lambda: ui.find(
            lambda node: focused(node) and node.get_role() == Atspi.Role.COMBO_BOX))
        since = len(messages())
        for char in CATALOG['look.preset.pixelate'][:2].lower():
            ui.pointer.key(char)
        values = ui.wire('config.set', lambda data: data['dry_run']
                         and data['values'].get(style, {}).get('type') == 'pixel', since=since, kind='cmd')['values']
        pixelated = sample(since, values, item)
        since = len(messages())
        switch_part('censor', False, 'face_femme')
        inactive = {'reverse.censor.inactive.face_femme': {'censor_style': values[style]},
                    'reverse.trigger.overrides.face_femme': False}
        covered = sample(since, inactive, item)
        require(covered != pixelated, 'removing Pixelate left the same pixels')
        wait(ui.app, 'Apply after removing Pixelate', lambda: ui.find(
            lambda node: node.get_name() == CATALOG['hide.pending.apply']
            and node.get_state_set().contains(Atspi.StateType.SENSITIVE)))
        since = len(messages())
        switch_part('clear', True, 'face_femme')
        clear = sample(since, {**inactive, 'reverse.windows.face_femme.censor_style': {'type': 'show'},
                               'reverse.windows.face_femme.activates_background': True}, item)
        require(clear != covered and not checked(trigger), 'keeping clear lost pixels or changed the trigger')

    keyboard_flow(1280, 800)
    keyboard_flow(720, 480)
    ui.pointer.resize('BetaSuite', 1280, 800)

    # A new window can have a recoverable customization with no active paths.
    before = Path('local.py').read_bytes()
    values = expected_new_show_window('face_femme', feather=0.25)
    switch_part('clear', True, 'face_femme')
    focus('Feather')
    since = len(messages())
    for key in ('0', 'period', '2', '5'):
        ui.pointer.key(key)
    ui.wire('config.set', lambda data: data['dry_run'] and data['values'] == values, since=since, kind='cmd')
    wait(ui.app, 'new window cost ready', lambda: ui.find(lambda n: n.get_name() == CATALOG['hide.pending.apply']
         and n.get_state_set().contains(Atspi.StateType.SENSITIVE)))
    ui.pointer.move(150, 150)
    ui.pointer.resize('BetaSuite', 720, 480)
    review = ui.named(CATALOG['hide.pending.region'], Atspi.Role.LANDMARK)
    wait(ui.app, 'minimum review width', lambda: 0 < review.get_extents(Atspi.CoordType.SCREEN).width <= 720)
    bounds = review.get_extents(Atspi.CoordType.SCREEN)
    for action in ('apply', 'discard'):
        button = ui.named(CATALOG[f'hide.pending.{action}'], Atspi.Role.PUSH_BUTTON)
        box = button.get_extents(Atspi.CoordType.SCREEN)
        require(bounds.y <= box.y and box.y + box.height <= bounds.y + bounds.height <= 480
                and bounds.x <= box.x and box.x + box.width <= bounds.x + bounds.width <= 720,
                f'clipped review action {action}')
    ui.pointer.resize('BetaSuite', 1280, 800)

    def suspend():
        switch_part('censor', True, 'face_femme')
        switch_part('censor', False, 'face_femme')

    suspend()
    ui.close()
    dialog = ui.named(CATALOG['unsaved.suspended_title'], Atspi.Role.DIALOG)
    require(not any(n.get_name() == CATALOG['unsaved.apply'] for n in nodes(dialog)), 'inactive Apply offered')
    ui.click(CATALOG['unsaved.stay'])
    since = len(messages())
    switch_part('clear', True, 'face_femme')
    ui.wire('config.set', lambda data: data['dry_run'] and data['values'] == values, since=since, kind='cmd')
    suspend()
    ui.click(CATALOG['nav.all_settings'])
    ui.named(CATALOG['unsaved.suspended_title'], Atspi.Role.DIALOG)
    ui.click(CATALOG['unsaved.discard'])
    ui.named(CATALOG['settings.search_label'])
    require(Path('local.py').read_bytes() == before, 'suspending or discarding a window wrote settings')


def run(binary):
    command = [binary, '--locale', 'en-US', '--view', 'what-to-hide', '--search', 'encode_crf',
               '--log-level', 'trace', '--log-file', str(LOG.resolve())]
    with ExitStack() as stack:
        pointer = Input()
        stack.callback(pointer.close)
        console = stack.enter_context(Path('console.log').open('wb'))
        app = subprocess.Popen(command, stdout=console, stderr=subprocess.STDOUT)
        stack.callback(app.wait, 5)
        stack.callback(lambda: app.kill() if app.poll() is None else None)
        child = Child(app, None, stack)
        exercise(Desktop(app, pointer))
        require(app.wait(timeout=15) == 0, 'desktop did not close cleanly')
        require(child.exited(1000), 'engine survived window close')


if __name__ == '__main__':
    run(sys.argv[1])
