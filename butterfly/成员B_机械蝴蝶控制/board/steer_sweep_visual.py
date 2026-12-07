#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""RX 中性点扫描：找出左右翅膀看起来最对称的那个 RX 值。

已知 RX=0 和 RX=200 都呈现"左低右高"，只是 200 时左翅更低。
这有两种可能：
  a) 机械本身左右不对称，RX 只是在这个基础上叠加差动；
  b) 真正的中性点不在 100，而在某个偏移位置。
扫一遍就能区分：如果某个中间值能让翅膀看起来对称，就是 b)。

用法（板端）：
    python3 /root/butterfly/steer_sweep_visual.py
    python3 /root/butterfly/steer_sweep_visual.py --ly 150 --secs 4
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


def frame(rx, ly):
    return "CTRL %d %d %d %d 0" % (NEUTRAL, ly, rx, NEUTRAL)


def banner(title, sub):
    print("\n" + "=" * 54)
    print("  %s" % title)
    print("  %s   %s" % (sub, time.strftime("%H:%M:%S")))
    print("=" * 54)
    sys.stdout.flush()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ly", type=int, default=150)
    ap.add_argument("--secs", type=float, default=4.0)
    ap.add_argument("--values", default="0,50,100,150,200")
    args = ap.parse_args()

    values = [int(v) for v in args.values.split(",")]

    h = call("health", 3.0)
    print("链路：%s" % h)
    if not h.startswith("alive"):
        print("遥测没在走，先别测。")
        return 3

    print("\n握住机身侧对视线，两只翅膀都要看清楚。油门 %d，每档 %.0f 秒。"
          % (args.ly, args.secs))
    print("要判断的是：哪一档看起来左右翅最对称。")
    print("5 秒后开始……")
    for i in (5, 4, 3, 2, 1):
        print("  %d" % i, end="", flush=True)
        time.sleep(1)
    print()

    try:
        for v in values:
            banner("档位 RX = %d" % v, "看左右翅是否一样高")
            call(frame(v, args.ly))
            time.sleep(args.secs)
            call(frame(NEUTRAL, args.ly))
            time.sleep(1.5)
    except KeyboardInterrupt:
        print("\n已中止")
    finally:
        call("STOP")
        print("\n已发 STOP。")
        print("请回答：上面 %d 档里，哪一档左右翅看起来最对称？" % len(values))
    return 0


if __name__ == "__main__":
    sys.exit(main())
