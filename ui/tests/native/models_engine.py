"""Serve the real Models protocol with a scratch catalog and loopback opener."""

import hashlib
import json
import os
from pathlib import Path
import socket
import sys
import urllib.request

from models_fixture import DOWNLOAD, DOWNLOAD_ID, DOWNLOAD_NAME, FIRST_RUN, IMPORT, IMPORT_ID, IMPORT_NAME, MIRROR, PORT

sys.path.insert(0, os.environ['BETASUITE_TEST_REPO'])


def configure_catalog(root, models, files):
    # The catalog still goes through the shipped HTTPS and pin validation.
    catalog = json.loads(Path(models.CATALOG_PATH).read_text(encoding='utf-8'))
    catalog['mirrors'] = [MIRROR]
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

    if 'BETASUITE_TEST_PYTHON' in os.environ:
        configure_catalog(root, models, FIRST_RUN)
        commands._hardware = lambda: {'cuda_usable': False, 'gpu': None}
        allowed = {MIRROR + name: name for name, _ in FIRST_RUN.values()}
    else:
        configure_catalog(root, models, {DOWNLOAD_ID: (DOWNLOAD_NAME, DOWNLOAD), IMPORT_ID: (IMPORT_NAME, IMPORT)})
        commands._hardware = lambda: {'cuda_usable': True, 'gpu': {'name': 'Fixture GPU'}}
        allowed = {MIRROR + DOWNLOAD_NAME: DOWNLOAD_NAME}
    transport = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    install = models.install

    def opener(request, *, timeout):
        if request.full_url not in allowed:
            raise AssertionError(f'unexpected fixture request: {request.full_url}')
        # Translate only the checked fixture URL at the existing opener seam.
        url = f'http://{loopback[0]}:{loopback[1]}/{allowed[request.full_url]}'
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
