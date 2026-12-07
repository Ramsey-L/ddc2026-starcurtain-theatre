#!/usr/bin/env python3
"""S100P 单次播报。只在确认音箱播放后报告成功。"""

from http.client import IncompleteRead
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

ROS_SETUP = "/opt/tros/humble/setup.bash"
PLAYBACK_DEVICE = "plughw:CARD=MCP01,DEV=0"
ALSA = Path("/proc/asound")
TTS_TOPIC = "/tts_text"
TTS_START_TIMEOUT = 60.0
API_MAX_AUDIO_BYTES = 16 * 1024 * 1024


def enter_ros_environment():
    if os.environ.get("TTS_ROS_ENV_READY") != "1":
        command = 'source "$1" && export TTS_ROS_ENV_READY=1 && exec python3 -u "$2"'
        os.execvp("bash", ["bash", "-c", command, "tts", ROS_SETUP, str(Path(__file__).resolve())])


def playback_status_path():
    alias = ALSA / "MCP01/pcm0p/sub0/status"
    if alias.is_file():
        return alias.resolve()
    for card_id in sorted(ALSA.glob("card[0-9]*/id")):
        status = card_id.parent / "pcm0p/sub0/status"
        if status.is_file() and card_id.read_text().strip() == "MCP01":
            return status
    raise RuntimeError("找不到 MCP01 的播放设备，请运行 aplay -l 检查。")


def read_alsa_state(path):
    try:
        status = path.read_text().strip()
    except FileNotFoundError as error:
        raise RuntimeError(f"播放设备已断开：{path}") from error
    if status == "closed":
        return "CLOSED"
    for line in status.splitlines():
        key, separator, value = line.partition(":")
        if separator and key.strip() == "state":
            return value.strip().upper()
    return ""


def read_text():
    text = input("请输入需要播报的内容：").strip()
    if not text:
        raise ValueError("输入为空。")
    return text


def require_available_playback():
    status_path = playback_status_path()
    if read_alsa_state(status_path) != "CLOSED":
        raise RuntimeError(f"MCP01 播放设备正在使用：{status_path}")
    return status_path


def fetch_api_audio(url, text, *, long_form=False):
    model = os.environ.get("TTS_API_MODEL", "").strip()
    voice = os.environ.get("TTS_API_VOICE", "").strip()
    if not model or not voice:
        raise ValueError("请设置 TTS_API_MODEL 和 TTS_API_VOICE。")

    headers = {"Content-Type": "application/json", "Accept": "audio/wav"}
    api_key = os.environ.get("TTS_API_KEY", "").strip()
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    payload = {
        "model": model, "voice": voice, "input": text, "response_format": "wav",
    }
    if urlsplit(url).hostname == "api.siliconflow.cn":
        payload["stream"] = long_form
        if long_form and model == "fnlp/MOSS-TTSD-v0.5":
            payload["max_tokens"] = 8192
    max_audio_bytes = 32 * 1024 * 1024 if long_form else API_MAX_AUDIO_BYTES
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = Request(url, data=body, headers=headers, method="POST")
    print(f"正在请求外部语音合成模型 {model}……", flush=True)
    try:
        with urlopen(request, timeout=120 if long_form else 20) as response:
            length = response.headers.get("Content-Length", "")
            audio = response.read(max_audio_bytes + 1)
            if (not response.headers.get("Transfer-Encoding") and length.isdecimal()
                    and len(audio) <= max_audio_bytes and len(audio) != int(length)):
                raise RuntimeError(f"语音接口响应在传输中截断，应收 {length} 字节，实际 {len(audio)} 字节。")
    except HTTPError as error:
        error.close()
        raise RuntimeError(f"语音合成接口返回 HTTP {error.code}。请检查接口地址、模型和账户配置。") from error
    except (URLError, TimeoutError) as error:
        raise RuntimeError(f"无法从语音合成接口获取音频：{error}") from error
    except IncompleteRead as error:
        raise RuntimeError("语音接口响应在传输中截断，请重试。") from error
    if len(audio) > max_audio_bytes:
        raise RuntimeError(f"语音合成接口返回的音频超过 {max_audio_bytes // (1024 * 1024)} MiB。")
    if len(audio) <= 12 or audio[:4] != b"RIFF" or audio[8:12] != b"WAVE":
        raise RuntimeError("语音合成接口未返回 WAV 音频，请检查接口是否支持 response_format=wav。")
    return audio


def play_api_speech(url):
    try:
        text = read_text()
        require_available_playback()
        audio = fetch_api_audio(url, text)
        # 合成期间没有占用声卡，播放前再确认一次。
        require_available_playback()
        print("正在通过 MCP01 播放外部接口返回的音频……", flush=True)
        subprocess.run(
            ["aplay", "-q", "-D", PLAYBACK_DEVICE, "-t", "wav"],
            input=audio, timeout=60, check=True,
        )
        print("本次播报完成。")
        return 0
    except KeyboardInterrupt:
        print("\n播报已中断。", file=sys.stderr)
        return 130
    except (OSError, RuntimeError, ValueError, EOFError, subprocess.SubprocessError) as error:
        print(f"\n运行失败：{error}", file=sys.stderr)
        return 1


def stop_tts_process_group(process):
    """结束本次启动的 TTS 进程组，包含 ros2 run 启动的子程序。"""
    for sig, seconds in ((signal.SIGINT, 3), (signal.SIGTERM, 2), (signal.SIGKILL, 1)):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            break
        try:
            process.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            continue


def wait_for_playback_end(node, tts_process, text, rclpy, status_path):
    start = time.monotonic()
    start_deadline = start + 20
    end_deadline = start + max(60, len(text) * .5 + 20)
    saw_playing = False
    idle_since = None

    print("等待音频播放完成……")
    while time.monotonic() < end_deadline:
        if tts_process.poll() is not None:
            raise RuntimeError(f"hobot_tts 在播报完成前退出，状态码 {tts_process.returncode}。")
        rclpy.spin_once(node, timeout_sec=0.02)
        state = read_alsa_state(status_path)
        now = time.monotonic()
        if state == "DISCONNECTED":
            raise RuntimeError("MCP01 在播报期间断开。")
        if state in ("RUNNING", "DRAINING"):
            saw_playing = True
            idle_since = None
        elif saw_playing:
            if idle_since is None:
                idle_since = now
            elif now - idle_since >= 0.5:
                print("已检测到 ALSA 播放结束。")
                return
        elif now >= start_deadline:
            raise TimeoutError("20 秒内未确认 MCP01 开播，请查看上方 hobot_tts 日志。")
    raise TimeoutError("等待 MCP01 播放结束超时。")


def main():
    api_url = os.environ.get("TTS_API_URL", "").strip()
    if api_url:
        return play_api_speech(api_url)

    enter_ros_environment()

    import rclpy
    from rclpy.node import Node
    from std_msgs.msg import String

    process = node = None
    status_path = None
    result = 0

    def terminate(_signum, _frame):
        raise KeyboardInterrupt

    try:
        text = read_text()
        status_path = require_available_playback()

        rclpy.init()
        signal.signal(signal.SIGTERM, terminate)
        # 本次只向自己的 hobot_tts 发布，避免旧实例也收到这句台词。
        topic = f"/one_shot_tts_{os.getpid()}/tts_text"
        node = Node(f"one_shot_tts_publisher_{os.getpid()}")
        publisher = node.create_publisher(String, topic, 10)

        print(f"正在启动 hobot_tts，输出设备 {PLAYBACK_DEVICE}……")
        process = subprocess.Popen(
            ["ros2", "run", "hobot_tts", "hobot_tts", "--ros-args",
             "-p", f"playback_device:={PLAYBACK_DEVICE}", "-r", f"{TTS_TOPIC}:={topic}"],
            start_new_session=True, env=dict(os.environ, GLOG_minloglevel="1"),
        )
        deadline = time.monotonic() + TTS_START_TIMEOUT
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(f"hobot_tts 启动失败，状态码 {process.returncode}。")
            rclpy.spin_once(node, timeout_sec=0.1)
            if publisher.get_subscription_count() > 0:
                break
        else:
            raise TimeoutError(f"等待本轮 hobot_tts 就绪超时（{TTS_START_TIMEOUT:.0f} 秒）。")

        publisher.publish(String(data=text))
        print(f"已发送至 {topic}：{text}")
        wait_for_playback_end(node, process, text, rclpy, status_path)
        print("本次播报完成。")
    except KeyboardInterrupt:
        print("\n播报已中断。", file=sys.stderr)
        result = 130
    except (OSError, RuntimeError, ValueError, EOFError) as error:
        print(f"\n运行失败：{error}", file=sys.stderr)
        result = 1
    finally:
        if process is not None:
            print("正在关闭 hobot_tts，并释放音频设备……")
            stop_tts_process_group(process)
            try:
                release_deadline = time.monotonic() + 1.5
                while read_alsa_state(status_path) != "CLOSED":
                    if time.monotonic() >= release_deadline:
                        raise RuntimeError(f"本轮播报已停止，播放设备仍在使用：{status_path}")
                    time.sleep(0.05)
                print("音频设备已释放，可以由其他程序使用。")
            except RuntimeError as error:
                print(error, file=sys.stderr)
                result = result or 1
        if node is not None:
            node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
    return result


if __name__ == "__main__":
    sys.exit(main())
