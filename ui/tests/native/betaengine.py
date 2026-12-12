"""Only the protocol surface mounted with the player. Run by the real supervisor."""

import os
from pathlib import Path
import sys

import betautils_protocol as wire


def serve():
    if sys.argv[1:] != ['serve']:
        raise RuntimeError('expected the desktop serve command')
    pid = os.getpid()
    replies = {
        'config.get': {'settings': []},
        'config.pending': {'pending': []},
        'feedback.list': {'result': None, 'labels': [], 'records': []},
        'job.list': {'jobs': []},
        'governor.get': {
            'planned': None, 'running': None, 'enabled': True, 'active': False, 'time': 0,
            'worker_cap': None, 'priority': 'normal', 'pace': 0, 'guard': False,
            'override': None, 'throttled': False, 'history': [],
            'reasons': [{'code': 'governor.full', 'params': {}}],
        },
        'catalog.strip': {'ready': False, 'building': False, 'blurred': True},
        'shutdown': {},
    }
    reader = wire.LineReader(sys.stdin.buffer)
    writer = wire.MessageWriter(sys.stdout.buffer)
    while (line := reader.read_line()) is not None:
        command = wire.parse_command(line)
        if command.name == 'hello':
            Path(f'child-{os.getppid()}-{pid}').touch(exist_ok=False)
            data = {
                'engine': {'version': f'stub-{pid}', 'python': '3', 'platform': sys.platform},
                'protocol': wire.choose_version(command.data['protocol']), 'pid': pid,
                'commands': ['hello', *replies], 'events': [],
                'limits': {'max_line_bytes': wire.MAX_LINE_BYTES},
            }
        elif command.name == 'catalog.strip':
            data = dict(replies[command.name], path=command.data['path'])
        else:
            data = replies[command.name]
        writer.send(wire.ok_result(command.id, command.name, data))
        if command.name == 'config.get' and 'app_icon' in command.data.get('paths', []):
            Path(f'ready-{pid}').touch()
        if command.name == 'shutdown':
            return


if __name__ == '__main__':
    serve()
