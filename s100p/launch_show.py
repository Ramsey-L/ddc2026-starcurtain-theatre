#!/usr/bin/env python3
"""停止豆老师问答，播完 ElvaFace 开场词，再开始 VBOT 表演。"""

import argparse
import asyncio
import fcntl
import logging
import os
from pathlib import Path
import sys
import time

import dog_show
from llm_to_elvaface_bridge import create_face_client
from start_voice import SHOW_LOCK_NAME, VOICE_LOCK_NAME


INTRO = (
    "收到！我的语音识别系统已经精准捕捉到了你的渴望！\n"
    "有请我们今天直播间的特邀嘉宾，航航闪亮登场！家人们，把‘欢迎’打在公屏上！"
)


async def announce():
    client, player = create_face_client("S100P 演出开场")
    try:
        await asyncio.wait_for(client.connect(), timeout=20)
        result = await asyncio.wait_for(client.say(INTRO), timeout=90)
        if result.state != "done":
            raise RuntimeError(f"开场播报未完成（{result.state} {result.code or ''}）{result.message or ''}")
    except asyncio.TimeoutError as error:
        raise RuntimeError("等待 ElvaFace 连接或开场播报超时") from error
    finally:
        try:
            await asyncio.wait_for(client.close(), timeout=4)
        finally:
            player.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--actions-only", action="store_true", help="开场播报后仅执行机器狗动作")
    parser.add_argument("--vision-was", choices=("on", "off"),
                        help="兼容旧命令，演出沿用机器狗原有的视觉互动设置")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    dog_args = ["--execute"]
    if args.actions_only:
        dog_args.append("--actions-only")

    try:
        log_root = Path.home() / "voice_logs"
        log_root.mkdir(exist_ok=True)
        with (log_root / SHOW_LOCK_NAME).open("a") as show_request, (log_root / VOICE_LOCK_NAME).open("a") as voice_lock:
            try:
                fcntl.flock(show_request, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("已有开场播报或表演正在进行") from None
            deadline = time.monotonic() + 12
            print("等待语音问答停止并释放音箱。", flush=True)
            while True:
                try:
                    fcntl.flock(voice_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise RuntimeError("语音问答没有退出，请检查当前运行的 start_voice.py 是否为配套版本") from None
                    time.sleep(0.1)
            playback = dog_show.resolve_playback_status(None)
            dog_show.wait_for_playback_release(playback, timeout=dog_show.PCM_RELEASE_TIMEOUT)
            print("开始播报开场词。", flush=True)
            asyncio.run(announce())
            dog_show.wait_for_playback_release(playback, timeout=dog_show.PCM_RELEASE_TIMEOUT)
            print("开场播报已完成，开始机器狗表演。", flush=True)
            # 交给旧版脚本的命令行入口，两个锁保持到表演进程退出。
            for lock in (show_request, voice_lock):
                os.set_inheritable(lock.fileno(), True)
            os.execv(sys.executable, [sys.executable, "-u", str(Path(dog_show.__file__).resolve()), *dog_args])
    except KeyboardInterrupt:
        return 130
    except Exception as error:
        print(f"开演停止：{error or type(error).__name__}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
