"""Hiwonder 1024×600 触摸界面演示。运行 python touch_demo.py --fullscreen 可全屏。"""
import argparse
import tkinter as tk
from tkinter import font


DEVICES = ("MagicDog", "VBot", "蝴蝶 1", "蝴蝶 2")
SHOWS = {
    "开始表演": ("START_SHOW", DEVICES),
    "狗狗跳舞": ("DOG_DANCE", DEVICES[:2]),
    "蝴蝶出场": ("BUTTERFLY_SHOW", DEVICES[2:]),
}


class Display:
    def __init__(self, root, fullscreen=False):
        self.root = root
        root.title("协同表演控制台 · 模拟模式")
        root.geometry("1024x600")
        root.attributes("-fullscreen", fullscreen)
        root.bind("<Escape>", lambda event: root.attributes("-fullscreen", False))
        root.configure(bg="#eaf0ef")
        root.columnconfigure(0, weight=3)
        root.columnconfigure(1, weight=2)
        root.rowconfigure(1, weight=1)
        families = set(font.families(root))
        self.family = next((f for f in ("Microsoft YaHei", "Noto Sans CJK SC", "WenQuanYi Micro Hei")
                            if f in families), font.nametofont("TkDefaultFont").actual("family"))
        self.timers = []
        self.active = ()
        self.buttons = []
        self.stage = tk.StringVar(value="待机")
        self.states = {}

        header = tk.Frame(root, bg="#173d39", padx=18, pady=12)
        header.grid(row=0, column=0, columnspan=2, sticky="ew")
        self.label(header, "协同表演控制台", 23, "#ffffff").pack(side="left")
        self.label(header, "模拟模式", 15, "#ade8ce").pack(side="right")

        left = tk.Frame(root, bg="white", padx=18, pady=14)
        left.grid(row=1, column=0, padx=(12, 6), pady=12, sticky="nsew")
        self.label(left, "对话记录", 18).pack(anchor="w")
        self.dialogue = tk.Text(left, width=28, height=5, wrap="char", relief="flat",
                                font=(self.family, 16), padx=4, pady=8)
        scroll = tk.Scrollbar(left, command=self.dialogue.yview)
        scroll.pack(side="right", fill="y")
        self.dialogue.configure(yscrollcommand=scroll.set)
        self.dialogue.pack(fill="both", expand=True)
        self.append("提示", "点下方按钮，查看一轮模拟对话和设备反馈。")

        right = tk.Frame(root, bg="white", padx=16, pady=14)
        right.grid(row=1, column=1, padx=(6, 12), pady=12, sticky="nsew")
        self.label(right, "设备状态", 18).pack(anchor="w")
        for name in DEVICES:
            line = tk.Frame(right, bg="white", pady=5)
            line.pack(fill="x", expand=True)
            self.label(line, name, 16).pack(side="left")
            state = tk.StringVar(value="就绪")
            self.states[name] = state
            tk.Label(line, textvariable=state, font=(self.family, 15),
                     fg="#176452", bg="white").pack(side="right")

        tk.Label(root, textvariable=self.stage, font=(self.family, 16), bg="#eaf0ef",
                 fg="#173d39").grid(row=2, column=0, columnspan=2, sticky="w", padx=16)
        bar = tk.Frame(root, bg="#eaf0ef")
        bar.grid(row=3, column=0, columnspan=2, sticky="ew", padx=8, pady=10)
        for col, title in enumerate((*SHOWS, "停止全部")):
            bar.columnconfigure(col, weight=1, uniform="buttons")
            button = tk.Button(bar, text=title, font=(self.family, 17), pady=10,
                               fg="white", bg="#a03939" if title == "停止全部" else "#216653",
                               command=lambda name=title: self.request(name))
            button.grid(row=0, column=col, padx=4, sticky="ew")
            if title in SHOWS:
                self.buttons.append(button)

    def label(self, parent, text, size, color="#193a35"):
        return tk.Label(parent, text=text, font=(self.family, size),
                        bg=parent.cget("bg"), fg=color)

    def append(self, speaker, text):
        self.dialogue.configure(state="normal")
        self.dialogue.insert("end", f"{speaker}　{text}\n\n")
        self.dialogue.see("end")
        self.dialogue.configure(state="disabled")

    def request(self, title):
        if title == "停止全部":
            for timer in self.timers:
                self.root.after_cancel(timer)
            self.timers.clear()
            self.stage.set("正在停止")
            self.lock_start(True)
            for state in self.states.values():
                state.set("等待停止反馈")
            self.timers.append(self.root.after(500, self.stopped))
            return
        if self.active or self.stage.get() == "正在停止":
            return
        command, self.active = SHOWS[title]
        self.lock_start(True)
        self.stage.set(f"模拟任务 · {command}")
        self.append("模拟识别", title)
        self.append("模拟回复", f"收到，准备{title}。")
        for index, name in enumerate(self.active):
            state = self.states[name]
            state.set("等待反馈")
            action = "舞蹈中" if name in DEVICES[:2] else "扇翅中"
            self.timers.append(self.root.after(500 + index * 250, state.set, action))
        self.timers.append(self.root.after(4000, self.finished))

    def lock_start(self, locked):
        for button in self.buttons:
            button.configure(state="disabled" if locked else "normal")

    def stopped(self):
        for state in self.states.values():
            state.set("已停止")
        self.reset("待机 · 四台模拟设备已停止")

    def finished(self):
        for name in self.active:
            self.states[name].set("已完成")
        self.reset("待机 · 模拟任务完成")

    def reset(self, message):
        self.active = ()
        self.timers.clear()
        self.stage.set(message)
        self.lock_start(False)


def connect_speech(window, display, topic):
    import rclpy
    from rclpy.qos import qos_profile_sensor_data
    from std_msgs.msg import String

    rclpy.init(args=[])
    node = rclpy.create_node("hiwonder_speech_display")

    def show_text(message):
        if message.data.strip():
            display.append("听到的话", message.data.strip())

    node.create_subscription(String, topic, show_text, qos_profile_sensor_data)
    display.append("提示", f"已订阅语音文字 {topic}，设备动作仍为模拟。")

    def poll():
        if rclpy.ok():
            rclpy.spin_once(node, timeout_sec=0)
            window.after(30, poll)

    poll()
    return node


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fullscreen", action="store_true", help="以全屏模式启动")
    parser.add_argument("--asr-topic", help="接收最终识别文字的 ROS 2 话题（std_msgs/msg/String）")
    args = parser.parse_args()
    window = tk.Tk()
    display = Display(window, args.fullscreen)
    node = connect_speech(window, display, args.asr_topic) if args.asr_topic else None
    try:
        window.mainloop()
    finally:
        if node is not None:
            import rclpy
            node.destroy_node()
            rclpy.try_shutdown()
