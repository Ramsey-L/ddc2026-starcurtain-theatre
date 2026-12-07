#!/usr/bin/env python3
"""S100P/PC HTTP sender. Preview is offline; motion needs two explicit flags."""
import argparse
import copy
import http.client
import json
import math
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import time
from urllib.parse import urlsplit
import uuid

ROOT = Path(__file__).resolve().parent
TERMINAL = {'succeeded', 'failed', 'cancelled', 'unknown'}
PRESETS = {'RELAXED_SWING', 'RHYTHM', 'RHYTHMIC_SWING', 'TWIST_BUTT', 'ROCKYOU'}


class SubmissionExpired(RuntimeError):
    """The local cue window expired before any HTTP request bytes were sent."""


def load_profile(name):
    if name not in ('theatre',):
        raise ValueError('Unknown profile')
    value = json.loads((ROOT / 'profiles' / (name + '.json')).read_text(encoding='utf-8'))
    if value.get('format') != 'vbot.music-show.v1':
        raise ValueError('Unknown profile format')
    duration = value['music']['duration_s']
    if type(duration) not in (int, float) or not math.isfinite(duration) or not 1 <= duration <= 600:
        raise ValueError('Invalid music duration')
    previous = -1
    for cue in value['cues']:
        at = cue['at_s']
        if type(at) not in (int, float) or not math.isfinite(at) or not 0 <= at < duration or at < previous:
            raise ValueError('Cues must be ordered and inside the music duration')
        previous = at
        request = cue['request']
        if request['version'] != 1 or not 100 <= request['timeout_ms'] <= 120000:
            raise ValueError('Invalid request version or deadline')
        if len(request['nodes']) != 1:
            raise ValueError('A cue contains exactly one bounded dance or speech operation')
        node = request['nodes'][0]
        if node['after'] != [] or not ((node['action'] == 'perform' and node['params'].get('preset') in PRESETS) or (node['action'] == 'speak' and isinstance(node['params'].get('text'), str) and 1 <= len(node['params']['text'].strip()) <= 500)):
            raise ValueError('Unsupported music cue')
    return value


def motion_request(action, request_id, timeout_ms=30000):
    return dict(version=1, request_id=request_id, timeout_ms=timeout_ms, dry_run=False,
                nodes=[dict(id='motion', action=action, params={}, after=[])])


def cue_request(cue, show_id, index):
    value = copy.deepcopy(cue['request'])
    value.update(request_id=f'{show_id}-cue{index}', dry_run=False)
    return value


class Api:
    def __init__(self, base_url, token, timeout=3):
        self.base = urlsplit(base_url)
        if self.base.scheme not in ('http', 'https') or not self.base.hostname:
            raise ValueError('Use http://DOG_IP:9000 or an HTTPS endpoint')
        if self.base.username or self.base.password or self.base.query or self.base.fragment or self.base.path not in ('', '/'):
            raise ValueError('Base URL must contain only scheme, host and port')
        if not 32 <= len(token) <= 128 or not token.isascii() or not all(c.isalnum() or c in '-_' for c in token):
            raise ValueError('Invalid token file; use the dog-side api.token')
        self.token, self.timeout = token, timeout

    def request(self, method, path, body=None, expires_at=None):
        # Direct connections bypass proxy environment variables and never follow redirects.
        cls = http.client.HTTPSConnection if self.base.scheme == 'https' else http.client.HTTPConnection
        options = dict(timeout=self.timeout)
        if cls is http.client.HTTPSConnection:
            options['context'] = ssl.create_default_context()
        connection = cls(self.base.hostname, self.base.port, **options)
        headers = {'Authorization': 'Bearer ' + self.token, 'Accept': 'application/json'}
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False, allow_nan=False).encode('utf-8')
            headers['Content-Type'] = 'application/json; charset=utf-8'
        try:
            if expires_at is not None:
                connection.connect()
                remaining = expires_at - time.monotonic()
                if remaining <= 0:
                    raise SubmissionExpired('Cue expired during connection setup')
                connection.sock.settimeout(min(self.timeout, remaining))
            connection.request(method, path, body=data, headers=headers)
            response = connection.getresponse()
            payload = response.read(1024 * 1024 + 1)
            if len(payload) > 1024 * 1024:
                raise RuntimeError('API response exceeds 1 MiB')
            if response.status not in (200, 202):
                # Avoid copying server response bodies or credentials into a public log.
                raise RuntimeError(f'HTTP {response.status}: {method} {path}')
            return json.loads(payload)
        finally:
            connection.close()

    def get(self, path):
        return self.request('GET', path)

    def post(self, path, body, expires_at=None):
        return self.request('POST', path, body, expires_at)


class Audio:
    def __init__(self, filename, player='auto'):
        self.path = filename.resolve()
        if not self.path.is_file():
            raise FileNotFoundError(self.path)
        if player == 'auto':
            player = 'winsound' if sys.platform == 'win32' else 'aplay' if shutil.which('aplay') else 'ffplay'
        if player not in ('aplay', 'ffplay', 'winsound'):
            raise ValueError('Unknown audio player')
        if player == 'winsound' and sys.platform != 'win32':
            raise RuntimeError('winsound is available on Windows')
        if player != 'winsound' and shutil.which(player) is None:
            raise RuntimeError('Audio player missing: install alsa-utils for aplay, or use ffplay')
        self.player, self.process, self.started = player, None, False

    def start(self):
        if self.player == 'winsound':
            import winsound
            winsound.PlaySound(str(self.path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        else:
            args = ['aplay', '-q', str(self.path)] if self.player == 'aplay' else ['ffplay', '-nodisp', '-autoexit', '-loglevel', 'error', str(self.path)]
            self.process = subprocess.Popen(args, stdin=subprocess.DEVNULL)
        self.started = True
        # This is a launch timestamp, not a hardware-DAC playback callback.
        return time.monotonic()

    def check(self):
        if self.process is not None and self.process.poll() is not None:
            raise RuntimeError(f'Audio player exited early: {self.process.returncode}')

    def stop(self):
        if self.player == 'winsound' and self.started:
            import winsound
            winsound.PlaySound(None, 0)
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)


class Show:
    def __init__(self, api, profile, log, show_id=None):
        self.api, self.profile, self.log = api, profile, log
        self.show_id = show_id or 'music-' + uuid.uuid4().hex[:20]
        self.active = None

    def event(self, name, **fields):
        value = dict(event=name, show_id=self.show_id, wall_time=time.time(), **fields)
        self.log.write(json.dumps(value, ensure_ascii=False) + '\n')
        self.log.flush()
        print(json.dumps(value, ensure_ascii=False), flush=True)

    def cleanup_event(self, name, **fields):
        # Cleanup still proceeds if the disk is full or the parent's stdout pipe closed.
        try:
            self.event(name, **fields)
        except Exception:
            try:
                sys.stderr.write('Cleanup logging unavailable: ' + name + '\n')
            except Exception:
                pass

    def ready(self):
        status = self.api.get('/status')
        robot = status['robot']
        state = robot.get('/locomotion/status', {})
        if state.get('age_ms', 99999) > 1000 or state.get('motion') != 0 or state.get('posture') not in (1, 2):
            raise RuntimeError('Fresh idle standing/lying state required')
        if robot.get('decode_errors') or robot.get('active_goals'):
            raise RuntimeError('Robot reports active goals or decoding errors')
        tasks = self.api.get('/tasks')['tasks']
        if any(t['status'] in ('queued', 'running', 'unknown') for t in tasks):
            raise RuntimeError('Existing task requires completion/review before this show')
        return state

    def preflight(self):
        health = self.api.get('/health')
        if health.get('status') != 'ready' or health.get('version') != 1:
            raise RuntimeError('Command server protocol v1 must be ready')
        catalog = self.api.get('/catalog')
        required = {cue['request']['nodes'][0]['params']['preset'] for cue in self.profile['cues'] if cue['request']['nodes'][0]['action'] == 'perform'}
        if not required <= set(catalog.get('presets', {})):
            raise RuntimeError('Selected presets are missing from dog catalog')
        self.ready()
        self.event('preflight_passed', presets=sorted(required))

    def submit(self, request, expires_at=None):
        if self.active is not None:
            raise RuntimeError('An existing dog task is still active')
        self.event('submitting', request_id=request['request_id'])
        try:
            if expires_at is not None and time.monotonic() >= expires_at:
                raise SubmissionExpired('Cue window expired before submission')
            result = self.api.post('/tasks', request, expires_at=expires_at)
        except SubmissionExpired:
            raise
        except Exception as exc:
            # Never re-submit a possibly accepted operation with a new request ID.
            # Recover the ID through the read-only task list when possible.
            try:
                matches = [t for t in self.api.get('/tasks')['tasks'] if t['request_id'] == request['request_id']]
                if matches:
                    self.active = matches[-1]['task_id']
            except Exception:
                pass
            self.event('submission_outcome_unknown', request_id=request['request_id'], task_id=self.active)
            raise RuntimeError('Submission reply missing; inspect the recorded request ID') from exc
        task_id = result.get('task_id')
        if not isinstance(task_id, str) or len(task_id) != 32 or any(c not in '0123456789abcdef' for c in task_id):
            raise RuntimeError('Invalid task_id returned by server; inspect request ID')
        self.active = task_id
        self.event('accepted', task_id=task_id, request_id=request['request_id'])

    def poll(self, allow_cancel=False):
        if self.active is None:
            return None
        task = self.api.get('/tasks/' + self.active)
        if task['status'] in TERMINAL:
            if task['status'] == 'succeeded' or (allow_cancel and task['status'] == 'cancelled'):
                task_id = self.active
                self.active = None
                self.event('terminal', task_id=task_id, status=task['status'])
                return task
            self.cleanup_event('terminal', task_id=self.active, status=task['status'])
            raise RuntimeError('Dog task requires review: ' + task['status'])
        return task

    def wait(self, timeout, allow_cancel=False):
        deadline = time.monotonic() + timeout
        while self.active is not None:
            self.poll(allow_cancel)
            if self.active is None:
                return
            if time.monotonic() >= deadline:
                raise TimeoutError('Dog task result deadline expired')
            time.sleep(.2)

    def cancel(self):
        if self.active is not None:
            self.cleanup_event('cancelling', task_id=self.active)
            self.api.post('/tasks/' + self.active + '/cancel', {})
            self.wait(8, allow_cancel=True)

    def run(self, audio, duration=None, audio_delay_ms=0, command_lead_ms=0):
        self.preflight()
        duration = duration or self.profile['music']['duration_s']
        try:
            self.submit(motion_request('stand', self.show_id + '-prepare'))
            self.wait(34)
            self.ready()
            started = audio.start() + audio_delay_ms / 1000
            self.event('audio_started', timing_basis='player_launch_plus_configured_delay', duration_s=duration)
            index, next_poll = 0, 0
            cues = self.profile['cues']
            while time.monotonic() < started + duration:
                now = time.monotonic()
                if now >= next_poll:
                    self.poll()
                    next_poll = now + .2
                now = time.monotonic()
                elapsed = now - started
                if elapsed >= duration:
                    break
                # Leave a small tail margin for asynchronous audio-player EOF.
                if elapsed < duration - .4:
                    audio.check()
                while index < len(cues):
                    elapsed = time.monotonic() - started
                    cue = cues[index]
                    if elapsed >= duration or cue['at_s'] >= duration:
                        index = len(cues)
                        break
                    if elapsed < cue['at_s'] - command_lead_ms / 1000:
                        break
                    if self.active is not None:
                        self.event('cue_skipped_busy', cue=index, at_s=cue['at_s'])
                    elif elapsed - cue['at_s'] > 1:
                        self.event('cue_skipped_late', cue=index, at_s=cue['at_s'])
                    else:
                        self.ready()
                        elapsed = time.monotonic() - started
                        if elapsed >= duration or elapsed - cue['at_s'] > 1:
                            self.event('cue_skipped_after_check', cue=index, at_s=cue['at_s'], elapsed_s=elapsed)
                        else:
                            expires_at = min(started + duration, started + cue['at_s'] + 1)
                            try:
                                self.submit(cue_request(cue, self.show_id, index), expires_at=expires_at)
                                self.event('cue_sent', cue=index, at_s=cue['at_s'], submitted_by_s=expires_at - started,
                                           response_received_s=time.monotonic() - started)
                            except SubmissionExpired:
                                self.event('cue_skipped_during_connect', cue=index, at_s=cue['at_s'])
                    index += 1
                time.sleep(.03)
            audio.stop()
            self.cancel()
            self.ready()
            self.submit(motion_request('lie_down', self.show_id + '-finish'))
            self.wait(34)
            self.ready()
            self.event('show_finished')
        except BaseException:
            # Preserve the original failure and independently attempt both cleanups.
            for cleanup_action in (audio.stop, self.cancel):
                try:
                    cleanup_action()
                except BaseException as cleanup:
                    self.cleanup_event('cleanup_requires_review', task_id=self.active, error=type(cleanup).__name__)
            self.cleanup_event('show_interrupted', follow_up='Inspect task records and robot state on site')
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', choices=['theatre'], default='theatre')
    parser.add_argument('--base-url', default='http://192.168.126.2:9000')
    parser.add_argument('--token-file', type=Path)
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--confirm-motion', action='store_true')
    parser.add_argument('--check', action='store_true', help='Read-only HTTP preflight')
    parser.add_argument('--audio-only', action='store_true', help='Play the local music, no HTTP or robot commands')
    parser.add_argument('--audio-player', choices=['auto', 'aplay', 'ffplay', 'winsound'], default='auto')
    parser.add_argument('--duration', type=float, help='Short supervised run; at most the music duration')
    parser.add_argument('--audio-delay-ms', type=float, default=0)
    parser.add_argument('--command-lead-ms', type=float, default=0)
    args = parser.parse_args()
    if sum((args.execute, args.check, args.audio_only)) > 1:
        parser.error('Choose one of execute, check or audio-only')
    profile = load_profile(args.profile)
    for value in (args.audio_delay_ms, args.command_lead_ms):
        if not math.isfinite(value) or not 0 <= value <= 1000:
            parser.error('Timing corrections must be 0..1000 ms')
    duration = args.duration if args.duration is not None else profile['music']['duration_s']
    if not math.isfinite(duration) or not 1 <= duration <= profile['music']['duration_s']:
        parser.error('duration must be within 1 second and the track duration')
    if args.execute and not args.confirm_motion:
        parser.error('Use --execute --confirm-motion after on-site supervision, workspace, single controller and stopping checks')
    if not (args.execute or args.check or args.audio_only):
        print(json.dumps(dict(execute=False, profile=profile), ensure_ascii=False, indent=2))
        return
    audio = None
    if args.audio_only or args.execute:
        audio = Audio(ROOT / profile['music']['file'], args.audio_player)
    if args.audio_only:
        try:
            audio.start()
            time.sleep(duration)
        finally:
            audio.stop()
        return
    if args.token_file is None:
        parser.error('Supply --token-file with the privately transferred api.token')
    token = args.token_file.read_text(encoding='utf-8').strip()
    api = Api(args.base_url, token)
    logs = ROOT / 'logs'
    logs.mkdir(exist_ok=True)
    with (logs / (time.strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex[:8] + '.jsonl')).open('x', encoding='utf-8') as log:
        show = Show(api, profile, log)
        if args.check:
            show.preflight()
        else:
            show.run(audio, duration, args.audio_delay_ms, args.command_lead_ms)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print('Interrupted; inspect the recorded task and robot state.', file=sys.stderr)
        raise SystemExit(130)
    except Exception as error:
        print(type(error).__name__ + ': ' + str(error), file=sys.stderr)
        raise SystemExit(1)
