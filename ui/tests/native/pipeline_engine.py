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

    def get_session(self):
        return object()

    def raw_boxes_for_imgs(self, imgs, size, session, ts):
        boxes = []
        for img, timestamp in zip(imgs, ts):
            height, width = img.shape[:2]
            boxes.append(dict(x=float(width // 4), y=float(height // 4), w=float(width // 3),
                              h=float(height // 3), class_id='exposed_breast', score=0.95,
                              t=timestamp, size=size))
        return boxes


def main():
    import betaconfig
    import betatv
    import betautils_config
    import betautils_detector
    import betautils_serve
    import betautils_signals

    stub = StubDetector()
    betautils_detector.get_detector = lambda *args, **kwargs: stub
    betautils_detector.get_picture_sizes = lambda *args, **kwargs: [320]
    for name, value in (
        ('video_censor_fps', 5), ('encode_preset', 'ultrafast'),
        ('render_workers', 1), ('render_chunk_seconds', 2),
        ('items_to_censor', ['exposed_breast']), ('move_completed_sources', False),
    ):
        setattr(betaconfig, name, value)
    betautils_config.invalidate_config_caches()

    # Pause/cancel/shutdown still travel through the real stop signal and
    # queue worker. The gate keeps these checks independent of encoder speed.
    process_video = betatv.process_one_video
    root = Path(os.environ['HOME'])
    entered = 0

    def gated(folder, filename, *args, **kwargs):
        nonlocal entered
        entered += 1
        (root / f'entered-{filename}-{entered}').touch()
        while not (root / f'release-{filename}').exists():
            betautils_signals.check()
            time.sleep(0.02)
        return process_video(folder, filename, *args, **kwargs)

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
