#!/usr/bin/env python3
"""阶段七验收：动作执行期间接口不阻塞。

同时观测三件事：
1. /butterfly/dance 服务返回是否立刻（不等序列跑完）
2. 序列执行期间 /butterfly/state 话题是否照常 5 Hz 发布
3. 序列执行期间调用其它服务是否照常快速返回

用法（板端）：
    bash -lc '. /opt/ros/humble/setup.bash && . /root/ros2_ws/install/setup.bash && \
        python3 /root/ros2_ws/nonblock_test.py'
"""

import statistics
import threading
import time

import rclpy
from rclpy.callback_groups import ReentrantCallbackGroup
from rclpy.executors import MultiThreadedExecutor
from rclpy.node import Node
from std_srvs.srv import Trigger

from butterfly_msgs.msg import ButterflyState, ButterflyTelemetry
from butterfly_msgs.srv import Abort, Dance


class Probe(Node):
    def __init__(self):
        super().__init__('butterfly_nonblock_probe')
        group = ReentrantCallbackGroup()
        self.state_times = []
        self.telem_times = []
        self.state_last = None
        self.create_subscription(
            ButterflyState, '/butterfly/state', self._on_state, 50, callback_group=group)
        self.create_subscription(
            ButterflyTelemetry, '/butterfly/telemetry', self._on_telem, 50, callback_group=group)
        self.dance = self.create_client(Dance, '/butterfly/dance', callback_group=group)
        self.abort = self.create_client(Abort, '/butterfly/abort', callback_group=group)
        self.connect = self.create_client(Trigger, '/butterfly/connect', callback_group=group)

    def _on_state(self, msg):
        self.state_times.append(time.monotonic())
        self.state_last = msg.state

    def _on_telem(self, msg):
        self.telem_times.append(time.monotonic())

    def call(self, client, request, timeout=30.0):
        if not client.wait_for_service(timeout_sec=timeout):
            return None, None
        start = time.monotonic()
        future = client.call_async(request)
        while not future.done():
            if time.monotonic() - start > timeout:
                return None, time.monotonic() - start
            time.sleep(0.005)
        return future.result(), time.monotonic() - start


def gaps(times):
    if len(times) < 2:
        return []
    return [b - a for a, b in zip(times, times[1:])]


def main():
    rclpy.init()
    node = Probe()
    executor = MultiThreadedExecutor(num_threads=4)
    executor.add_node(node)
    threading.Thread(target=executor.spin, daemon=True).start()

    time.sleep(3.0)
    print('基线：3 秒内收到 %d 条 state、%d 条 telemetry'
          % (len(node.state_times), len(node.telem_times)))

    request = Dance.Request()
    request.sequence = 'short'
    request.preempt = False
    mark = time.monotonic()
    response, dance_latency = node.call(node.dance, request)
    print('dance 调用返回耗时 %.3f 秒：accepted=%s message=%s'
          % (dance_latency, getattr(response, 'accepted', None),
             getattr(response, 'message', None)))

    time.sleep(4.0)
    trigger, connect_latency = node.call(node.connect, Trigger.Request())
    print('序列执行中调用 connect：耗时 %.3f 秒：success=%s message=%s'
          % (connect_latency, getattr(trigger, 'success', None),
             getattr(trigger, 'message', None)))

    while time.monotonic() - mark < 16.0:
        time.sleep(0.2)

    span = time.monotonic() - mark
    during_state = [t for t in node.state_times if t >= mark]
    during_telem = [t for t in node.telem_times if t >= mark]
    intervals = gaps(during_state)
    print('序列期间 %.1f 秒内：state %d 条、telemetry %d 条'
          % (span, len(during_state), len(during_telem)))
    if intervals:
        print('state 间隔 平均 %.3f 秒 / 最大 %.3f 秒'
              % (statistics.mean(intervals), max(intervals)))

    abort_request = Abort.Request()
    abort_request.force = True
    abort_response, abort_latency = node.call(node.abort, abort_request)
    print('abort 调用返回耗时 %.3f 秒：stopped=%s message=%s'
          % (abort_latency, getattr(abort_response, 'stopped', None),
             getattr(abort_response, 'message', None)))
    print('最终 state：%s' % node.state_last)

    node.destroy_node()
    rclpy.shutdown()


if __name__ == '__main__':
    main()
