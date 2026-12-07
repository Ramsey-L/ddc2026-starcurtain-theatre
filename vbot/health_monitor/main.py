"""Preview by default; --execute starts the authenticated device service."""
import argparse
import json
import logging
import os
from pathlib import Path
import secrets
import signal
import threading

from health_monitor.http_server import Server
from health_monitor.model import SPECS, TaskManager


def token_file(directory):
    path = directory / 'api.token'
    if path.is_symlink():
        raise RuntimeError('Token path must be a regular private file')
    if not path.exists():
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as f:
            f.write(secrets.token_urlsafe(32) + '\n')
    token = path.read_text().strip()
    if len(token) < 32 or len(token) > 128 or not token.isascii() or not all(c.isalnum() or c in '-_' for c in token):
        raise RuntimeError('Invalid API token')
    return token


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--execute', action='store_true')
    cli.add_argument('--host', default='0.0.0.0')
    cli.add_argument('--port', type=int, default=9000)
    cli.add_argument('--state-dir', type=Path, default=Path('/userdata/vbot/command-server-state'))
    args = cli.parse_args()
    if not args.execute:
        print(json.dumps({'execute': False, 'host': args.host, 'port': args.port, 'actions': list(SPECS), 'routes': ['GET /health', 'GET /status', 'GET /catalog', 'POST /tasks', 'GET /tasks/{id}', 'POST /tasks/{id}/cancel']}))
        return
    if not 1024 <= args.port <= 65535:
        cli.error('port must be 1024..65535')
    os.umask(0o077)
    args.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s %(message)s')
    from health_monitor.runtime import Robot
    robot = Robot()
    manager = None
    server = None
    try:
        manager = TaskManager(args.state_dir, robot)
        server = Server((args.host, args.port), manager, robot, token_file(args.state_dir))
        def stop(_signum, _frame):
            threading.Thread(target=server.shutdown, daemon=True).start()
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        logging.info('Ready on %s:%d; token file=%s', args.host, args.port, args.state_dir / 'api.token')
        server.serve_forever(poll_interval=.2)
    finally:
        if server:
            server.server_close()
        try:
            if manager:
                manager.close()
        finally:
            robot.close()


if __name__ == '__main__':
    main()
