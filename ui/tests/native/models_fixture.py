"""Pinned dummy bytes shared by the native Models driver and its engine."""

from pathlib import Path

from media_fixture import MODEL, MODEL_ID

DOWNLOAD_ID = 'nudenet-640m'
DOWNLOAD_NAME = 'v3.4-640m.onnx'
DOWNLOAD = bytes((index * 7 + 3) % 251 for index in range(4096))
# A non-round offset catches code that restarts or rounds the retained count.
SPLIT = 1367
IMPORT_ID = 'nudenet-320n'
IMPORT_NAME = 'v3.4-320n.onnx'
IMPORT = b'\x08\x01' + bytes(range(251))
FIRST_RUN = {IMPORT_ID: (IMPORT_NAME, IMPORT), MODEL_ID: ('rf-detr-seg-nano.onnx', MODEL)}
PORT = Path('model-mirror-port')
MIRROR = 'https://models.invalid/'
