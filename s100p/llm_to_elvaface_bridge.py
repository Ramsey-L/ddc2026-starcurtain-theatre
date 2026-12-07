#!/usr/bin/env python3
"""将 ROS 2 的 Qwen 回答交给 ElvaFace，并在 S100P 播放返回的语音。"""

import argparse
import asyncio
from contextlib import suppress
import logging
import os
from pathlib import Path
import sys


FACE_CLIENT_DIR = Path("/root/lan/ElvaFace_局域网转述参考包_20261206")
FACE_URL = "wss://192.168.3.18:8770"
FACE_TOKEN = ""
ANSWER_TOPIC = "/llm_text_raw"
ASR_TOPIC = "/llamacpp_prompt"
log = logging.getLogger("elvaface_bridge")


def access_token():
    token = os.environ.get("ELVAFACE_TOKEN", "").strip() or FACE_TOKEN
    if any(ord(char) < 32 or ord(char) == 127 for char in token):
        raise ValueError("ElvaFace 令牌内不能有换行等控制字符。")
    return token


class ReplySpeaker:
    def __init__(self, client, player):
        self.client = client
        self.player = player
        self.pending_reply = None
        self.stop_requested = False
        self.active = None

    def answer(self, msg):
        text = msg.data.strip()
        if text:
            self.pending_reply = text

    def heard(self, msg):
        if msg.data.strip():
            self.pending_reply = None
            self.stop_requested = True

    async def speak(self, text):
        try:
            log.info("已将播报文本送往 ElvaFace（%d 字）。", len(text))
            result = await asyncio.wait_for(self.client.say(text), timeout=90)
            if result.state == "done":
                log.info("ElvaFace 播报完成。")
            elif result.state != "stopped":
                log.warning("ElvaFace 播报未完成：%s %s %s",
                            result.state, result.code or "", result.message or "")
        except Exception as error:
            log.warning("ElvaFace 播报失败：%s", error or type(error).__name__)
            # 连接断开或音箱打开失败后，下一句重新建立会话。
            with suppress(Exception):
                await asyncio.wait_for(self.client.close(), timeout=3)
        finally:
            self.player.close()
            # 参考客户端凭采样率判断是否需要重新打开声卡。
            self.player.rate = 0

    async def stop_current(self):
        if self.active is None:
            return
        task = self.active
        self.active = None
        if not task.done():
            try:
                # 先发送停止消息，再取消本地等待。
                await asyncio.wait_for(self.client.stop(), timeout=2)
            except Exception as error:
                log.warning("ElvaFace 停止指令未确认：%s", error or type(error).__name__)
            finally:
                task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    async def step(self):
        if self.active is not None and (
            self.active.done() or self.stop_requested or self.pending_reply is not None
        ):
            await self.stop_current()
        self.stop_requested = False
        if self.pending_reply is not None:
            text, self.pending_reply = self.pending_reply, None
            self.active = asyncio.create_task(self.speak(text))


class HostSpeaker(ReplySpeaker):
    def __init__(self, client, player, publish):
        import dou_host

        super().__init__(client, player)
        self.host = dou_host
        self.publish = publish
        self.question = None
        self.turn = None
        self.product = ()
        self.announcing = False
        self.show_requested = False

    def heard(self, msg):
        text = msg.data.strip()
        if text and not self.announcing and not self.show_requested:
            self.question = text
            self.announcing = self.host.is_show_request(text)

    async def say_reply(self, text):
        self.publish(text)
        self.active = asyncio.create_task(self.speak(text))
        # 打断时先走 stop_current，通知仿生头一起停止。
        await asyncio.shield(self.active)

    async def respond(self, text):
        payload, self.product = self.host.chat_payload(text, self.product)
        try:
            answer = await self.host.ask_qwen(payload)
        except Exception as error:
            log.warning("Qwen 问答失败：%s", error)
            answer = "哎呀，豆老师这会儿没拿到答案，能再问我一次吗？"
        await self.say_reply(answer)

    async def request_show(self):
        from start_voice import SHOW_PATH

        try:
            if not SHOW_PATH.is_file():
                log.warning("找不到表演入口 %s。", SHOW_PATH)
                await self.say_reply("豆老师收到！现场节目还在准备，咱们稍等一下。")
                return
            # 交给 start_voice 停掉其余语音进程，再由 launch_show 播开场词。
            self.show_requested = True
        finally:
            self.announcing = False

    async def stop_turn(self):
        if self.turn is not None:
            self.turn.cancel()
            with suppress(asyncio.CancelledError):
                await self.turn
            self.turn = None
        await self.stop_current()

    async def step(self):
        if self.question is not None:
            text, self.question = self.question, None
            await self.stop_turn()
            self.turn = asyncio.create_task(self.request_show() if self.announcing else self.respond(text))
        elif self.turn is not None and self.turn.done():
            await self.turn
            self.turn = None


def create_face_client(name):
    import sounddevice as sd

    directory = Path(os.environ.get("ELVAFACE_CLIENT_DIR", str(FACE_CLIENT_DIR)))
    if not (directory / "remote_say_client.py").is_file():
        raise RuntimeError(f"未找到 ElvaFace 参考客户端：{directory}/remote_say_client.py")
    sys.path.insert(0, str(directory))
    from remote_say_client import RemoteSayClient, SoundDevicePlayer

    token = access_token()
    url = os.environ.get("ELVAFACE_URL", FACE_URL).strip() or FACE_URL
    device = os.environ.get("ELVAFACE_DEVICE", "").strip()
    device = int(device) if device.isdecimal() else device or None
    try:
        output = sd.query_devices(device, kind="output")
    except (ValueError, sd.PortAudioError) as error:
        raise RuntimeError(
            "找不到可用音箱。运行 python3 -m sounddevice，"
            "把有 out 通道的设备编号设到 ELVAFACE_DEVICE 后重试。"
        ) from error
    log.info("使用 S100P 音箱：%s", output["name"])
    player = SoundDevicePlayer(device)
    return RemoteSayClient(url, token=token, name=name, audio_from="server", player=player), player


async def run(host=False):
    import rclpy
    from rclpy.executors import ExternalShutdownException
    from rclpy.qos import qos_profile_sensor_data
    from std_msgs.msg import String

    client, player = create_face_client("S100P 语音互动")
    speaker = None

    rclpy.init(args=[])
    node = None
    try:
        await asyncio.wait_for(client.connect(), timeout=20)
        node = rclpy.create_node("llm_to_elvaface_bridge")
        if host:
            publisher = node.create_publisher(String, ANSWER_TOPIC, 10)
            speaker = HostSpeaker(client, player, lambda text: publisher.publish(String(data=text)))
            log.info("豆老师已启用，等待观众提问与开演口令。")
        else:
            speaker = ReplySpeaker(client, player)
            node.create_subscription(String, ANSWER_TOPIC, speaker.answer, 10)
            log.info("已接入 %s，等待 Qwen 的文字回答。", ANSWER_TOPIC)
        node.create_subscription(String, ASR_TOPIC, speaker.heard, qos_profile_sensor_data)
        ready_file = os.environ.get("ELVAFACE_READY_FILE")
        if ready_file:
            Path(ready_file).touch()
        while rclpy.ok():
            rclpy.spin_once(node, timeout_sec=0)
            await speaker.step()
            if host and speaker.show_requested:
                from start_voice import SHOW_REQUEST_EXIT

                return SHOW_REQUEST_EXIT
            await asyncio.sleep(0.02)
    except ExternalShutdownException:
        pass
    finally:
        try:
            if isinstance(speaker, HostSpeaker):
                await speaker.stop_turn()
            elif speaker is not None:
                await speaker.stop_current()
            await asyncio.wait_for(client.close(), timeout=3)
        finally:
            if node is not None:
                node.destroy_node()
            if rclpy.ok():
                rclpy.shutdown()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", action="store_true", help="启用豆老师主播和开演口令")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        return asyncio.run(run(args.host)) or 0
    except KeyboardInterrupt:
        return 130
    except Exception as error:
        log.error("ElvaFace 桥接退出：%s", error or type(error).__name__)
        return 1


if __name__ == "__main__":
    sys.exit(main())
