#!/usr/bin/env python3
"""Draw the documentation PNGs from bundled clothed art with preview.look."""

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


def write_png(path, image, logger):
    import cv2

    ok, png = cv2.imencode('.png', image)
    if not ok:
        raise ValueError(f'Could not encode {path}')
    path.parent.mkdir(parents=True, exist_ok=True)
    data = png.tobytes()
    if not path.exists() or path.read_bytes() != data:
        path.write_bytes(data)
        logger.info('Wrote %s', path)
    else:
        logger.debug('Already current: %s', path)


def build(out, logger):
    import cv2
    import numpy as np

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
