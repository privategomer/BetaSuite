"""Compare real tracker output from fixed detections and draw editable SVGs."""

from textwrap import dedent
from unittest.mock import patch


LOOK = [
    {'type': 'blur', 'method': 'gaussian', 'strength': 20, 'weight': 50},
    {'type': 'pixel', 'pattern': 'square', 'strength': 14, 'weight': 50},
]


def track(samples, *, cut=None, label='face_masc', **changes):
    import betautils_track as tracker
    from tests.test_track_pipeline import censorable_box

    settings = {
        'position_smoothing': 1.0, 'size_smoothing': 1.0,
        'interpolation_enabled': False, 'interpolation_max_gap': 0.5,
        'track_max_gap': 0.5, 'match_distance_multiplier': 1.0,
        'time_safety': 0.05, 'width_area_safety': 0.0, 'height_area_safety': 0.0,
        'min_track_hits': 1, 'style_min_dwell_seconds': 0.0,
        'paired_style': False, 'paired_style_max_distance': 1.5, 'censor_style': LOOK,
        **changes,
    }
    boxes = [censorable_box(label, t, x=x, w=w, time_safety=0.05, style=LOOK)
             for t, x, w in samples]
    with patch.object(tracker.bu_detector, 'get_item_overrides', return_value=settings), tracker.seeded_styles(1):
        return tracker.smooth_boxes(boxes, sample_fps=10, shot_cut_times=cut)


def svg(title, height, elements):
    return dedent(f'''\
        <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 {height}" width="600" height="{height}"
             role="img" aria-labelledby="title" font-family="sans-serif" font-size="15" fill="#193644">
          <title id="title">{title}</title>
          <rect x="0.5" y="0.5" width="599" height="{height - 1}" rx="10" fill="#f3f7f8" stroke="#b4c8cf"/>
        ''') + ''.join(f'  {line}\n' for line in elements) + '</svg>\n'


def gap_example(logger):
    samples = [(1.0, 100, 50), (1.3, 115, 50)]
    off, off_stats = track(samples)
    on, on_stats = track(samples, interpolation_enabled=True)
    cut, cut_stats = track(samples, interpolation_enabled=True, cut=[1.15])
    assert (off_stats['tracks'], off_stats['interpolated']) == (1, 0)
    assert (on_stats['tracks'], on_stats['interpolated']) == (1, 2)
    assert (cut_stats['tracks'], cut_stats['interpolated']) == (2, 0)
    inserted = [(round(box['t'], 2), box['x']) for box in on if box.get('interpolated')]
    assert inserted == [(1.1, 105), (1.2, 110)]
    logger.info('Gap off / on / cut: 0 / 2 / 0 fills, 1 / 1 / 2 tracks. Added (seconds, x): %s', inserted)

    elements = []
    for x, time in enumerate((1.0, 1.1, 1.2, 1.3)):
        elements.append(f'<text x="{235 + 100*x}" y="28" text-anchor="middle">{time:.1f} s</text>')
    for y, label, boxes in ((56, 'Off', off), (100, 'On', on), (144, 'On + shot cut', cut)):
        elements.append(f'<text x="20" y="{y + 5}">{label}</text>')
        elements.append(f'<path d="M235 {y}H535" stroke="#b4c8cf"/>')
        for box in boxes:
            x = 235 + round((box['t'] - 1.0) * 1000)
            fill = '#f3f7f8' if box.get('interpolated') else '#15736d'
            elements.append(f'<circle cx="{x}" cy="{y}" r="8" fill="{fill}" stroke="#15736d" stroke-width="3"/>')
    elements += [
        '<path d="M385 130v29" stroke="#a44330" stroke-width="3" stroke-dasharray="5 3"/>',
        '<text x="385" y="180" text-anchor="middle">Cut at 1.15 s</text>',
    ]
    return svg('Gap filling with and without a shot cut', 196, elements)


def pairs_example(logger):
    samples = [(1.0, 100, 50), (1.0, 165, 50)]
    off, off_stats = track(samples, label='exposed_breast')
    on, on_stats = track(samples, label='exposed_breast', paired_style=True)
    assert off_stats['tracks'] == on_stats['tracks'] == 2
    assert [(box['x'], box['w']) for box in off] == [(box['x'], box['w']) for box in on] == [(100, 50), (165, 50)]
    picks = [[box['censor_style']['type'] for box in boxes] for boxes in (off, on)]
    assert picks == [['blur', 'pixel'], ['blur', 'blur']]
    assert on[0]['censor_style'] == on[1]['censor_style']
    logger.info('Matching pairs, seed 1, two tracks 65 px apart: off %s, on %s', *picks)

    elements = [
        '<text x="235" y="28" text-anchor="middle">Track A</text>',
        '<text x="435" y="28" text-anchor="middle">Track B</text>',
    ]
    for y, label, styles in ((49, 'Off', picks[0]), (99, 'On', picks[1])):
        elements.append(f'<text x="20" y="{y + 24}">{label}</text>')
        for x, style in zip((170, 370), styles, strict=True):
            fill, name = ('#15736d', 'Blur') if style == 'blur' else ('#745029', 'Pixelation')
            elements.append(f'<rect x="{x}" y="{y}" width="130" height="36" rx="6" fill="{fill}"/>')
            elements.append(f'<text x="{x + 65}" y="{y + 24}" text-anchor="middle" fill="white">{name}</text>')
    return svg('Look choices by track with Matching pairs off and on', 152, elements)


def smoothing_example(logger):
    elements = []
    for y, name, values, setting, target, fixed, low, high in (
        (30, 'Horizontal position', [100, 112, 104, 116, 141], 'position_smoothing', 0.35, False, 95, 145),
        (158, 'Box width', [42, 54, 40, 56, 42], 'size_smoothing', 0.3, True, 38, 60),
    ):
        samples = [(round(1 + i / 10, 1), (121 - value // 2 if fixed else value), (value if fixed else 50))
                   for i, value in enumerate(values)]
        before, _ = track(samples)
        after, _ = track(samples, **{setting: target})
        field = 'w' if fixed else 'x'
        original = [box[field] for box in before]
        smoothed = [box[field] for box in after]
        assert original == values
        assert smoothed == ([42, 45, 43, 46, 44] if fixed else [100, 104, 104, 108, 119])
        if not fixed:
            assert all(box['w'] == 50 for box in after)
        logger.info('%s (px), 1.0 versus %s: %s versus %s', name, target, original, smoothed)

        elements.append(f'<text x="20" y="{y}">{name} (px)</text>')
        for tick in (low, high):
            grid_y = y + (87 if tick == low else 20)
            elements.append(f'<path d="M100 {grid_y}H540" stroke="#b4c8cf"/>')
            elements.append(f'<text x="87" y="{grid_y + 5}" text-anchor="end">{tick}</text>')
        for series, color, dash, caption, label_x in (
            (original, '#42576f', 'stroke-dasharray="6 4"', '1.0', 345),
            (smoothed, '#15736d', '', str(target), 458),
        ):
            points = ' '.join(f'{100 + 110*i},{y + 87 - 67*(value-low)/(high-low):.1f}'
                              for i, value in enumerate(series))
            elements.extend((
                f'<polyline points="{points}" fill="none" stroke="{color}" stroke-width="3" {dash}/>',
                f'<path d="M{label_x} {y - 5}h30" stroke="{color}" stroke-width="3" {dash}/>',
                f'<text x="{label_x + 38}" y="{y}">{caption}</text>',
            ))
    for i in range(5):
        elements.append(f'<text x="{100 + 110*i}" y="270" text-anchor="middle">{1 + i/10:.1f} s</text>')
    return svg('Position and size smoothing with one control changed at a time', 286, elements)


def build_tracking_examples(logger):
    return {'short-gaps': gap_example(logger), 'matching-pairs': pairs_example(logger),
            'smoothing': smoothing_example(logger)}
