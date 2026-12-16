"""Exercise rendered media and persisted feedback in a scratch Linux desktop."""

from contextlib import ExitStack, closing
import hashlib
import os
from pathlib import Path
from types import SimpleNamespace
import re
import sqlite3
import subprocess
import sys

from driver import CATALOG, LOG, wait
from editing import checked, focused, text_of, tile
from library import Atspi, GLib, Input, app_session, close_session, messages, nodes, submit
from media_fixture import (
    MODEL, MODEL_ID, PHOTO_BAR_RGB, PHOTO_SOURCE_RGB, PREVIEW_OFFSET, STICKER_RGB, legacy_sticker, solid_png,
)
from tools.release.installer_smoke import require

ROOT = Path.cwd()
CATALOG_DB = Path(os.environ['XDG_DATA_HOME']) / 'betasuite/data/catalog.sqlite'
MOTION = ROOT / 'input/motion.mp4'
PHOTO = ROOT / 'input/still.png'
ADJACENT = ROOT / 'input/adjacent.png'
LABEL = 'exposed_breast'
LABEL_NAME = CATALOG[f'label.{LABEL}.name']


def import_media(ui, path):
    ui.click(CATALOG['library.add_files'])
    ui.choose_path(CATALOG['library.files_dialog'], path)
    ui.named(path.name, Atspi.Role.PUSH_BUTTON)


def render_job(ui, source, *, preview=False):
    ui.click(CATALOG['nav.library'])
    job = submit(ui, source.name, preview=preview, video=source.suffix == '.mp4')
    ui.state(job, 'completed')
    done = ui.wire('job.file', lambda data: data['job'] == job and data['state'] == 'processed', kind='event')
    path = Path(done['output'])
    require(path.is_relative_to(ROOT / 'output') and path.stat().st_size > 0, 'missing scratch render')
    return path


def exchange(ui, name, since, match):
    request = wait(ui.app, f'{name} request', lambda: next((
        msg for msg in messages()[since:] if msg['kind'] == 'cmd' and msg['name'] == name
        and match(msg['data'])), None))
    result = wait(ui.app, f'{name} readback', lambda: next((
        msg['data'] for msg in messages()[since:] if msg['kind'] == 'result'
        and msg['id'] == request['id'] and msg['name'] == name and msg['ok']), None))
    return request['data'], result


def open_media(ui, path, button=None):
    since = len(messages())
    log_at = LOG.stat().st_size
    if button is None:
        ui.click(CATALOG['nav.player'])
        ui.click(CATALOG['player.open'])
        ui.choose_path(CATALOG['player.dialog_title'], path)
    else:
        ui.click(button)
    if path.suffix == '.mp4':
        ui.log(r'playing ' + re.escape(path.name), log_at)
        if button is None:
            ui.log(r'video loadeddata at ', log_at)
            ui.click(CATALOG['player.play'])
        ui.log(r'video first frame at ', log_at)
        ui.log(r'video playing at ', log_at)
    else:
        ui.log(r'showing ' + re.escape(path.name), log_at)
        ui.log(r'photo shown at ', log_at)
    _, result = exchange(ui, 'feedback.list', since, lambda data: data['path'] == str(path))
    return result


def visible_text(ui, text):
    return wait(ui.app, f'visible text {text!r}', lambda: ui.find(lambda node: text_of(node) == text))


def frame(ui, name):
    return ui.pointer.picture(ui.named(name, Atspi.Role.IMAGE).get_extents(Atspi.CoordType.SCREEN))


def mark(ui, verdict, label):
    index = len(messages())
    ui.click(CATALOG['feedback.missed' if verdict == 'missed' else 'feedback.too_much'])
    ui.click(CATALOG[f'label.{label}.name' if label else 'feedback.not_sure'])
    row = ui.wire('feedback.add', since=index)
    require((row['label'], row['verdict']) == (label, verdict), 'mark saved the wrong label or verdict')
    return row


def photo_flow(ui):
    import_media(ui, ADJACENT)
    adjacent = render_job(ui, ADJACENT)
    import_media(ui, PHOTO)
    result = render_job(ui, PHOTO)
    ui.click(PHOTO.name)
    listed = open_media(ui, result, CATALOG['library.view'])
    result_alt = CATALOG['photo.alt'].format(name=result.name)
    original_alt = CATALOG['photo.alt_original'].format(name=PHOTO.name)
    source_color = int.from_bytes(bytes(PHOTO_SOURCE_RGB), 'big')
    bar_color = int.from_bytes(bytes(PHOTO_BAR_RGB), 'big')
    wait(ui.app, 'rendered photo shows the censor bar', lambda: bar_color in frame(ui, result_alt))
    log_at = LOG.stat().st_size
    ui.click(CATALOG['photo.show_original'], None)
    ui.log(r'photo shown at ', log_at)
    # Accessibility and image load can arrive before the X11 paint.
    wait(ui.app, 'original photo shows its source color without the bar', lambda: (
        source_color in (pixels := frame(ui, original_alt)) and bar_color not in pixels))
    log_at = LOG.stat().st_size
    ui.click(CATALOG['photo.show_result'], None)
    ui.log(r'photo shown at ', log_at)
    wait(ui.app, 'rendered photo shows the bar again', lambda: bar_color in frame(ui, result_alt))
    ui.click(CATALOG['photo.close'])
    wait(ui.app, 'Close restores focus to View censored', lambda: focused(ui.named(CATALOG['library.view'])))

    log_at = LOG.stat().st_size
    since = len(messages())
    ui.click(CATALOG['library.view_source'])
    ui.log(r'photo shown at ', log_at)
    wait(ui.app, 'View original opens the same comparison', lambda: source_color in frame(ui, original_alt))
    require(not ui.find(lambda node: node.get_name() == CATALOG['feedback.missed']),
            'an unseen censored result offered feedback')
    close = ui.named(CATALOG['photo.close'], Atspi.Role.PUSH_BUTTON)
    require(close.grab_focus(), 'the photo viewer must accept keyboard focus')
    log_at = LOG.stat().st_size
    ui.pointer.key('Right')
    ui.log(r'photo shown at ', log_at)
    adjacent_alt = CATALOG['photo.alt'].format(name=adjacent.name)
    wait(ui.app, 'Right shows the next censored photo', lambda: bar_color in frame(ui, adjacent_alt))
    require(not ui.find(lambda node: node.get_name() == CATALOG['photo.alt_original'].format(name=ADJACENT.name)),
            'navigation revealed the next original')
    require(not any(msg['name'] == 'catalog.thumbnail' and msg['kind'] == 'cmd' and msg['data']['reveal']
                    for msg in messages()[since:]), 'the viewer requested a clear thumbnail')
    log_at = LOG.stat().st_size
    ui.pointer.key('Left')
    ui.log(r'photo shown at ', log_at)
    wait(ui.app, 'Left shows the previous censored photo', lambda: bar_color in frame(ui, result_alt))

    index = len(messages())
    opener = ui.named(CATALOG['feedback.missed'], Atspi.Role.PUSH_BUTTON)
    ui.activate(opener)
    first = ui.named(CATALOG['label.exposed_feet.name'])
    wait(ui.app, 'first alphabetized label receives focus', lambda: focused(first))
    not_sure = ui.named(CATALOG['feedback.not_sure']).get_extents(Atspi.CoordType.SCREEN)
    cancel = ui.named(CATALOG['feedback.cancel'], Atspi.Role.PUSH_BUTTON)
    require(cancel.get_extents(Atspi.CoordType.SCREEN).y >= not_sure.y + not_sure.height,
            'Cancel shares a row with the label choices')
    ui.activate(cancel)
    wait(ui.app, 'Cancel restores feedback focus', lambda: focused(opener))
    require(not any(msg['name'] == 'feedback.add' for msg in messages()[index:]), 'Cancel saved feedback')

    row = mark(ui, 'missed', LABEL)
    visible_text(ui, CATALOG['feedback.saved_still'])
    require(row['time'] is None and row['at_seconds'] is None, 'photo feedback has a timestamp')
    return check_stored(PHOTO, result, listed['result'], row, None)


def slider(ui):
    return ui.named(CATALOG['player.position'], Atspi.Role.SLIDER)


def set_position(ui, fraction):
    bar = slider(ui)
    bounds = bar.get_extents(Atspi.CoordType.SCREEN)
    ui.pointer.move(bounds.x + round(bounds.width * fraction), bounds.y + bounds.height // 2)
    ui.pointer.button(True)
    ui.pointer.button(False)
    measured = wait(ui.app, 'scrub to requested region', lambda: (
        value if abs((value := slider(ui).get_current_value()) / bar.get_maximum_value() - fraction) < 0.06 else None))
    return measured


def stored(path=CATALOG_DB):
    with closing(sqlite3.connect(f'{path.as_uri()}?mode=ro', uri=True, timeout=5)) as db:
        return db.execute('SELECT id, hash, at_seconds, label, verdict, detection_key, censor_key, '
                          'encode_key, preview FROM feedback ORDER BY id').fetchall()


def check_stored(source, output, result, mark_row, player_time):
    item = hashlib.md5(source.read_bytes()).hexdigest()[-16:]
    # Pin keys to the actual generated filename and source hash, independent of feedback.
    keyed = re.search(r'-d([0-9a-f]+)-c([0-9a-f]+)(?:-e([0-9a-f]+))?', output.name)
    require(keyed is not None, f'no cache keys in {output.name}')
    keys = dict(zip(('detection', 'censor', 'encode'), keyed.groups()))
    require(result['item'] == item and result['keys'] == mark_row['keys'] == keys, 'wrong feedback provenance')
    source_time = None
    if player_time is not None:
        require(abs(mark_row['time'] - player_time) < 0.2, 'captured time differs from paused player')
        source_time = round(mark_row['time'] + result['offset'], 3)
    require(mark_row['at_seconds'] == source_time, 'feedback stored on the wrong timeline')
    expected = (mark_row['id'], item, source_time, mark_row['label'], mark_row['verdict'],
                *keys.values(), int(result['preview']))
    require(expected in stored(), f'catalog readback did not match {expected!r}')
    return expected


def mark_name(row):
    seconds = int(row['time'])
    verdict = 'missed' if row['verdict'] == 'missed' else 'censored too much'
    label = CATALOG[f'label.{row["label"]}.name'] if row['label'] else CATALOG['feedback.not_sure']
    return f'{seconds // 60}:{seconds % 60:02d}: {verdict}, {label}'


def video_flow(ui):
    ui.click(CATALOG['nav.library'])
    import_media(ui, MOTION)
    output = render_job(ui, MOTION)
    preview = render_job(ui, MOTION, preview=True)
    require(output != preview and f'-preview@{PREVIEW_OFFSET}.0s' in preview.name, 'preview lost its nonzero offset')
    ui.click(MOTION.name)
    original = open_media(ui, MOTION, CATALOG['library.play_source'])
    require(original['result'] is None and not ui.find(
        lambda node: node.get_name() in (CATALOG['feedback.missed'], CATALOG['feedback.too_much'])),
        'an original offered result feedback')

    ui.click(CATALOG['nav.library'])
    ui.click(MOTION.name)
    full = open_media(ui, output, CATALOG['library.play'])
    require(not full['records'] and not full['result']['preview'] and full['result']['offset'] == 0,
            'unexpected initial full-result feedback')
    ui.click(CATALOG['player.pause'])
    first_at = set_position(ui, 0.25)
    first = mark(ui, 'missed', LABEL)
    check_stored(MOTION, output, full['result'], first, first_at)

    index, before = len(messages()), stored()
    ui.click(CATALOG['feedback.too_much'])
    ui.named(CATALOG['feedback.not_sure'])
    ui.pointer.key('Escape')
    wait(ui.app, 'Escape closes the label picker', lambda: not ui.find(
        lambda node: node.get_name() == CATALOG['feedback.not_sure']))
    require(stored() == before and not any(msg['name'] == 'feedback.add' for msg in messages()[index:]),
            'Escape saved a feedback mark')

    later_at = set_position(ui, 0.7)
    require(later_at - first_at > 2, 'positions must be distinct to detect a broken seek')
    later = mark(ui, 'too_much', None)
    check_stored(MOTION, output, full['result'], later, later_at)
    wrong = mark(ui, 'missed', 'face_femme')
    ui.click(CATALOG['feedback.remove'].format(mark=mark_name(wrong)))
    wait(ui.app, 'wrong mark removed', lambda: len(stored()) == len(before) + 1
         and not any(row[0] == wrong['id'] for row in stored()))
    wait(ui.app, 'removed mark leaves the player', lambda: not ui.find(
        lambda node: node.get_name() == mark_name(wrong)))
    ui.click(mark_name(first))
    wait(ui.app, 'selecting a mark seeks back', lambda: abs(slider(ui).get_current_value() - first['time']) < 0.2)

    sliced = open_media(ui, preview)
    require(not sliced['records'] and sliced['result']['preview']
            and sliced['result']['offset'] == PREVIEW_OFFSET
            and sliced['result']['keys'] != full['result']['keys'], 'full and preview marks collided')
    ui.click(CATALOG['player.pause'])
    slice_at = set_position(ui, 0.4)
    slice_mark = mark(ui, 'too_much', 'exposed_buttocks')
    check_stored(MOTION, preview, sliced['result'], slice_mark, slice_at)
    again = open_media(ui, output)
    require(again['records'] == [first, later], 'preview feedback leaked onto the full result')
    return output, [first, later]


def find_sticker_tag(ui, name):
    def matches(node):
        return node.get_role() == Atspi.Role.CHECK_BOX and node.get_name() == name

    try:
        visible = ui.find(matches)
        if visible is not None:
            return visible if visible.get_state_set().contains(Atspi.StateType.SENSITIVE) else None

        # A short window can clip the tag list. Scroll to the exact control,
        # then let the next probe resolve it again through the SHOWING filter.
        app = ui.find(lambda node: node.get_name() == CATALOG['nav.stickers']
                      and node.get_role() == Atspi.Role.PUSH_BUTTON)
        if app is None:
            return None
        while app.get_role() != Atspi.Role.APPLICATION:
            app = app.get_parent()
        control = next((node for node in nodes(app) if matches(node)), None)
        if control is not None and control.get_state_set().contains(Atspi.StateType.SENSITIVE):
            control.scroll_to(Atspi.ScrollType.ANYWHERE)
    except GLib.Error:
        pass  # The sticker list refresh can replace accessible nodes.
    return None


def tag(ui, label, enabled):
    index = len(messages())
    name = CATALOG[f'label.{label}.name']
    control = wait(ui.app, f'visible and enabled checkbox {name!r}', lambda: find_sticker_tag(ui, name))
    require(checked(control) != enabled, f'unexpected initial state for {name}')
    ui.click(name, Atspi.Role.CHECK_BOX)
    ui.wire('stickers.tag' if enabled else 'stickers.untag', since=index)
    ui.wire('stickers.list', lambda data: (label in data['stickers'][0]['labels']) == enabled, since=index)
    wait(ui.app, f'{name} checkbox updated', lambda: (
        (control := find_sticker_tag(ui, name)) is not None and checked(control) == enabled))


def sticker_preview(ui):
    ui.click(CATALOG['nav.what_to_hide'])
    root = ui.named(CATALOG['nav.what_to_hide'])
    while root.get_role() != Atspi.Role.APPLICATION:
        root = root.get_parent()
    window = ui.named(CATALOG['app.window_title'], Atspi.Role.FRAME)
    original_window = window.get_extents(Atspi.CoordType.SCREEN)
    ui.pointer.move(150, 150)
    ui.pointer.resize(CATALOG['app.window_title'], 720, 480)
    wait(ui.app, '720×480 sticker viewport', lambda: window.get_extents(Atspi.CoordType.SCREEN).height == 480
         and window.get_extents(Atspi.CoordType.SCREEN).width == 720)
    manage = CATALOG['hide.sticker.manage_for'].format(label=LABEL_NAME)
    back = CATALOG['stickers.back_to_part'].format(label=LABEL_NAME)
    alt = CATALOG['hide.tile.alt'].format(label=LABEL_NAME)

    def in_view(node):
        if not node.get_state_set().contains(Atspi.StateType.SHOWING):
            return False
        bounds = node.get_extents(Atspi.CoordType.SCREEN)
        port = window.get_extents(Atspi.CoordType.SCREEN)
        review = ui.find(lambda child: child.get_name() == CATALOG['hide.pending.region']
                         and child.get_role() == Atspi.Role.LANDMARK)
        bottom = review.get_extents(Atspi.CoordType.SCREEN).y if review is not None else port.y + port.height
        return (port.x <= bounds.x < bounds.x + bounds.width <= port.x + port.width
                and port.y <= bounds.y < bounds.y + bounds.height <= bottom)

    def reveal(predicate, description):
        def find():
            try:
                node = next((item for item in nodes(root) if predicate(item)), None)
                if node is None or in_view(node):
                    return node
                node.scroll_to(Atspi.ScrollType.ANYWHERE)
            except GLib.Error:
                pass  # Reacquire the accessible after WebKit replaces a tile.
            return None
        return wait(ui.app, description, find)

    def count_text(count):
        return f'{count} usable sticker{"s" if count != 1 else ""} tagged for {LABEL_NAME}'

    def count_visible(count):
        return ui.find(lambda node: text_of(node) == count_text(count) and in_view(node))

    def displayed_colors():
        picture = reveal(lambda node: node.get_name() == alt and node.get_role() == Atspi.Role.IMAGE,
                         'look image visible after scrolling')
        return ui.pointer.picture(picture.get_extents(Atspi.CoordType.SCREEN))

    def focus_look():
        require(tile(ui, LABEL_NAME).grab_focus(), 'could not focus the tagged tile')
        ui.pointer.key('Tab')
        return wait(ui.app, 'Look focused and in view', lambda: ui.find(
            lambda node: node.get_role() == Atspi.Role.COMBO_BOX and focused(node) and in_view(node)))

    def open_management(count):
        focus_look()
        wait(ui.app, 'sticker count in view with focused Look', lambda: count_visible(count))
        ui.pointer.key('Tab')
        wait(ui.app, 'Tab reaches visible Manage stickers on the active tile', lambda: ui.find(
            lambda node: node.get_name() == manage and focused(node) and in_view(node)))
        wait(ui.app, 'sticker count in view with focused Manage', lambda: count_visible(count))
        ui.pointer.key('space')
        wait(ui.app, 'return to the pending part has keyboard focus', lambda: focused(ui.named(back)))

    def return_to_part(count):
        reveal(lambda node: node.get_name() == back and node.get_role() == Atspi.Role.PUSH_BUTTON,
               'Back to the pending part visible after scrolling')
        ui.click(back)
        wait(ui.app, 'focus restored to visible Manage stickers', lambda: ui.find(
            lambda node: node.get_name() == manage and focused(node) and in_view(node)))
        wait(ui.app, f'visible text {count_text(count)!r} after returning', lambda: count_visible(count))

    focus_look()
    index = len(messages())
    ui.pointer.key('End')  # Stickers is the last available preset for the tagged label.
    ui.pointer.key('Return')
    ui.log(r'what to hide: exposed_breast look stickers')
    request, result = exchange(ui, 'preview.look', index, lambda data: data.get('overrides', {}).get(
        f'item_overrides.{LABEL}.censor_style') == {'type': 'sticker'}
        and any(preview.get('labels') == [LABEL] for preview in data['previews']))
    slot = next(i for i, item in enumerate(request['previews']) if item.get('labels') == [LABEL])
    preview = Path(result['previews'][slot]['path'])
    require(preview.is_relative_to(ROOT / 'media-cache') and preview.is_file(), 'no scratch look preview')
    color = int.from_bytes(bytes(STICKER_RGB), 'big')
    # The native select can still own the key after choosing a preset.
    ui.pointer.key('Escape')
    wait(ui.app, 'tagged sticker color in the displayed look', lambda: color in displayed_colors())
    reveal(lambda node: text_of(node) == count_text(1), 'initial sticker count visible after scrolling')
    open_management(1)
    ui.click('1 label', None)
    tag(ui, LABEL, False)
    since = len(messages())
    return_to_part(0)
    _, fallback = exchange(ui, 'preview.look', since, lambda data: data.get('overrides', {}).get(
        f'item_overrides.{LABEL}.censor_style') == {'type': 'sticker'}
        and any(item.get('labels') == [LABEL] for item in data['previews']))
    require(fallback['previews'][slot]['key'] != result['previews'][slot]['key'],
            'removing the only tag reused the sticker preview')
    wait(ui.app, 'fallback replaced tagged sticker', lambda: (colors := displayed_colors()) and color not in colors)
    open_management(0)
    ui.click('0 labels', None)
    tag(ui, LABEL, True)
    return_to_part(1)
    wait(ui.app, 'restored sticker in the pending look', lambda: color in displayed_colors())
    ui.click(CATALOG['hide.pending.discard'])
    ui.pointer.resize(CATALOG['app.window_title'], original_window.width, original_window.height)
    wait(ui.app, 'original viewport restored', lambda: window.get_extents(Atspi.CoordType.SCREEN).width == original_window.width
         and window.get_extents(Atspi.CoordType.SCREEN).height == original_window.height)


def stickers_flow(ui):
    original = ROOT / 'sticker.png'
    ui.click(CATALOG['nav.stickers'])
    ui.click(CATALOG['stickers.import'])
    ui.choose_path(CATALOG['stickers.import'], original)
    ui.click(CATALOG['stickers.copy'])
    info = ui.wire('stickers.list', lambda data: len(data['stickers']) == 1)['stickers'][0]
    copied = Path(info['path'])
    require(copied.is_relative_to(CATALOG_DB.parent / 'stickers') and copied.read_bytes() == original.read_bytes(),
            'sticker was not copied into the scratch library')

    # The decorative image is omitted from the accessibility tree.
    # Sample the displayed pixels above the card's tag disclosure.
    card = ui.named(info['name'], Atspi.Role.LIST_ITEM).get_extents(Atspi.CoordType.SCREEN)
    tags = ui.named('0 labels').get_extents(Atspi.CoordType.SCREEN)
    region = SimpleNamespace(x=card.x, y=card.y, width=card.width, height=tags.y - card.y)
    require(region.width > 0 and region.height > 0, 'no screen area above the sticker tags')
    color = int.from_bytes(bytes(STICKER_RGB), 'big')
    wait(ui.app, 'imported sticker pixels visible', lambda: color in ui.pointer.picture(region))

    ui.click('0 labels', None)
    tag(ui, LABEL, True)
    tag(ui, 'exposed_vulva', True)
    tag(ui, 'exposed_vulva', False)
    sticker_preview(ui)

    ui.click(CATALOG['nav.stickers'])
    ui.click(CATALOG['stickers.remove'])
    index = len(messages())
    ui.click(CATALOG['stickers.remove'])
    ui.wire('stickers.list', lambda data: not data['stickers'], since=index)
    visible_text(ui, CATALOG['stickers.empty'])
    require(not copied.exists(), 'sticker removal left the managed copy')

    # The engine contracts cover partial migration and labels inferred from
    # 1.x folder names. Follow one local-config migration through the UI.
    local = ROOT / 'local.py'
    config = local.read_bytes()
    index = len(messages())
    ui.click(CATALOG['stickers.migrate.preview'])
    plan = ui.wire('stickers.migrate', since=index)
    require((plan['imported'], len(plan['config']), plan['backup']) == (1, 1, None)
            and not stored_stickers() and local.read_bytes() == config, 'legacy preview wrote changes')
    ui.click(CATALOG['stickers.migrate.apply'])
    report = ui.wire('stickers.migrate', lambda data: data['backup'] is not None, since=index)
    settings_backup = Path(report['backup'])
    require(settings_backup.is_relative_to(ROOT) and settings_backup.read_bytes() == config,
            'legacy settings backup differed from the input')
    migrated = ui.wire('stickers.list', lambda data: len(data['stickers']) == 1, since=index)['stickers'][0]
    migrated_path = Path(migrated['path'])
    require(migrated_path.parent == copied.parent and migrated_path.read_bytes() == legacy_sticker(ROOT).read_bytes(),
            'legacy copy differs from its original')
    require(report['imported'] == 1 and local.read_bytes() != config, 'legacy copy or style update missing')
    visible_text(ui, 'Copied 1, skipped 0 duplicates and updated 1 looks.')
    index = len(messages())
    ui.click(CATALOG['stickers.migrate.preview'])
    repeat = ui.wire('stickers.migrate', since=index)
    require((repeat['imported'], repeat['already'], repeat['config'], repeat['backup']) == (0, 1, [], None),
            'repeat legacy preview predicted a duplicate copy or edit')
    converted = local.read_bytes()
    index = len(messages())
    ui.click(CATALOG['stickers.migrate.apply'])
    again = ui.wire('stickers.migrate', since=index)
    require((again['imported'], again['already'], again['config'], again['backup']) == (0, 1, [], None)
            and len(stored_stickers()) == 1 and local.read_bytes() == converted,
            'repeat legacy apply copied another file or edited settings')
    visible_text(ui, 'Copied 0, skipped 1 duplicates and updated 0 looks.')


def stored_stickers():
    with closing(sqlite3.connect(f'{CATALOG_DB.as_uri()}?mode=ro', uri=True, timeout=5)) as db:
        return db.execute('SELECT hash FROM stickers').fetchall()


def reverse_flow(ui):
    ui.click(CATALOG['nav.what_to_hide'])
    ui.click(CATALOG['hide.mode.reverse'], Atspi.Role.RADIO_BUTTON)

    # The reverse tiles and person switch can be below the viewport.
    # Focus the actual accessible controls and activate them by keyboard.
    app = ui.named(CATALOG['nav.what_to_hide'], Atspi.Role.PUSH_BUTTON)
    while app.get_role() != Atspi.Role.APPLICATION:
        app = app.get_parent()

    def control(name, kind):
        return wait(ui.app, f'reverse control {name!r}', lambda: next((
            node for node in nodes(app) if node.get_name() == name and node.get_role() == kind), None))

    def toggle(label, choice, selected):
        title = CATALOG['hide.tile.choice'].format(label=CATALOG[f'label.{label}.name'],
                                                  choice=CATALOG[f'hide.tile.{choice}'])
        node = control(title, Atspi.Role.CHECK_BOX)
        require(checked(node) != selected and node.grab_focus(), f'could not toggle {title}')
        ui.pointer.key('space')
        wait(ui.app, title, lambda: checked(node) == selected and focused(node))

    toggle('face_masc', 'clear', True)
    toggle(LABEL, 'censor', False)
    toggle(LABEL, 'clear', True)
    toggle(LABEL, 'censor', True)

    def model_state(state, since=0):
        return ui.wire('models.state', lambda data: data['id'] == MODEL_ID and data['state'] == state,
                       since=since, kind='event')

    ui.wire('models.list', lambda data: data['in_use']['person'] == MODEL_ID
            and any(row['id'] == MODEL_ID and row['state'] == 'absent' for row in data['models']))
    switch = CATALOG['hide.person.switch']
    require(control(switch, Atspi.Role.CHECK_BOX).grab_focus(), 'could not focus person windows')
    ui.pointer.key('space')
    require(model_state('failed')['code'] == 'model.download_failed', 'unexpected first-use model failure')
    ui.named(CATALOG['hide.person.retry'])
    partial = CATALOG_DB.parent / 'model' / (MODEL_ID + '.onnx.part')
    require(partial.read_bytes() == MODEL[:len(MODEL) // 2], 'failed download did not retain its prefix')
    index = len(messages())
    ui.click(CATALOG['hide.person.retry'])
    model_state('installed', index)
    ui.wire('models.progress', lambda data: data['id'] == MODEL_ID
            and data['bytes'] == data['total'] == len(MODEL), since=index, kind='event')
    ui.wire('models.list', lambda data: any(row['id'] == MODEL_ID and row['state'] == 'installed'
                                            for row in data['models']), since=index)
    require(checked(ui.named(switch, Atspi.Role.CHECK_BOX)) and not partial.exists(),
            'person switch or installed model state was lost')
    ui.click(CATALOG['hide.pending.apply'])
    ui.wire('config.set', lambda data: data['written'], since=index)
    result = render_job(ui, MOTION)
    engine_log = Path('engine.log').read_text(encoding='utf-8')
    require(re.search(r'reverse: [1-9]\d* person mask\(s\).*male bodies windowed in [1-9]\d* sample', engine_log),
            'render did not use the synthetic person masks to open windows')
    # The Library can hold both the full and reverse result. Open this
    # exact path so another playable render cannot satisfy the assertion.
    open_media(ui, result)


def backup(*args, code=0):
    tool = Path(os.environ['BETASUITE_TEST_REPO']) / 'tools/setup/catalog_backup.py'
    result = subprocess.run([os.environ['PYTHON_BIN'], tool, *args], capture_output=True, text=True, timeout=10)
    require(result.returncode == code, f'catalog tool exited {result.returncode}: {result.stdout}{result.stderr}')
    return result.stdout


def run(binary):
    command = [binary, '--locale', 'en-US', '--log-level', 'trace', '--log-file', str(LOG.resolve())]
    solid_png(ADJACENT, (21, 74, 160), size=(192, 144))
    sources = {path: path.read_bytes() for path in (PHOTO, ADJACENT, MOTION, ROOT / 'sticker.png', legacy_sticker(ROOT))}
    with ExitStack() as stack:
        pointer = Input()
        stack.callback(pointer.close)
        console = stack.enter_context(Path('console.log').open('wb'))
        copy = ROOT / 'backup.sqlite'
        with ExitStack() as session:
            ui, child = app_session(session, command, console, pointer)
            ui.wire('catalog.list')
            photo_flow(ui)
            output, marks = video_flow(ui)
            expected = stored()
            require(len(expected) == 4, 'expected one photo, two full-video and one preview mark')
            backup('backup', '--to', str(copy))
            require(stored(copy) == expected, 'online backup lost feedback')
            refusal = backup('restore', str(copy), '--yes', code=1)
            require('has the catalog open' in refusal and stored() == expected, 'live restore was not refused safely')
            close_session(ui, child)

        CATALOG_DB.rename(ROOT / 'before-restore.sqlite')
        require(not CATALOG_DB.exists(), 'restore must start without the original catalog')
        backup('restore', str(copy), '--yes')
        require(stored() == expected, 'offline restore lost feedback')
        with ExitStack() as session:
            ui, child = app_session(session, command, console, pointer)
            ui.wire('catalog.list')
            require(open_media(ui, output)['records'] == marks, 'player did not reload restored marks')
            for row in marks:
                ui.named(mark_name(row), Atspi.Role.PUSH_BUTTON)
            # Leave the restored result paused before using the same player
            # to open the later reverse render by path.
            ui.click(CATALOG['player.pause'])
            ui.named(CATALOG['player.play'], Atspi.Role.PUSH_BUTTON)
            stickers_flow(ui)
            reverse_flow(ui)
            close_session(ui, child)

    for path, content in sources.items():
        require(path.read_bytes() == content, f'source changed: {path.name}')


if __name__ == '__main__':
    run(sys.argv[1])
