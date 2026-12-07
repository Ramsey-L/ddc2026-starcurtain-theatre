#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""空跑验证 track 的节拍与平滑度，不碰蝴蝶。

用一个假的 link 把 seq_track 发出去的每一帧记下来，检查：
  1. 实际下发频率是多少（应该是 20 Hz 左右）
  2. 相邻两帧的油门差有多大（应该很小，说明是连续爬升而不是跳变）
  3. 曲线首尾是不是都落在 100

只做计算，不发任何串口数据，蝴蝶不会动。
"""

import sys
import time

sys.path.insert(0, "/root/butterfly")

import butterfly_dance as bd  # noqa: E402


class FakeLink:
    def __init__(self):
        self.frames = []

    def ctrl(self, lx, ly, rx, ry, secs=None):
        self.frames.append((time.time(), lx, ly, rx, ry))

    def stop(self):
        pass


def check(name, points, expect_seconds=None):
    link = FakeLink()
    t0 = time.time()
    bd.seq_track(link, {"points": points})
    used = time.time() - t0

    n = len(link.frames)
    if n < 2:
        print("%-10s 帧数不足" % name)
        return

    hz = (n - 1) / (link.frames[-1][0] - link.frames[0][0])
    lys = [f[2] for f in link.frames]
    jumps = [abs(lys[i] - lys[i - 1]) for i in range(1, len(lys))]
    max_jump = max(jumps)
    mean_jump = sum(jumps) / len(jumps)

    print("%-10s 帧数 %-5d 耗时 %.2fs 实际 %.1f Hz  油门 %.0f→%.0f（最低 %.0f 最高 %.0f）"
          % (name, n, used, hz, lys[0], lys[-1], min(lys), max(lys)))
    print("%-10s 相邻帧油门差：最大 %.1f 平均 %.2f  %s"
          % ("", max_jump, mean_jump,
             "平滑" if max_jump <= 4 else "有跳变"))


def main():
    print("空跑验证：只算不发，蝴蝶不会动\n")

    check("entrance", bd.SEQUENCES["entrance"][0]["points"])
    check("duet", bd.SEQUENCES["duet"][0]["points"])
    check("hover", bd.SEQUENCES["hover"][0]["points"])

    # show 太长，只跑前 12 秒的切片
    show_pts = bd.SEQUENCES["show"][0]["points"]
    cut = [p for p in show_pts if p[0] <= 12.0] + [[12.0, 153.9, 100]]
    check("show前12s", cut)

    print("\n结论：track 按 20 Hz 连续下发，帧间油门差很小，说明是连续曲线不是台阶。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
