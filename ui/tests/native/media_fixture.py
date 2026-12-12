"""Synthetic PNGs and a controlled remote response for the media desktop case."""

import hashlib
import io
import json
import struct
import zlib

STICKER_RGB = (13, 239, 171)
PHOTO_SOURCE_RGB = (36, 119, 211)
PHOTO_BAR_RGB = (239, 61, 111)
PREVIEW_OFFSET = 2
MODEL = b'\x08\x01' + bytes(range(256)) * 4
MODEL_ID = 'rf-detr-seg-nano'


def solid_png(path, rgb, size=(32, 32)):
    def chunk(kind, payload):
        return (struct.pack('>I', len(payload)) + kind + payload
                + struct.pack('>I', zlib.crc32(kind + payload)))

    width, height = size
    pixels = (b'\0' + bytes(rgb) * width) * height
    path.write_bytes(b'\x89PNG\r\n\x1a\n'
                     + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
                     + chunk(b'IDAT', zlib.compress(pixels)) + chunk(b'IEND', b''))


def legacy_sticker(root):
    return root / 'data/betasuite/data/stickers/legacy/legacy.png'


def prepare(root):
    solid_png(root / 'input/still.png', PHOTO_SOURCE_RGB, size=(192, 144))
    solid_png(root / 'sticker.png', STICKER_RGB)
    legacy = legacy_sticker(root)
    legacy.parent.mkdir(parents=True)
    solid_png(legacy, (199, 45, 91))
    overrides = {
        'exposed_breast': {'censor_style': {'type': 'bar', 'shape': 'box', 'color': list(PHOTO_BAR_RGB)}},
        'exposed_vulva': {'censor_style': {'type': 'sticker', 'dir': str(legacy.parent)}},
    }
    (root / 'local.py').write_text(
        f'preview_start_seconds = {PREVIEW_OFFSET}\n'
        'preview_encode_preset = "ultrafast"\n'
        f'item_overrides = {overrides!r}\n',
        encoding='utf-8',
    )


def configure_model(root, models):
    # The installer still checks the hash, keeps the partial file and resumes
    # by byte range. Only the hosted metadata and response bytes are synthetic.
    with open(models.CATALOG_PATH, encoding='utf-8') as source:
        catalog = json.load(source)
    row = next(row for row in catalog['models'] if row['id'] == MODEL_ID)
    row.update(size=len(MODEL), sha256=hashlib.sha256(MODEL).hexdigest(), urls=[])
    catalog['mirrors'] = ['https://models.invalid/']
    path = root / 'test-models.json'
    path.write_text(json.dumps(catalog), encoding='utf-8')
    models.CATALOG_PATH = str(path)
    install = models.install
    split = len(MODEL) // 2

    def opener(request, *, timeout):
        if request.full_url != catalog['mirrors'][0] + row['file']:
            raise AssertionError(f'unexpected model request: {request.full_url}')
        byte_range = request.get_header('Range')
        if byte_range is None:
            response = io.BytesIO(MODEL[:split])
            response.status = 200
            response.headers = {}
        else:
            if byte_range != f'bytes={split}-':
                raise AssertionError(f'unexpected model range: {byte_range}')
            response = io.BytesIO(MODEL[split:])
            response.status = 206
            response.headers = {'Content-Range': f'bytes {split}-{len(MODEL) - 1}/{len(MODEL)}'}
        return response

    def offline_install(model_id, **kwargs):
        return install(model_id, opener=opener, **kwargs)

    models.install = offline_install
    return row
