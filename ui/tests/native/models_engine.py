"""Serve the real Models protocol with a scratch catalog and loopback opener."""

import hashlib
import json
import os
from pathlib import Path
import socket
import sys
import urllib.request

from models_fixture import DOWNLOAD, DOWNLOAD_ID, DOWNLOAD_NAME, IMPORT, IMPORT_ID, IMPORT_NAME, MIRROR, PORT

sys.path.insert(0, os.environ['BETASUITE_TEST_REPO'])


def configure_catalog(root, models):
    # The catalog still goes through the shipped HTTPS and pin validation.
    catalog = json.loads(Path(models.CATALOG_PATH).read_text(encoding='utf-8'))
    catalog['mirrors'] = [MIRROR]
    files = {DOWNLOAD_ID: (DOWNLOAD_NAME, DOWNLOAD), IMPORT_ID: (IMPORT_NAME, IMPORT)}
    for row in catalog['models']:
        row['urls'] = []
        if row['id'] in files:
            filename, content = files[row['id']]
            if row['file'] != filename:
                raise AssertionError(f"unexpected catalog filename for {row['id']}")
            row.update(size=len(content), sha256=hashlib.sha256(content).hexdigest())
    path = root / 'test-models.json'
    path.write_text(json.dumps(catalog), encoding='utf-8')
    models.CATALOG_PATH = str(path)


def main(root):
    loopback = ('127.0.0.1', int((root / PORT).read_text(encoding='ascii')))

    def restrict_network(event, args):
        if event in ('socket.bind', 'socket.connect') and args[0].family in (socket.AF_INET, socket.AF_INET6):
            if event != 'socket.connect' or args[1] != loopback:
                raise RuntimeError('the Models fixture may only connect to its bound loopback mirror')

    sys.addaudithook(restrict_network)
    import betautils_models as models
    import betautils_serve as serve
    import betautils_serve_models as commands

    configure_catalog(root, models)
    commands._hardware = lambda: {'cuda_usable': True, 'gpu': {'name': 'Fixture GPU'}}
    transport = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    install = models.install

    def opener(request, *, timeout):
        if request.full_url != MIRROR + DOWNLOAD_NAME:
            raise AssertionError(f'unexpected fixture request: {request.full_url}')
        # Translate only the checked fixture URL at the existing opener seam.
        url = f'http://{loopback[0]}:{loopback[1]}/{DOWNLOAD_NAME}'
        return transport.open(urllib.request.Request(url, headers=dict(request.header_items())), timeout=timeout)

    def fixture_install(model_id, **kwargs):
        return install(model_id, opener=opener, **kwargs)

    models.install = fixture_install
    Path(f'child-{os.getppid()}-{os.getpid()}').touch(exist_ok=False)
    return serve.run(log_path=str(root / 'engine.log'), log_level='trace')


if __name__ == '__main__':
    if sys.argv[1:] != ['serve']:
        raise SystemExit('expected serve')
    sys.exit(main(Path(os.environ['HOME'])))
