#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""蝴蝶舞台剧播放器。

把一份 YAML 谱子（关键帧 + 提示点）按固定频率播放成连续的油门/转向指令。

为什么需要它：蝴蝶只有油门和转向两个连续量，没有任何姿态或位置反馈，
所以「按轨迹飞」做不到。能做的只是把预先编排好的取值序列平滑地喂进去，
让它合上音乐节拍。流畅性靠三件事保证：关键帧之间插值、变化率限幅、
每帧带短超时。

用法：

    # 只打印时间轴，不碰蝴蝶（排演前先确认谱子）
    python3 butterfly_show.py --score /root/butterfly/shows/破茧.yaml --dry-run

    # 真播
    python3 butterfly_show.py --score /root/butterfly/shows/破茧.yaml

    # 从第 30 秒开始播（对灯光用）
    python3 butterfly_show.py --score ... --from 30
"""

import argparse
import math
import os
import socket
import sys
import time

try:
    import yaml
except ImportError:  # pragma: no cover
    print("缺少 PyYAML")
    sys.exit(2)

ESP32_PORT = 9100
NEUTRAL = 100
CTRL_TTL = 0.4          # 每帧的存活时间。播放器崩了，蝴蝶 0.4 秒后自动停翅

MAX_RATE_LY = 60.0      # 油门每秒最多变化多少（100→160 至少 1 秒）
MAX_RATE_RX = 80.0      # 转向每秒最多变化多少

EASES = ("linear", "in", "out", "inout")


# ---------------------------------------------------------------- 谱子
def load_score(path):
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    if not isinstance(data, dict):
        raise ValueError("谱子格式不对，顶层应该是字典")

    keys = data.get("keys") or []
    if len(keys) < 2:
        raise ValueError("至少要有两个关键帧")

    pts = []
    for i, k in enumerate(keys):
        t = float(k["t"])
        ly = clamp(float(k.get("ly", NEUTRAL)))
        rx = clamp(float(k.get("rx", NEUTRAL)))
        ease = str(k.get("ease", "inout")).lower()
        if ease not in EASES:
            raise ValueError("第 %d 个关键帧的 ease 不认识：%s" % (i + 1, ease))
        pts.append((t, ly, rx, ease))
    pts.sort(key=lambda p: p[0])

    # 相邻帧必须时间递增，否则插值会除零
    for i in range(1, len(pts)):
        if pts[i][0] <= pts[i - 1][0]:
            raise ValueError("关键帧时间必须严格递增（第 %d 个）" % (i + 1))

    cues = []
    for c in data.get("cues") or []:
        cues.append((float(c["t"]), str(c["event"])))
    cues.sort(key=lambda c: c[0])

    duration = float(data.get("duration") or pts[-1][0])
    fps = float(data.get("fps") or 20.0)

    return {
        "name": str(data.get("name") or os.path.basename(path)),
        "bpm": data.get("bpm"),
        "duration": duration,
        "fps": fps,
        "points": pts,
        "cues": cues,
    }


def clamp(v):
    return max(0.0, min(200.0, v))


def ease(u, kind):
    """把 0—1 的线性进度转成缓动进度。"""
    u = max(0.0, min(1.0, u))
    if kind == "linear":
        return u
    if kind == "in":
        return u * u
    if kind == "out":
        return 1.0 - (1.0 - u) * (1.0 - u)
    # inout：smoothstep，两头慢中间快，飞行里最像自然挥翅
    return u * u * (3.0 - 2.0 * u)


def sample(score, t):
    """取 t 时刻的目标 (ly, rx)。"""
    pts = score["points"]
    if t <= pts[0][0]:
        return pts[0][1], pts[0][2]
    if t >= pts[-1][0]:
        return pts[-1][1], pts[-1][2]

    for i in range(len(pts) - 1):
        t0, ly0, rx0, _ = pts[i]
        t1, ly1, rx1, ease1 = pts[i + 1]
        if t0 <= t <= t1:
            span = t1 - t0
            u = 0.0 if span <= 0 else (t - t0) / span
            k = ease(u, ease1)
            return ly0 + (ly1 - ly0) * k, rx0 + (rx1 - rx0) * k
    return pts[-1][1], pts[-1][2]


# ---------------------------------------------------------------- 链路
class Link:
    """到 esp32_service 的短连接。每条指令一个新 socket，不做长连接。"""

    def __init__(self, port=ESP32_PORT, timeout=1.5):
        self.port = port
        self.timeout = timeout

    def call(self, cmd, wait=None):
        s = socket.socket()
        s.settimeout(wait or self.timeout)
        try:
            s.connect(("127.0.0.1", self.port))
            s.sendall((cmd + "\n").encode("utf-8"))
            try:
                return s.recv(4096).decode("utf-8", "replace").strip()
            except socket.timeout:
                return ""
        finally:
            s.close()

    def health(self):
        r = self.call("health", 3.0)
        return r.startswith("alive"), r

    def ctrl(self, ly, rx, ttl=CTRL_TTL):
        self.call("CTRL %d %d %d %d %.2f" %
                  (NEUTRAL, int(round(ly)), int(round(rx)), NEUTRAL, ttl), 1.0)

    def stop(self):
        self.call("STOP", 1.0)


# ---------------------------------------------------------------- 限幅
class Slew:
    """变化率限幅。谱子写错的跳变会被这里压成斜坡。"""

    def __init__(self, ly=NEUTRAL, rx=NEUTRAL,
                 max_ly=MAX_RATE_LY, max_rx=MAX_RATE_RX):
        self.ly = ly
        self.rx = rx
        self.max_ly = max_ly
        self.max_rx = max_rx

    def step(self, want_ly, want_rx, dt):
        lim_ly = self.max_ly * dt
        lim_rx = self.max_rx * dt
        self.ly += max(-lim_ly, min(lim_ly, want_ly - self.ly))
        self.rx += max(-lim_rx, min(lim_rx, want_rx - self.rx))
        return self.ly, self.rx


# ---------------------------------------------------------------- 播放
def print_plan(score, every=6.0):
    print("谱子：%s  （%.1f 秒，%d 个关键帧，%d 个提示点）"
          % (score["name"], score["duration"], len(score["points"]), len(score["cues"])))
    if score["bpm"]:
        print("速度：%s BPM，一拍 %.3f 秒" % (score["bpm"], 60.0 / score["bpm"]))
    print()
    print("%-7s %-7s %-7s  %s" % ("时间", "油门", "转向", "提示"))
    cue_map = {}
    for t, e in score["cues"]:
        cue_map.setdefault(round(t, 1), []).append(e)
    t = 0.0
    while t <= score["duration"] + 1e-6:
        ly, rx = sample(score, t)
        mark = "、".join(cue_map.get(round(t, 1), []))
        print("%-7.1f %-7.1f %-7.1f  %s" % (t, ly, rx, mark))
        t += every
    print()


def check_score(score):
    """排演前做一遍体检，把明显会飞坏的谱子挑出来。"""
    warn = []
    pts = score["points"]
    for i in range(len(pts) - 1):
        t0, ly0, _, _ = pts[i]
        t1, ly1, _, _ = pts[i + 1]
        dt = t1 - t0
        rate = abs(ly1 - ly0) / dt if dt > 0 else 999
        if rate > MAX_RATE_LY:
            warn.append("第 %d→%d 帧（%.1f→%.1f 秒）油门变化 %.1f/秒，超过限幅 %.0f/秒，"
                        "实际播出会比谱子慢 %s"
                        % (i + 1, i + 2, t0, t1, rate, MAX_RATE_LY,
                           "（会被压成斜坡）" if rate > MAX_RATE_LY * 1.5 else ""))
    for t, ly, rx, _ in pts:
        if ly > 160 and abs(rx - NEUTRAL) > 25:
            pass  # 高油门带转向是正常的，不告警
        if ly < 130 and abs(rx - NEUTRAL) > 20:
            warn.append("%.1f 秒：油门只有 %.0f 却在转向，转向几乎看不出效果"
                        % (t, ly))
    if pts[-1][1] > 110:
        warn.append("结尾油门还是 %.0f，没有回中位，落地会冲一下" % pts[-1][1])
    for w in warn:
        print("  [!] %s" % w)
    if not warn:
        print("  体检通过")
    return warn


def play(score, link, from_t=0.0, aborted=None):
    fps = score["fps"]
    period = 1.0 / fps
    duration = score["duration"]
    slew = Slew()
    cues = list(score["cues"])

    print("开始播放：%s  从 %.1f 秒起，共 %.1f 秒"
          % (score["name"], from_t, max(0.0, duration - from_t)))

    start = time.time() - from_t
    next_tick = time.time()
    last_beat = -1

    while True:
        now = time.time()
        t = now - start
        if t >= duration:
            break
        if aborted is not None and aborted.is_set():
            print("被中止")
            break

        # 提示点：到点就打一行，交给上层（灯光/机械狗/音乐）去对拍
        while cues and cues[0][0] <= t:
            ct, ev = cues.pop(0)
            print("[%6.2f] CUE %s" % (ct, ev))

        want_ly, want_rx = sample(score, t)
        ly, rx = slew.step(want_ly, want_rx, period)

        if score["bpm"] and (t - last_beat) >= 60.0 / score["bpm"]:
            last_beat = t

        link.ctrl(ly, rx)

        next_tick += period
        sleep_for = next_tick - time.time()
        if sleep_for > 0:
            time.sleep(sleep_for)
        else:
            # 落帧了就追回来，不要累积漂移
            next_tick = time.time()

    print("播放结束，收油")
    # 缓收油再停，不要让蝴蝶在高油门状态被切断
    while slew.ly > NEUTRAL:
        slew.ly = max(NEUTRAL, slew.ly - MAX_RATE_LY * period)
        link.ctrl(slew.ly, NEUTRAL)
        time.sleep(period)
    link.stop()


# ---------------------------------------------------------------- 主程序
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--score", required=True, help="谱子 YAML 路径")
    ap.add_argument("--dry-run", action="store_true", help="只打印时间轴，不连接蝴蝶")
    ap.add_argument("--from", dest="from_t", type=float, default=0.0,
                    help="从第几秒开始播")
    ap.add_argument("--check", action="store_true", help="只做谱子体检")
    ap.add_argument("--every", type=float, default=6.0, help="打印间隔秒数")
    args = ap.parse_args()

    try:
        score = load_score(args.score)
    except Exception as exc:  # noqa: BLE001
        print("谱子读不了：%s" % exc)
        return 2

    if args.check:
        return 0 if not check_score(score) else 1

    if args.dry_run:
        print_plan(score, args.every)
        print("体检：")
        check_score(score)
        return 0

    link = Link()
    alive, raw = link.health()
    print("链路：%s" % raw)
    if not alive:
        print("遥测没在走，先别播。跑一下 esp32_service 的重连。")
        return 3

    print_plan(score, 12.0)
    check_score(score)

    try:
        play(score, link, args.from_t)
    except KeyboardInterrupt:
        print("\n中断")
    finally:
        link.stop()
        print("已发 STOP")
    return 0


if __name__ == "__main__":
    sys.exit(main())
