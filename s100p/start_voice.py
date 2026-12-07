#!/usr/bin/env python3
import argparse
import fcntl
import json
import os
import shlex
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

SDK = "/root/llm_sdk/D-Robotics_LLM_S100_1.0.0_SDK"
RUNTIME = SDK + "/oellm_runtime"
CONFIG = RUNTIME + "/config/Qwen2.5_1.5B_Instruct_config"
BRIDGES = "/root/ros_timer"
VOICE_LOCK_NAME = "start_voice.lock"
SHOW_LOCK_NAME = "launch_show.lock"
SHOW_PATH = Path("/root/launch_show.py")
SHOW_REQUEST_EXIT = 75


class ShowHandoff(Exception):
    def __init__(self, launch=False):
        self.launch = launch


server = f"""
sh {RUNTIME}/set_performance_mode.sh
export LIBXLM_PATH={RUNTIME}/lib/libxlm.so
export LD_LIBRARY_PATH={RUNTIME}/lib:${{LD_LIBRARY_PATH:-}}
cd {RUNTIME}/example/oellm_run
exec python3 oellm_server/openai_server.py --model-type 7 --hbm-path /root/Qwen2.5_1.5B_Instruct_1024.hbm --tokenizer-dir {CONFIG}/ --template-path {CONFIG}/Qwen2.5_1.5B_Instruct.jinja --bpu-core -1 --host 0.0.0.0 --port 8000 --model-id oellm-local
"""

jobs = [
    ("asr", "exec ros2 launch sensevoice_ros2 sensevoice_ros2.launch.py micphone_name:=plughw:1,0 asr_pub_topic_name:=/llamacpp_prompt"),
    ("asr_to_llm", f"exec python3 {BRIDGES}/asr_to_llm_bridge.py"),
    ("tts", "export GLOG_minloglevel=1\nexec ros2 run hobot_tts hobot_tts --ros-args -p playback_device:=plughw:1,0"),
    ("llm_to_tts", f"exec python3 {BRIDGES}/llm_to_tts_bridge.py"),
    ("first_timer", f"exec python3 {BRIDGES}/llm_first_timer.py"),
    ("qwen", server),
    ("http_bridge", f"exec python3 {BRIDGES}/llm_http_bridge.py"),
]


def voice_jobs(elvaface):
    if not elvaface:
        return jobs
    directory = Path(__file__).resolve().parent
    bridge = directory / "llm_to_elvaface_bridge.py"
    for path in (bridge, directory / "dou_host.py"):
        if not path.is_file():
            raise RuntimeError(f"找不到豆老师语音程序所需文件：{path}")
    commands = dict(jobs)
    return [
        ("qwen", commands["qwen"]),
        ("elvaface", f"exec python3 {shlex.quote(str(bridge))} --host"),
        ("first_timer", commands["first_timer"]),
        ("asr", commands["asr"]),
    ]


def main():
    parser = argparse.ArgumentParser(description="启动 S100P 语音问答")
    parser.add_argument("--elvaface", action="store_true", help="启动豆老师，并由 ElvaFace 播报")
    args = parser.parse_args()
    log_root = Path.home() / "voice_logs"
    log_root.mkdir(exist_ok=True)
    with (log_root / VOICE_LOCK_NAME).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("已有语音流程或表演正在运行。", file=sys.stderr)
            return 1
        try:
            with socket.create_connection(("127.0.0.1", 8000), timeout=1):
                print("8000 端口已有服务。请先停止旧版启动器或旧服务。", file=sys.stderr)
                return 1
        except ConnectionRefusedError:
            code = run(args.elvaface)
        except OSError as error:
            print(f"无法确认 8000 端口状态：{error}", file=sys.stderr)
            return 1
    if code != SHOW_REQUEST_EXIT:
        return code
    try:
        os.execv(sys.executable, [sys.executable, "-u", str(SHOW_PATH)])
    except OSError as error:
        print(f"无法启动 {SHOW_PATH}：{error}", file=sys.stderr)
        return 1


def check_children(children, logs):
    # 手动启动表演时，启动器持有这把锁，等待语音流程退出。
    with (logs.parent / SHOW_LOCK_NAME).open("a") as request:
        try:
            fcntl.flock(request, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ShowHandoff() from None
    for name, child in children:
        code = child.poll()
        if name == "elvaface" and code == SHOW_REQUEST_EXIT:
            raise ShowHandoff(launch=True)
        if code is not None:
            raise RuntimeError(f"{name} 已退出（{code}），请查看 {logs}/{name}.log")


def qwen_ready():
    try:
        with build_opener(ProxyHandler({})).open(
            "http://127.0.0.1:8000/v1/models", timeout=1
        ) as response:
            return any(item.get("id") == "oellm-local" for item in json.load(response)["data"])
    except (URLError, OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def run(elvaface=False):
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    try:
        commands = voice_jobs(elvaface)
        if elvaface:
            env.update(ASR_TOPIC="/llamacpp_prompt", RAG_PROMPT_TOPIC="/prompt_text",
                       XLM_RESPONSE_TOPIC="/llm_text_raw")
    except (OSError, RuntimeError) as error:
        print(error, file=sys.stderr)
        return 1

    logs = Path.home() / "voice_logs" / f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
    logs.mkdir(parents=True)
    print("Logs:", logs, flush=True)
    children = []
    stopping = False
    launch_show = False

    def stop(signum, frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    ready_file = logs / "elvaface.ready"
    try:
        for name, command in commands:
            if stopping:
                break
            check_children(children, logs)
            child_env = env
            if name == "elvaface":
                child_env = dict(env, ELVAFACE_READY_FILE=str(ready_file))
            elif elvaface:
                # 访问令牌只交给使用它的进程。
                child_env = {key: value for key, value in env.items() if key != "ELVAFACE_TOKEN"}
            if name in {"http_bridge", "elvaface"}:
                print(f"等待 Qwen 返回模型 oellm-local，再启动 {name}。", flush=True)
                deadline = time.monotonic() + 120
                while not stopping:
                    check_children(children, logs)
                    if qwen_ready():
                        break
                    if time.monotonic() >= deadline:
                        raise RuntimeError(f"Qwen 120 秒内未就绪，请查看 {logs}/qwen.log")
                    time.sleep(0.25)
                if stopping:
                    break
                check_children(children, logs)
            with (logs / (name + ".log")).open("w") as out:
                child = subprocess.Popen(
                    ["bash", "-c", "source /opt/tros/humble/setup.bash || exit 1\nset -e\n" + command],
                    stdout=out, stderr=subprocess.STDOUT, start_new_session=True,
                    env=child_env)
            children.append((name, child))
            print(f"{name}: PID {child.pid}", flush=True)
            if name == "elvaface":
                deadline = time.monotonic() + 25
                while not stopping and not ready_file.is_file():
                    check_children(children, logs)
                    if time.monotonic() >= deadline:
                        raise RuntimeError(f"等待 ElvaFace 就绪超时，请查看 {logs}/elvaface.log")
                    time.sleep(0.25)
        if elvaface and not stopping:
            print("豆老师的 Qwen 和 ElvaFace 已就绪，识别程序已启动。", flush=True)
        while not stopping:
            check_children(children, logs)
            time.sleep(0.25)
    except ShowHandoff as request:
        launch_show = request.launch
        print("正在停止语音问答，为开场播报和表演释放音箱。", flush=True)
    except (OSError, RuntimeError) as error:
        print(error, file=sys.stderr)
        return 1
    finally:
        for sig, grace in [(signal.SIGINT, 3), (signal.SIGTERM, 2), (signal.SIGKILL, 0)]:
            remaining = False
            for _, child in children:
                child.poll()
                try:
                    os.killpg(child.pid, sig)
                    remaining = True
                except ProcessLookupError:
                    pass
            if not remaining:
                break
            time.sleep(grace)
        for _, child in children:
            child.wait()
    return SHOW_REQUEST_EXIT if launch_show and not stopping else 0


if __name__ == "__main__":
    sys.exit(main())
