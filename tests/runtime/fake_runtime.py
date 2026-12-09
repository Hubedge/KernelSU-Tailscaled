#!/usr/bin/env python3
import json
import os
import select
import signal
import socket
import sys
import time
from pathlib import Path

root = Path(os.environ['FIXTURE_ROOT'])
name = Path(sys.argv[0]).name
args = sys.argv[1:]

def option(prefix):
    return next(item.split('=', 1)[1] for item in args if item.startswith(prefix + '='))

def serve(sock):
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    while True:
        time.sleep(0.1)

if name == 'tailscaled':
    (root / 'daemon-environment.json').write_text(json.dumps({
        'bind': os.environ.get('TS_FORCE_LINUX_BIND_TO_DEVICE'),
    }))
    with (root / 'starts').open('a') as stream:
        stream.write(str(time.monotonic()) + '\n')
    if (root / 'memory-only-prefs').exists():
        prefs = json.loads((root / 'prefs.json').read_text())
        prefs['NetfilterMode'] = 2
        (root / 'prefs.json').write_text(json.dumps(prefs))
    with (root / 'daemon-modes').open('a') as stream:
        prefs = json.loads((root / 'prefs.json').read_text())
        stream.write(json.dumps({'tun': option('--tun'), 'netfilter': prefs.get('NetfilterMode', 2)}) + '\n')
    if (root / 'daemon-fail').exists():
        sys.exit(1)
    sock = socket.socket(socket.AF_UNIX)
    sock.bind(option('--socket'))
    sock.listen()
    Path(option('--state')).touch()
    serve(sock)
elif name == 'hev-socks5-tunnel':
    with (root / 'tunnel-starts').open('a') as stream:
        stream.write(str(time.monotonic()) + '\n')
    serve(None)
elif name == 'tailscale':
    if 'version' in args:
        print('1.102.3')
    elif 'web' in args:
        sock = socket.socket()
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        host, port = option('--listen').split(':')
        sock.bind((host, int(port)))
        sock.listen()
        serve(sock)
    elif 'watch-ipn' in args:
        # Match the pinned CLI's pretty JSON framing and block on events.
        # The daemon connection becomes readable when its process exits.
        daemon = socket.socket(socket.AF_UNIX)
        daemon.connect(option('--socket'))
        events = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        path = root / 'notify.sock'
        path.unlink(missing_ok=True)
        events.bind(str(path))
        with (root / 'notify-starts').open('a') as stream:
            stream.write(str(os.getpid()) + '\n')
        print(json.dumps({'State': 6}, indent='\t'), flush=True)
        try:
            while True:
                ready, _, _ = select.select([daemon, events], [], [])
                if daemon in ready:
                    break
                if events in ready:
                    event = json.loads(events.recv(65536))
                    print(json.dumps(event, indent='\t'), flush=True)
        finally:
            path.unlink(missing_ok=True)
    elif 'status' in args:
        if (root / 'trace-queries').exists():
            with (root / 'status-calls').open('a') as stream:
                stream.write(' '.join(args) + '\n')
        if (root / 'cli-hang').exists():
            time.sleep(20)
        print((root / 'status.json').read_text())
    elif 'prefs' in args:
        print((root / 'prefs.json').read_text())
    elif 'set' in args:
        with (root / 'sets').open('a') as stream:
            stream.write(json.dumps(args) + '\n')
        modes = [arg.split('=', 1)[1] for arg in args if arg.startswith('--netfilter-mode=')]
        if modes:
            active = json.loads((root / 'daemon-modes').read_text().splitlines()[-1])
            if (root / 'netfilter-set-fail').exists() or ((root / 'netfilter-final-fail').exists() and active['tun'] != 'userspace-networking'):
                sys.exit(1)
            if not (root / 'netfilter-set-ignored').exists():
                prefs = json.loads((root / 'prefs.json').read_text())
                prefs['NetfilterMode'] = {'off': 0, 'on': 2}[modes[0]]
                (root / 'prefs.json').write_text(json.dumps(prefs))
    else:
        sys.exit(2)
elif name == 'ip':
    with (root / 'ip-calls').open('a') as stream:
        stream.write(' '.join(args) + '\n')
    if 'link' in args:
        sys.exit(0 if (root / 'link').exists() else 1)
    if 'address' in args or 'addr' in args:
        print((root / 'addresses').read_text())
    elif 'route' in args:
        if 'mark' in args and (root / 'marked-route-fail').exists():
            print('RTNETLINK answers: Network is unreachable', file=sys.stderr)
            sys.exit(2)
        print((root / 'routes').read_text())
elif name == 'nc':
    try:
        with socket.create_connection((args[-2], int(args[-1])), timeout=0.2):
            pass
    except OSError:
        sys.exit(1)
elif name == 'settings':
    print((root / 'device-name').read_text() if (root / 'device-name').exists() else 'Fixture Phone')
elif name == 'getprop':
    if args == ['ro.build.version.sdk']:
        print('36' if (root / 'android-runtime').exists() else '')
    else:
        print('fixture-product')
