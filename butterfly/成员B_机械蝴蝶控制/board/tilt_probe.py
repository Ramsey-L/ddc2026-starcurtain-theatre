#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探测遥测后三个字段到底是不是姿态。

背景：蝴蝶上报的是 `电量%,a,b,c` 这样的四段数据，后三段在静止时恒为 0.0。
淘宝说这只蝴蝶带陀螺仪，如果属实，那三个字段很可能就是姿态角，
只是固件没填；也可能固件根本不通过 BLE 上报姿态。

这个脚本只读遥测、不发任何控制指令，所以蝴蝶不会扇翅。
用法：运行后在提示的时间里把蝴蝶拿起来前后左右倾斜，看后面三个数有没有变。

    python3 tilt_probe.py --seconds 25
"""

import argparse
import re
import socket
import sys
import time

PORT = 9100
LINE_RE = re.compile(r"^\s*(-?\d+)\s*%?\s*,\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*$")


def telemetry(timeout=1.0):
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect(("127.0.0.1", PORT))
        s.sendall(b"telemetry\n")
        try:
            return s.recv(4096).decode("utf-8", "replace").strip()
        except socket.timeout:
            return ""
    finally:
        s.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=25.0)
    ap.add_argument("--interval", type=float, default=0.3)
    args = ap.parse_args()

    print("只读探测 %.0f 秒。这段时间里请把蝴蝶拿起来，前后俯仰、左右侧倾各几次。" % args.seconds)
    print("注意：不要推油门，翅膀不会动。")
    print()
    print("%-9s %-7s %-9s %-9s %-9s %s" % ("时间", "电量", "字段1", "字段2", "字段3", "原始"))
    print("-" * 72)

    end = time.time() + args.seconds
    moved = {"1": False, "2": False, "3": False}
    maxabs = [0.0, 0.0, 0.0]
    samples = 0

    while time.time() < end:
        raw = telemetry()
        m = LINE_RE.match(raw)
        if m:
            bat = int(m.group(1))
            vals = [float(m.group(2)), float(m.group(3)), float(m.group(4))]
            samples += 1
            for i, v in enumerate(vals):
                if abs(v) > 1e-6:
                    moved[str(i + 1)] = True
                maxabs[i] = max(maxabs[i], abs(v))
            print("%-9s %-7d %-9.3f %-9.3f %-9.3f %s"
                  % (time.strftime("%H:%M:%S"), bat, vals[0], vals[1], vals[2], raw))
        else:
            print("%-9s %s" % (time.strftime("%H:%M:%S"), raw or "(无回包)"))
        time.sleep(args.interval)

    print("-" * 72)
    print("采样 %d 次" % samples)
    print("字段1 最大值 %.3f  %s" % (maxabs[0], "有过非零" if moved["1"] else "全程 0"))
    print("字段2 最大值 %.3f  %s" % (maxabs[1], "有过非零" if moved["2"] else "全程 0"))
    print("字段3 最大值 %.3f  %s" % (maxabs[2], "有过非零" if moved["3"] else "全程 0"))
    print()
    if any(moved.values()):
        print("结论：至少一个字段会随姿态变化，固件确实上报了姿态类数据。")
        print("      下一步可以用它做闭环（虽然只有姿态，没有位置）。")
    else:
        print("结论：倾斜过程中三个字段始终为 0，说明固件不通过 BLE 上报姿态。")
        print("      陀螺仪即便存在，也只作用于固件内部的姿态稳定，拿不到数据。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
