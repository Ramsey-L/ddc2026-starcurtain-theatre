#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""RX 对比测试（带"档位提示音"）。

上一轮用户分不清当前是哪一档，因为手里握着看不见屏幕。
这里用翅膀本身当提示：每档开始前先做 N 次短促点动，
N 就是档位序号（第 1 档点 1 下，第 2 档点 2 下）。
点动结束后停顿 1.5 秒，再进入该档的正式测试段。

用法（板端）：
    python3 /root/butterfly/steer_cue.py --values 0,100,200 --ly 150 --secs 6
"""

import argparse
import socket
import sys
import time

ESP32_PORT = 9100
NEUTRAL = 100


def call(cmd, wait=2.0):
    s = socket.socket()
    s.settimeout(wait)
    try:
        s.connect(("127.0.0.1", ESP32_PORT))
        s.sendall((cmd + "\n").encode())
        try:
            return s.recv(4096).decode("utf-8", "replace").strip()
        except socket.timeout:
            return ""
    finally:
        s.close()


def hold(ly, rx=NEUTRAL, secs=0):
    call("CTRL %d %d %d %d %d" % (NEUTRAL, ly, rx, NEUTRAL, secs))


def stop():
    call("STOP")


def cue(n):
    """用 n 次短促点动告诉用户这是第几档。"""
    print("    提示：点 %d 下" % n)
    sys.stdout.flush()
    for _ in range(n):
        hold(140)
        time.sleep(0.30)
        stop()
        time.sleep(0.45)


def banner(title, sub):
    print("\n" + "=" * 54)
    print("  %s" % title)
    print("  %s   %s" % (sub, time.strftime("%H:%M:%S")))
    print("=" * 54)
    sys.stdout.flush()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ly", type=int, default=150)
    ap.add_argument("--secs", type=float, default=6.0)
    ap.add_argument("--values", default="0,100,200")
    ap.add_argument("--cycles", type=int, default=2)
    args = ap.parse_args()

    values = [int(v) for v in args.values.split(",")]

    h = call("health", 3.0)
    print("链路：%s" % h)
    if not h.startswith("alive"):
        print("遥测没在走，先别测。")
        return 3

    print("\n每档开始前会先点动几下，点的次数就是第几档。")
    print("握稳机身侧对视线，看清左右翅抬起的高度。")
    print("5 秒后开始……")
    for i in (5, 4, 3, 2, 1):
        print("  %d" % i, end="", flush=True)
        time.sleep(1)
    print()

    try:
        for r in range(args.cycles):
            for idx, v in enumerate(values, 1):
                banner("第 %d 轮  第 %d 档：RX = %d" % (r + 1, idx, v),
                       "提示 %d 下 → 本档 %.0f 秒" % (idx, args.secs))
                cue(idx)
                time.sleep(1.5)
                hold(args.ly, v)
                time.sleep(args.secs)
                stop()
                time.sleep(2.0)
    except KeyboardInterrupt:
        print("\n已中止")
    finally:
        stop()
        print("\n已发 STOP。")
        print("请回答：哪一档左右翅看起来最对称？")
    return 0


if __name__ == "__main__":
    sys.exit(main())
