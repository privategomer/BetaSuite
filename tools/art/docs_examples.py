#!/usr/bin/env python3
"""Build the documentation comparisons from bundled art and synthetic detections."""

import argparse
import os
from pathlib import Path
import sys
import tempfile


REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

STYLES = ('flat', 'ink', 'cel', 'angular')
FIGURE = 'figure.male.front.clothed'
LABEL = 'face_masc'
STRENGTHS = (8, 26)


def isolate(root):
    for name in ('BETASUITE_DATA_ROOT', 'BETASUITE_DETECTOR_BACKEND_OVERRIDE',
                 'BETASUITE_DETECTOR_VARIANT_OVERRIDE'):
        os.environ.pop(name, None)
    for kind in ('CONFIG', 'DATA', 'CACHE', 'STATE', 'RUNTIME'):
        path = root / kind.lower()
        path.mkdir()
        os.environ[f'XDG_{kind}_HOME' if kind != 'RUNTIME' else 'XDG_RUNTIME_DIR'] = str(path)
    os.environ['LOCALAPPDATA'] = str(root / 'data')
    for kind in ('CACHE', 'INPUT', 'OUTPUT'):
        path = root / f'preview-{kind.lower()}'
        path.mkdir()
        os.environ[f'BETASUITE_{kind}_DIR'] = str(path)
    os.environ['BETASUITE_LOCAL_CONFIG'] = 'off'


def draw(strength):
    import cv2
    from betautils_serve_preview import preview_look

    result = preview_look(None, {
        'overrides': {
            f'item_overrides.{LABEL}.censor_style': {
                'type': 'pixel', 'pattern': 'square', 'strength': strength,
            },
            'censor_scale_strategy': 'none',
        },
        'previews': [
            {'art': {'style': style, 'item': FIGURE}, 'labels': [LABEL], 'seed': 0}
            for style in STYLES
        ],
    })
    panels = {}
    for style, preview in zip(STYLES, result['previews'], strict=True):
        image = cv2.imread(preview['path'])
        # Draw at the figure's native scale before cropping to keep the on-screen look intact.
        crop = image[57:287, 205:395]
        panels[style] = cv2.resize(crop, (176, 213), interpolation=cv2.INTER_AREA)
    return panels


def write_asset(path, data, logger):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists() or path.read_bytes() != data:
        path.write_bytes(data)
        logger.info('Wrote %s', path)
    else:
        logger.debug('Already current: %s', path)


def write_png(path, image, logger):
    import cv2

    ok, png = cv2.imencode('.png', image)
    if not ok:
        raise ValueError(f'Could not encode {path}')
    write_asset(path, png.tobytes(), logger)


def build_mask_examples(out, logger):
    import cv2
    import numpy as np
    from betautils_serve_preview import preview_look

    entry = {'art': {'style': 'flat', 'item': FIGURE}, 'labels': [LABEL], 'seed': 0}
    style = f'item_overrides.{LABEL}.censor_style'
    shape = f'item_overrides.{LABEL}.censor_shape'
    blur = {'type': 'blur', 'method': 'gaussian', 'strength': 18}
    fixed = {style: blur, shape: 'box', 'censor_scale_strategy': 'none'}

    def render(overrides, request=entry):
        result = preview_look(None, {'overrides': overrides, 'previews': [request]})
        path = result['previews'][0]['path']
        image = cv2.imread(path)
        if image is None:
            raise ValueError(f'Could not read {path}')
        return image

    clean = render(fixed, {**entry, 'labels': []})
    for name, key, before, after in (
        ('blur-strength', style, {**blur, 'strength': 8}, {**blur, 'strength': 35}),
        ('mask-shape', shape, 'box', 'ellipse'),
        ('box-padding', 'default_area_safety', 0.0, 0.4),
        ('frame-dimming', 'reverse.frame_style', {**blur, 'method': 'box', 'dim': 0.0},
         {**blur, 'method': 'box', 'dim': 0.5}),
    ):
        reverse = name == 'frame-dimming'
        request = {**entry, 'mode': 'reverse', 'frame': 'on'} if reverse else entry
        settings = {} if reverse else fixed
        left, right = (render({**settings, key: value}, request) for value in (before, after))
        changed = np.any(left != right, axis=2)
        old_area, new_area = (np.any(image != clean, axis=2) for image in (left, right))
        assert changed.any(), name
        if name == 'frame-dimming':
            assert np.all(right <= left) and changed.sum() > changed.size / 2, name
        elif name == 'box-padding':
            assert np.count_nonzero(new_area & ~old_area) > np.count_nonzero(old_area & ~new_area), name
        elif name == 'mask-shape':
            assert np.count_nonzero(old_area & ~new_area) > np.count_nonzero(new_area & ~old_area), name
        else:
            edge_energy = [np.abs(cv2.Laplacian(image, cv2.CV_32F)).sum() for image in (left, right)]
            assert edge_energy[1] < edge_energy[0], name
            assert cv2.boundingRect(old_area.astype('uint8')) == cv2.boundingRect(new_area.astype('uint8')), name

        crop = np.s_[:, :] if reverse else np.s_[57:287, 205:395]
        size = (132, 220) if reverse else (176, 213)
        panels = [cv2.resize(image[crop], size, interpolation=cv2.INTER_AREA) for image in (left, right)]
        assert not np.array_equal(*panels), name
        gutter = np.full((size[1], 8, 3), 255, dtype=np.uint8)
        write_png(out / 'video' / f'{name}.png', np.hstack((panels[0], gutter, panels[1])), logger)
        logger.info('%s: %d changed pixels before crop and resize', name, changed.sum())


def build(out, logger):
    import cv2
    import numpy as np
    from docs_tracking import build_tracking_examples

    cv2.setNumThreads(1)
    fine, coarse = (draw(strength) for strength in STRENGTHS)
    gutter = np.full((213, 8, 3), 255, dtype=np.uint8)
    for style in STYLES:
        pair = np.hstack((fine[style], gutter, coarse[style]))
        write_png(out / 'pixelation' / f'{style}.png', pair, logger)

    top = np.hstack((fine['flat'], gutter, fine['ink']))
    bottom = np.hstack((fine['cel'], gutter, fine['angular']))
    row_gap = np.full((8, top.shape[1], 3), 255, dtype=np.uint8)
    write_png(out / 'art-styles.png', np.vstack((top, row_gap, bottom)), logger)
    logger.info('Checked four pixelation pairs and the art style comparison')
    build_mask_examples(out, logger)
    for name, svg in build_tracking_examples(logger).items():
        write_asset(out / 'video' / f'{name}.svg', svg.encode('utf-8'), logger)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, default=REPO / 'docs' / 'images')
    parser.add_argument('--log-file', type=Path)
    parser.add_argument('--console-level', default='info',
                        choices=('trace', 'debug', 'info', 'warn', 'error'))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='betasuite-doc-art-') as directory:
        scratch = Path(directory)
        isolate(scratch)
        import betautils_log

        logger = betautils_log.tool_logger(
            'docs_examples', log_path=args.log_file or scratch / 'docs_examples.log',
            file_level='trace', console_level=args.console_level,
        )
        try:
            build(args.out, logger)
        except Exception:
            logger.exception('Could not generate the documentation artwork')
            return 1
        finally:
            betautils_log.close_logger(logger)
    return 0


if __name__ == '__main__':
    sys.exit(main())
