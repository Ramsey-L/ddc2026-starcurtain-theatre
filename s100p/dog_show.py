#!/usr/bin/env python3
"""S100P 上的 VBOT 脱口秀。默认只输出离线预览。"""

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import shlex
import signal
import struct
import subprocess
import sys
import tempfile
import time
import uuid
import wave


DOG = "vbot@192.168.3.14"
DOG_PASSWORD = ""
DEFAULT_AUDIO = Path("/root/dog_show_audio/show.wav")
ALSA_DIRECTORY = Path("/proc/asound")
PLAYBACK_DEVICE = "plughw:CARD=MCP01,DEV=0"
ORIGINAL_SECONDS = 120
ACTION_SECONDS = 100
PCM_RELEASE_TIMEOUT = 4
MAX_LATE_CUE_SECONDS = 0.4
WAV_OPEN_LENGTHS = {0, 0x7FFFFFFF, 0xFFFFFFFF}
WAV_WRAPPED_LENGTH_MIN = 0xFFFF0000
ACTIVE = {"queued", "running"}
TERMINAL = {"succeeded", "failed", "cancelled", "unknown"}


@dataclass(frozen=True)
class Cue:
    budget: str
    lead: str
    speech: str
    # 每项依次是俯仰角、左右转角（度）和动作时长（毫秒）。
    head: tuple = ()
    # 每项依次是屏幕表情编号和时长（毫秒）。
    face: tuple = ()
    light: bool = False
    # 完整身体预设和最迟结束的原稿秒数。预设自带头部和屏幕表现。
    body: tuple[str, int] | None = None


CUES = (
    Cue("00–04", "", "大家好，我是付航。", body=("WAVE", 16)),
    Cue("04–13", "十多年了，所有人都说我是个只会", "原地踏步的铁疙瘩、是个废物，",
        ((8, 0, 1400),), ((58, 2600),)),
    Cue("13–20", "他们看不起我这身拼装的零件，说我是一只", "低级的‘赛博串串’。",
        ((8, -12, 1000),), ((28, 2300),)),
    Cue("20–24", "", "嘿！那又怎么样？", body=("LOOKLEFT", 34)),
    Cue("24–30", "你觉得我这造型帅，", "就是我给你的福利；",
        ((5, 0, 300), (0, 0, 350)), ((27, 1300),)),
    Cue("30–35", "你觉得我长得丑，", "就是我给你的惩罚！",
        ((0, 12, 750),), ((71, 1700),)),
    Cue("35–45", "怎么着？这年头连机器狗都得端着架子当贵族吗？我告诉你：如果高级动物必须高级，那我",
        "宁愿当一只电子马猴！吱吱吱——！", body=("TWIST_BUTT", 51)),
    Cue("45–51", "", "别跟我提什么听话乖巧、当人类的忠犬！",
        ((0, -9, 300), (0, 9, 300), (0, 0, 350)), ((43, 1400),)),
    Cue("51–61", "我早就看透了，舔狗最大的错误，就是以为陪伴可以改变一切，",
        "舔狗永远读不了女神的剧本！", body=("SAYNO", 65)),
    Cue("61–69", "今天谁要是敢嫌弃我电量低、不理我——", "嘿嘿，你杀青了，在我的程序里杀青了！",
        ((0, 8, 500), (0, 0, 350)), ((27, 1300),)),
    Cue("69–73", "在我的剧本里，", "我才是主角！", ((-5, 0, 450),), ((71, 1800),)),
    Cue("73–80", "来！主板，现在所有人都说你是废物，", "请问现在应该是什么情绪？！",
        ((-2, 10, 550), (0, 0, 450)), ((59, 2200),)),
    Cue("80–86", "", "我说——PASSION！！", body=("CHEER_L", 96)),
    Cue("86–91", "", "人生就是要充满PASSION！！",
        ((3, 0, 300), (-3, 0, 350)), ((70, 2200),)),
    Cue("91–96", "嗨起来！鼓掌！尖叫！", "把电池给我烧干！！PASSION！！",
        face=((81, 2400),), light=True),
    Cue("96–99", "", "……呼。", face=((0, 380), (73, 1400))),
    Cue("99–112", "其实我想说的是，不管你的出身、学历、家庭背景，也不管你是碳基生物还是硅基代码，",
        "只要你敢勇敢地做自己，就总有人会爱你。", body=("SAYYES", 111)),
    Cue("112–120", "外面的世界再累，记得早点回家，", "我在家里等你。",
        ((5, 0, 1000),), ((74, 2600),)),
)


def make_plan(pitch_sign, yaw_sign):
    plan = []
    for index, cue in enumerate(CUES, 1):
        for is_lead, speech in ((True, cue.lead), (False, cue.speech)):
            if not speech:
                continue
            name = f"{index:02d}" + ("-lead" if is_lead else "")
            nodes = []
            item = dict(clip=name, budget=cue.budget, text=speech, nodes=nodes)
            if not is_lead and cue.body:
                preset, end = cue.body
                nodes.append(dict(id="body", action="perform", after=[], params=dict(preset=preset)))
                item["body_end"] = end
            elif not is_lead:
                for step, (pitch, yaw, duration) in enumerate(cue.head):
                    nodes.append(dict(id=f"head{step}", action="head_move", after=[f"head{step-1}"] if step else [],
                                      params=dict(pitch_rad=round(math.radians(pitch * pitch_sign), 4),
                                                  yaw_rad=round(math.radians(yaw * yaw_sign), 4),
                                                  duration_ms=duration)))
                for step, (emotion, duration) in enumerate(cue.face):
                    nodes.append(dict(id=f"face{step}", action="emotion", after=[f"face{step-1}"] if step else [],
                                      params=dict(emotion_id=emotion, duration_ms=duration)))
                if cue.light:
                    nodes.append(dict(id="light", action="light", after=[],
                                      params=dict(mode="BREATHING", red=180, green=55, blue=12,
                                                  brightness=95, duration_ms=2400)))
            plan.append(item)
    return plan


def action_timeline(plan):
    scale = ACTION_SECONDS / ORIGINAL_SECONDS
    timeline = []
    for item in plan:
        if not item["nodes"]:
            continue
        start, end = (int(value) for value in item["budget"].split("–"))
        nodes = []
        for node in item["nodes"]:
            params = node["params"].copy()
            if "duration_ms" in params:
                params["duration_ms"] = round(params["duration_ms"] * scale)
            nodes.append(dict(node, params=params))
        timeline.append(dict(item, start=start * scale, end=item.get("body_end", end) * scale, nodes=nodes))
    return timeline


def decode_wav_clip(audio):
    """读取 PCM 音频，兼容流式 WAV 把长度留待填充的情况。"""
    if len(audio) < 12 or audio[:4] != b"RIFF" or audio[8:12] != b"WAVE":
        raise ValueError("响应不是 RIFF/WAV 音频。")
    riff_size, = struct.unpack_from("<I", audio, 4)
    # 云端音频有大小上限。部分流式 WAV 用接近 4 GiB 的值占据长度字段。
    open_riff = riff_size in WAV_OPEN_LENGTHS or riff_size >= WAV_WRAPPED_LENGTH_MIN
    limit = len(audio) if open_riff else 8 + riff_size
    if not 12 <= limit <= len(audio):
        raise ValueError(f"WAV 容器长度不符，头声明 {limit} 字节，实际收到 {len(audio)} 字节。")

    position = 12
    while position + 8 <= limit:
        tag, size = struct.unpack_from("<4sI", audio, position)
        start = position + 8
        if tag == b"data":
            if size in (0x7FFFFFFF, 0xFFFFFFFF) or (
                open_riff and (size == 0 or size >= WAV_WRAPPED_LENGTH_MIN)
            ):
                size = limit - start
            if not 0 < size <= limit - start:
                raise ValueError(f"WAV 音频为空或截断，data 长度 {size} 字节，可用 {limit - start} 字节。")
            # 略过音频后面的附加块，按本段实际长度重写两个 WAV 长度字段。
            header = bytearray(audio[:start])
            struct.pack_into("<I", header, 4, start + size - 8)
            struct.pack_into("<I", header, position + 4, size)
            with wave.open(BytesIO(header + audio[start:start + size]), "rb") as clip:
                audio_format = clip.getnchannels(), clip.getsampwidth(), clip.getframerate()
                frames = clip.readframes(clip.getnframes())
            if len(frames) != size:
                raise ValueError(f"WAV 音频数据未对齐完整采样帧，data 长度 {size} 字节。")
            return audio_format, frames
        if start + size > limit:
            raise ValueError(f"WAV 附加块 {tag!r} 长度超出实际文件。")
        position = start + size + (size & 1)
    raise ValueError("WAV 中找不到音频数据块。")


def prepare_audio(text, directory):
    from tts_say import fetch_api_audio

    api_url = os.environ.get("TTS_API_URL", "").strip()
    if not api_url:
        raise ValueError("预合成需要先设置 TTS_API_URL、TTS_API_MODEL、TTS_API_VOICE 和接口密钥。")
    if not text.strip():
        raise ValueError("口播文本为空。")
    audio = fetch_api_audio(api_url, text, long_form=True)
    (channels, width, rate), frames = decode_wav_clip(audio)
    directory.mkdir(parents=True, exist_ok=True)
    track = directory / "show.wav"
    with tempfile.TemporaryDirectory(dir=directory) as temp:
        pending = Path(temp) / track.name
        with wave.open(str(pending), "wb") as wav:
            wav.setnchannels(channels)
            wav.setsampwidth(width)
            wav.setframerate(rate)
            wav.writeframes(frames)
        os.replace(pending, track)
    duration = len(frames) / (channels * width * rate)
    print(f"音轨已准备好：{track}，长 {duration:.1f} 秒。", flush=True)


def find_audio_file(directory):
    track = directory / "show.wav"
    legacy = directory / "show.json"
    if not track.is_file() and legacy.is_file():
        name = json.loads(legacy.read_text(encoding="utf-8"))["track"]
        if not re.fullmatch(r"show-[a-f0-9]{32}\.wav", name):
            raise ValueError("旧版音轨文件名无效。")
        track = directory / name
    return track


def audio_duration(path):
    with wave.open(str(path), "rb") as wav:
        if not wav.getnframes():
            raise ValueError(f"音轨为空：{path}")
        return wav.getnframes() / wav.getframerate()


# 在 SSH 会话内请求狗自己的 9000 端口。访问令牌留在狗上。
REMOTE_REQUEST = """import http.client, json, pathlib, sys
req = json.load(sys.stdin)
token = pathlib.Path('/userdata/vbot/command-server-state/api.token').read_text().strip()
headers = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}
body = None if req['body'] is None else json.dumps(req['body']).encode()
with_conn = http.client.HTTPConnection('127.0.0.1', 9000, timeout=4)
try:
    with_conn.request(req['method'], req['path'], body=body, headers=headers)
    reply = with_conn.getresponse()
    raw = reply.read(2 * 1024 * 1024 + 1)
    if len(raw) > 2 * 1024 * 1024:
        sys.exit('狗端 HTTP 响应超过 2 MiB')
    print(json.dumps([reply.status, json.loads(raw) if reply.status in (200, 202) else None]))
finally:
    with_conn.close()
"""

@contextmanager
def dog_connection():
    with tempfile.TemporaryDirectory(prefix="dog-show-", dir="/tmp") as folder:
        socket_args = ["ssh", "-S", str(Path(folder) / "ssh")]
        askpass = Path(folder) / "askpass"
        password = os.environ.get("VBOT_SSH_PASSWORD") or DOG_PASSWORD
        askpass.write_text("#!/bin/sh\nprintf '%s\\n' \"$VBOT_SSH_PASSWORD\"\n", encoding="utf-8")
        askpass.chmod(0o700)
        try:
            print(f"自动连接 {DOG}。", flush=True)
            subprocess.run(
                socket_args + ["-fNM", "-o", "ConnectTimeout=6", "-o", "ServerAliveInterval=10",
                               "-o", "ServerAliveCountMax=3", "-o", "ControlPersist=no",
                               "-o", "StrictHostKeyChecking=accept-new",
                               "-o", "BatchMode=no", "-o", "NumberOfPasswordPrompts=1", DOG],
                env=dict(os.environ, SSH_ASKPASS=str(askpass), SSH_ASKPASS_REQUIRE="force",
                         VBOT_SSH_PASSWORD=password),
                stdin=subprocess.DEVNULL, check=True, timeout=25,
            )
            askpass.unlink()
            yield DogApi(socket_args)
        finally:
            try:
                subprocess.run(socket_args + ["-O", "exit", DOG], timeout=4,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (OSError, subprocess.TimeoutExpired):
                pass


class DogApi:
    def __init__(self, socket_args):
        self.socket_args = socket_args

    def remote_json(self, command, payload, label, timeout):
        result = subprocess.run(
            self.socket_args + ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5", DOG,
                                command],
            input=json.dumps(payload), text=True, encoding="utf-8", capture_output=True, timeout=timeout,
        )
        if result.returncode:
            raise RuntimeError(f"狗端请求失败：{label}，{result.stderr.strip()[-350:]}")
        return json.loads(result.stdout)

    def request(self, method, path, body=None):
        code, value = self.remote_json(
            "python3 -c " + shlex.quote(REMOTE_REQUEST),
            dict(method=method, path=path, body=body), f"{method} {path}", 8,
        )
        if code not in (200, 202):
            raise RuntimeError(f"狗端 HTTP {code}：{method} {path}")
        return value

    def preflight(self, plan):
        health = self.request("GET", "/health")
        if health.get("status") != "ready" or health.get("version") != 1:
            raise RuntimeError("狗端动作服务尚未就绪，需使用协议 v1")
        catalog = self.request("GET", "/catalog")
        actions = catalog.get("actions")
        if isinstance(actions, dict):
            needed = {"wake", "stand"} | {node["action"] for item in plan for node in item["nodes"]}
            if needed - actions.keys():
                raise RuntimeError(f"狗端动作接口缺少：{', '.join(sorted(needed - actions.keys()))}")
        presets = {node["params"]["preset"] for item in plan for node in item["nodes"]
                   if node["action"] == "perform"}
        missing = presets.difference(catalog.get("presets") or {})
        if missing:
            raise RuntimeError(f"狗端目录缺少身体动作预设：{', '.join(sorted(missing))}")
        self.require_idle()
        if any(t["status"] in ACTIVE | {"unknown"} for t in self.request("GET", "/tasks")["tasks"]):
            raise RuntimeError("有正在执行、排队或结果待核查的任务")

    def require_idle(self, *, standing=False):
        robot = self.request("GET", "/status")["robot"]
        state = robot.get("/locomotion/status", {})
        if robot.get("active_goals") or robot.get("decode_errors"):
            raise RuntimeError("狗端报告仍有动作运行或状态解析异常")
        fresh = state.get("age_ms", 99999) <= 1000
        if fresh and state.get("motion") != 0:
            raise RuntimeError("机器狗仍在运动，请等它静止后再开演")
        if standing and (not fresh or state.get("posture") != 1):
            raise RuntimeError("站起指令完成后，仍未读到机器狗静止站立的最新状态")

    def prepare_action(self, action, show_id, timeout_ms):
        item = {"clip": f"prepare-{action}",
                "nodes": [{"id": action, "action": action, "params": {}, "after": []}]}
        with self.cue(item, show_id, timeout_ms) as play:
            play()

    def wait(self, task_id, seconds, check_speech=None):
        deadline = time.monotonic() + seconds
        while True:
            if check_speech is not None:
                check_speech()
            task = self.request("GET", "/tasks/" + task_id)
            if task["status"] in TERMINAL:
                return task["status"]
            if time.monotonic() >= deadline:
                raise TimeoutError(f"任务 {task_id} 等待超时")
            time.sleep(0.25)

    @contextmanager
    def cue(self, item, show_id, timeout_ms):
        request_id = f"{show_id}-{item['clip']}"
        task_id, submitted = None, False

        def play(check_speech=None):
            nonlocal task_id, submitted
            if check_speech is not None:
                check_speech()
            submitted = True
            task = self.request("POST", "/tasks",
                                dict(version=1, request_id=request_id, timeout_ms=timeout_ms,
                                     dry_run=False, nodes=item["nodes"]))
            task_id = task["task_id"]
            if not isinstance(task_id, str) or not re.fullmatch("[0-9a-f]{32}", task_id):
                task_id = None
                raise RuntimeError("受理返回的任务编号无效")
            print(f"  狗端任务：{task_id}", flush=True)
            status = self.wait(task_id, timeout_ms / 1000 + 2, check_speech)
            if status != "succeeded":
                raise RuntimeError(f"提示 {item['clip']} 的狗端任务结果：{status}")

        try:
            yield play
        except (Exception, KeyboardInterrupt):
            if not submitted:
                raise
            try:
                # 请求超时后先按原编号查询。避免重复投递导致同一句执行两次。
                if task_id is None:
                    matches = [task for task in self.request("GET", "/tasks")["tasks"]
                               if task.get("request_id") == request_id]
                    if not matches:
                        raise RuntimeError("动作是否受理尚未确认")
                    task_id = matches[-1]["task_id"]
                if not isinstance(task_id, str) or not re.fullmatch("[0-9a-f]{32}", task_id):
                    raise RuntimeError("无有效任务编号")
                status = self.request("GET", "/tasks/" + task_id)["status"]
                if status in ACTIVE:
                    self.request("POST", f"/tasks/{task_id}/cancel", {})
                    status = self.wait(task_id, 8)
                if status == "unknown":
                    raise RuntimeError("动作终态未知")
                print(f"  狗端任务 {task_id}：{status}", file=sys.stderr)
            except (Exception, KeyboardInterrupt) as error:
                print(f"请核查机器狗状态（请求 {request_id}）：{error}", file=sys.stderr)
            raise


def resolve_playback_status(explicit_path):
    if explicit_path is not None:
        if explicit_path.is_file():
            return explicit_path
        raise RuntimeError(f"找不到声卡播放状态文件 {explicit_path}")

    alias = ALSA_DIRECTORY / "MCP01/pcm0p/sub0/status"
    if alias.is_file():
        return alias.resolve()
    for card_id in sorted(ALSA_DIRECTORY.glob("card[0-9]*/id")):
        try:
            is_mcp01 = card_id.read_text().strip() == "MCP01"
        except FileNotFoundError:
            continue  # 枚举期间设备可能被拔掉
        status = card_id.parent / "pcm0p/sub0/status"
        if is_mcp01 and status.is_file():
            return status
    raise RuntimeError("找不到 MCP01 的播放状态文件。请检查 USB 连接，并用 aplay -l 查看声卡。")


def read_playback_status(pcm_status):
    try:
        return pcm_status.read_text()
    except FileNotFoundError as error:
        raise RuntimeError(f"声卡播放状态文件已消失，请检查 USB 连接：{pcm_status}") from error


def wait_for_playback_release(pcm_status, timeout=0):
    deadline = time.monotonic() + timeout
    while True:
        status = read_playback_status(pcm_status)
        if status.strip() == "closed":
            return
        if time.monotonic() >= deadline:
            break
        time.sleep(0.05)

    details = [str(pcm_status)]
    state = re.search(r"^state:[ \t]*(\S+)", status, re.MULTILINE)
    if state:
        details.append(f"状态 {state.group(1)}")
    owner = re.search(r"^owner_pid[ \t]*:[ \t]*(\d+)", status, re.MULTILINE)
    if owner:
        pid = owner.group(1)
        try:
            name = Path(f"/proc/{pid}/comm").read_text().strip()
        except OSError:
            name = ""
        details.append(f"占用进程 PID {pid} {name}".rstrip())
    hardware = re.search(r"/card(\d+)/pcm(\d+)p/", str(pcm_status.resolve()))
    if hardware:
        card, device = hardware.groups()
        details.append(f"用 fuser -v /dev/snd/pcmC{card}D{device}p 确认")
    raise RuntimeError("本地播放设备仍在使用：" + "；".join(details))


@contextmanager
def play_track(path, pcm_status, duration):
    wait_for_playback_release(pcm_status)
    player = subprocess.Popen(
        ["aplay", "-q", "-D", PLAYBACK_DEVICE, str(path.resolve())],
        stdin=subprocess.DEVNULL, start_new_session=True,
    )
    launched = time.monotonic()

    def check():
        code = player.poll()
        if code is not None and code != 0:
            raise RuntimeError(f"本地音轨播放失败，aplay 退出码 {code}。")
        if code is None and time.monotonic() > launched + duration + 10:
            raise TimeoutError("等待本地音轨播完超时。")
        return code is None

    def stop():
        if player.poll() is None:
            player.terminate()
            try:
                player.wait(timeout=1)
            except subprocess.TimeoutExpired:
                player.kill()
                player.wait()

    try:
        while check():
            if re.search(r"^state:\s+(RUNNING|DRAINING)\b", read_playback_status(pcm_status), re.MULTILINE):
                break
            if time.monotonic() > launched + 5:
                raise TimeoutError("本地音轨未在 5 秒内开始播放。")
            time.sleep(0.02)
        else:
            raise RuntimeError("播放器已退出，未观察到音箱开播。")
        yield check, stop
        while check():
            time.sleep(0.05)
        wait_for_playback_release(pcm_status, PCM_RELEASE_TIMEOUT)
    finally:
        stop()


def run_actions(api, timeline, show_id, check_audio=None, stop_audio=None):
    started = time.monotonic()

    def wait_until(offset):
        while True:
            if check_audio is not None:
                check_audio()
            remaining = started + offset - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.05, remaining))

    print(f"动作时间线开始，计划 {ACTION_SECONDS} 秒。", flush=True)
    for item in timeline:
        wait_until(item["start"])
        elapsed = time.monotonic() - started
        remaining_ms = int((item["end"] - elapsed) * 1000)
        if elapsed - item["start"] > MAX_LATE_CUE_SECONDS or remaining_ms < 100:
            print(f"{item['clip']} | 已错过动作提示，跳过。", flush=True)
            continue
        print(f"{item['start']:6.2f}s | {item['clip']} | {item['text']}", flush=True)
        if "body_end" in item:
            print(f"  身体动作：{item['nodes'][0]['params']['preset']}", flush=True)
        with api.cue(item, show_id, remaining_ms) as play:
            try:
                play(check_audio)
            except (Exception, KeyboardInterrupt):
                if stop_audio is not None:
                    stop_audio()
                raise
    wait_until(ACTION_SECONDS)
    print("动作时间线结束。", flush=True)


def execute(timeline, playback_status, audio_path):
    import fcntl

    if audio_path is not None:
        duration = audio_duration(audio_path)
        playback_status = resolve_playback_status(playback_status)
        print(f"使用音轨 {audio_path}，长 {duration:.1f} 秒。", flush=True)
    lock = Path("/root/s100p_integration/show.lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    show_id = "dogshow-" + uuid.uuid4().hex
    with lock.open("a") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError("S100P 已有演出正在运行") from error
        if audio_path is not None:
            wait_for_playback_release(playback_status)
        with dog_connection() as api:
            api.preflight(timeline)
            print("开场准备：退出机器狗低功耗模式。", flush=True)
            api.prepare_action("wake", show_id, 30000)
            print("开场准备：让机器狗站稳。", flush=True)
            api.prepare_action("stand", show_id, 40000)
            api.require_idle(standing=True)
            print("机器狗已静止站立，开始演出。", flush=True)
            if audio_path is None:
                run_actions(api, timeline, show_id)
            else:
                with play_track(audio_path, playback_status, duration) as (check, stop):
                    run_actions(api, timeline, show_id, check, stop)
    print("演出结束。", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--execute", action="store_true", help="经 SSH 执行动作时间线")
    modes.add_argument("--prepare-audio", type=Path, metavar="目录", help="一次请求合成整稿，保存为目录下的 show.wav")
    modes.add_argument("--play-audio", type=Path, metavar="WAV", help="仅播放指定音轨")
    audio_modes = parser.add_mutually_exclusive_group()
    audio_modes.add_argument("--actions-only", action="store_true", help="仅执行动作，音频可另外启动")
    audio_modes.add_argument("--audio-file", type=Path, metavar="WAV", help="执行时播放这个文件")
    audio_modes.add_argument("--audio-dir", type=Path, help="执行时读取目录中的音轨")
    parser.add_argument("--text-file", type=Path, help="预合成时读取这份 UTF-8 台词")
    parser.add_argument("--vision-was", choices=("on", "off"),
                        help="兼容旧命令，演出沿用机器狗原有的视觉互动设置")
    parser.add_argument("--pcm-status", type=Path, help="覆盖 MCP01 默认选择，填实际音箱的 ALSA 播放状态文件")
    parser.add_argument("--pitch-sign", type=int, choices=(-1, 1), default=1, help="俯仰不符时取反")
    parser.add_argument("--yaw-sign", type=int, choices=(-1, 1), default=1, help="左右不符时取反")
    args = parser.parse_args()

    if (args.actions_only or args.audio_file or args.audio_dir or args.vision_was) and not args.execute:
        parser.error("--actions-only、--audio-file、--audio-dir 和 --vision-was 仅与 --execute 一起使用")
    if args.text_file is not None and args.prepare_audio is None:
        parser.error("--text-file 仅与 --prepare-audio 一起使用")

    plan = make_plan(args.pitch_sign, args.yaw_sign)
    timeline = action_timeline(plan)
    if not args.execute and args.prepare_audio is None and args.play_audio is None:
        print(json.dumps(dict(audio=str(DEFAULT_AUDIO), duration_s=ACTION_SECONDS, items=timeline),
                         indent=2, ensure_ascii=False))
        return 0
    try:
        if args.prepare_audio is not None:
            text = (args.text_file.read_text(encoding="utf-8-sig").strip() if args.text_file
                    else "".join(item["text"] for item in plan))
            prepare_audio(text, args.prepare_audio)
        elif args.play_audio is not None:
            duration = audio_duration(args.play_audio)
            with play_track(args.play_audio, resolve_playback_status(args.pcm_status), duration):
                pass
        else:
            if args.actions_only:
                audio_path = None
            elif args.audio_dir is not None:
                audio_path = find_audio_file(args.audio_dir)
            else:
                audio_path = args.audio_file or DEFAULT_AUDIO

            def terminate(_signum, _frame):
                raise KeyboardInterrupt

            signal.signal(signal.SIGTERM, terminate)
            execute(timeline, args.pcm_status, audio_path)
    except KeyboardInterrupt:
        print("演出已中断。", file=sys.stderr)
        return 130
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, EOFError, subprocess.SubprocessError, wave.Error) as error:
        print(f"演出停止：{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
