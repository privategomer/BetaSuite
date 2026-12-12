"""Serve the real engine with a synthetic detector and a stop-aware job gate."""

import json
import os
from pathlib import Path
import socket
import sys
import time

# The supervisor runs this entry point from a scratch engine directory.
sys.path.insert(0, os.environ['BETASUITE_TEST_REPO'])


def prevent_network(event, args):
    if (event in ('socket.connect', 'socket.bind')
            and args[0].family in (socket.AF_INET, socket.AF_INET6)):
        raise RuntimeError('the desktop pipeline fixture must stay offline')


class StubDetector:
    """The box fixture from tests/serve_with_stub.py, without its process recorder."""

    def __init__(self, media):
        self.media = media

    def get_session(self):
        return object()

    def raw_boxes_for_img(self, img, size, session, timestamp):
        return self.raw_boxes_for_imgs([img], size, session, [timestamp])

    def raw_boxes_for_imgs(self, imgs, size, session, ts):
        boxes = []
        for img, timestamp in zip(imgs, ts):
            height, width = img.shape[:2]
            boxes.append(dict(x=float(width // (2 if self.media else 4)), y=float(height // 4), w=float(width // 3),
                              h=float(height // 3), class_id='exposed_breast', score=0.95,
                              t=timestamp, size=size))
            if self.media:
                boxes.append(dict(x=float(width // 8), y=float(height // 4), w=float(width // 8),
                                  h=float(height // 4), class_id='face_masc', score=0.95,
                                  t=timestamp, size=size))
        return boxes


def stub_person_model(root):
    import numpy as np

    import betautils_models as models
    import betautils_person as person
    from media_fixture import MODEL, configure_model

    row = configure_model(root, models)
    backend = person.get_segmenter()

    def load_model(*args, **kwargs):
        if Path(models.install_path(row)).read_bytes() != MODEL:
            raise AssertionError('person inference needs the installed fixture')
        return object()

    def predict(imgs, session, times, config):
        people = []
        for img, timestamp in zip(imgs, times):
            height, width = img.shape[:2]
            box = (0, 0, width // 2, height)
            people.append(dict(t=timestamp, x=0, y=0, w=box[2], h=height, score=0.99,
                               mask_box=box, mask=np.full((height, box[2]), 255, dtype=np.uint8)))
        return people

    backend.get_session = load_model
    backend.persons_for_imgs = predict


def main():
    import betaconfig
    import betatv
    import betautils_config
    import betautils_detector
    import betautils_serve
    import betautils_signals

    root = Path(os.environ['HOME'])
    media = os.environ.get('BETASUITE_TEST_MEDIA') == '1'
    if media:
        stub_person_model(root)
    stub = StubDetector(media)
    betautils_detector.get_detector = lambda *args, **kwargs: stub
    betautils_detector.get_picture_sizes = lambda *args, **kwargs: [320]
    for name, value in (
        # Keep full and preview encode identities distinct in the media case,
        # as in the shipped defaults, while using fast presets for both.
        ('video_censor_fps', 5), ('encode_preset', 'superfast' if media else 'ultrafast'),
        ('render_workers', 1), ('render_chunk_seconds', 2),
        ('items_to_censor', ['exposed_breast']), ('move_completed_sources', False),
    ):
        setattr(betaconfig, name, value)
    betautils_config.invalidate_config_caches()

    # Pause/cancel/shutdown still travel through the real stop signal and
    # queue worker. The gate keeps these checks independent of encoder speed.
    process_video = betatv.process_one_video
    entered = 0

    def gated(folder, filename, *args, **kwargs):
        nonlocal entered
        entered += 1
        (root / f'entered-{filename}-{entered}').touch()
        while not (root / f'release-{filename}').exists():
            betautils_signals.check()
            time.sleep(0.02)
        return process_video(folder, filename, *args, **kwargs)

    if not media:
        betatv.process_one_video = gated
    Path(f'child-{os.getppid()}-{os.getpid()}').touch(exist_ok=False)
    return betautils_serve.run(log_path=str(root / 'engine.log'), log_level='trace')


if __name__ == '__main__':
    sys.addaudithook(prevent_network)
    if sys.argv[1] == 'thumbnail':
        from betautils_catalog_thumbs import revealed
        print(json.dumps(revealed(sys.argv[2])))
    elif sys.argv[1:] == ['serve']:
        sys.exit(main())
    else:
        raise SystemExit('expected serve or thumbnail')
