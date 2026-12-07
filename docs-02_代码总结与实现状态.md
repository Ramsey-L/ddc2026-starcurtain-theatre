# 代码总结与实现状态

| 模块 | 源码入口 | 实现与证据 |
| --- | --- | --- |
| S100P 基础语音 | S100P 包 `code/s100p_root/start_voice.py`、`historical_ros_timer/` | 启动 SenseVoice、Qwen、ROS 2 和 TTS，区分普通问答与人脸主播。基础非 RAG 链路有 11 月 28 日成功反馈。四份早期计时程序是重建稿，板端 `llm_http_bridge.py` 和原模型环境尚缺。 |
| 豆老师主播与开演交接 | `dou_host.py`、`llm_to_elvaface_bridge.py`、`launch_show.py`、`tts_say.py` | 主播整理产品问答，响应开演口令，释放语音设备并衔接播报和表演。验证需按现场版本核对声卡、启动器依赖和进程交接。 |
| ElvaFace 转述 | S100P 包参考目录的 `remote_say_client.py`、`loopback_page.py`、协议说明 | WebSocket 文字转述，服务端合成语音及口型，发送端播放音频并报告时钟。参考包回环测试和历史固定文案 done 各有证据，最新全节目口型和声音同步待验收。 |
| S100P 机器狗节目 | S100P 包的 `dog_show.py`，及 `demo/{varied_show,switch_show,show_client}.py` | 整轨播放与狗动作分开调度。2026-12-07 快照报告记载默认离线 100 秒、18 段、6 个身体预设，并记录源文件打包后发生变更。正式音轨 `/root/dog_show_audio/show.wav` 未附。集成审阅 demo 与 proposed JSON 属于另一路实验。 |
| 狗端 HTTP 服务 | `项目代码/vbot-lab/artifacts/vbot-command-server/health_monitor/` | `main.py` 启服务，`http_server.py` 暴露健康、目录、任务提交/查询/取消，`model.py` 做验证和调度，`runtime.py` 对接 RCP。S100P 包自身缺该服务，桌面原有代码中有副本。实际设备版本仍需对照。 |
| 脱口秀编排 | `项目代码/artifacts/脱口秀编排/` | 原始口播、导演稿、动作 CSV。120 秒是排练设计，和 S100P 快照的 100 秒实现需分别对齐，不能共用时间码。 |
| 音乐演出 | 狗端服务目录的 `handoff/music-show-kit/`、`handoff/music-show-v2/` | 三首 48 秒旧曲与 204 秒 V2 独立存在。现有音轨、拍点、请求及发送器。V2 的 `dog_audio.py` 管理闲聊与 PCM，离线测试结果按原记录。 |
| Kang BLE | 蝴蝶包 `esp32_butterfly/src/main.cpp`、`成员B_机械蝴蝶控制/board/{esp32_service,butterfly_dance,butterfly_show}.py` 和 `ros2_ws/` | ESP32 串口桥到 BLE，板端 TCP 9100 接通信，9200 编排动作，ROS 2 提供命令、状态、遥测及连接/演出/中止接口。五步 demo 有历史实机证据，转向与完整舞台轨迹仍需验证。 |
| AERO Wi-Fi | `butterfly_wifi_sdk/`、`esp32_butterfly/src/aero_wifi_probe.cpp`、`tools/aero_keyboard.py` | AERO 热点或外部热点通过 HTTP 获取状态和控制。历史已读状态，持续连接预检未验收。厂商固件与外部依赖需对照原环境。 |
| AERO ESP-NOW | `butterfly_voice_atk/main/{main,voice,command_engine,esp_now_link,ui}.c` | ESP-IDF 工程实现离线口令、设备编号/持久化、命令状态机和屏幕。包内含 PCM 与构建配置，另附 `butterfly_voice_kit/` 骨架。S100P 参考副本部分文件不同、缺嵌入音频，不应无条件覆盖比赛源码。 |
| 展示、服装和打印 | `项目代码/artifacts/rollup-banner*/`、`theatre-costume/` | Python 生成海报 PDF/SVG，包含字体与图像素材。SCAD/Python 生成机器狗服饰几何。纸样、实体打印和图像印刷验收见旧记忆。 |

## 核对顺序

1. 用 2026-12-07 的实际板端文件和音轨对照 S100P 快照，再以读取状态、日志和单模块验证恢复语音、人脸和狗的链路。
2. 明确现场蝴蝶机型和所选链路。Kang 的 BLE 演示、AERO Wi-Fi 的状态读回和 AERO ESP-NOW 的自动上线各自使用对应证据。S100P 到新版遥控板的完整语音桥接源码仍待补齐。
3. 把主播、开场话术、动作、音频和蝴蝶编排接入同一轮验收，记录任务终态、实际起声和动作持续时间。
4. 汇报时标明人工确定需求与现场验收，AI 辅助排查、编程与整理，以及厂商/队友参考代码。随包的语法检查、离线预览、历史设备试验各自单独标注。
