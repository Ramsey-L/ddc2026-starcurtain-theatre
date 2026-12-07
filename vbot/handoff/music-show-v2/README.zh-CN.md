# 星幕剧团：小幕的第一次登台（音乐与控制 V2）

原创合成器编曲，96 BPM、4/4 拍，80 小节加4秒尾音，共3分24秒。
旧三套48秒音乐仍保留。本包独立运行，替换原来的舞蹈发送程序即可。
音乐已经渲染；机器人新编排、扬声器音质和台词起声延迟等待现场排练确认。

## 节目设计

| 时间 | 音乐／剧情 | 狗／其他角色建议 |
|---|---|---|
| 0–20秒 | 钟琴、钢琴、弦乐缓慢揭幕，主旋律初现 | 2.5秒狗自我介绍；人脸微笑，蝴蝶缓慢扇翅 |
| 20–60秒 | 轻快拨弦主题、跳跃贝斯、摇摆踩镲 | 20秒 RELAXED_SWING，40秒 RHYTHMIC_SWING |
| 60–80秒 | 稀疏钢琴，伴奏自动降低 | 62.5秒狗回应掌声，留出观众反应空间 |
| 80–120秒 | 切分贝斯、反拍拨弦、鼓组加层，主题变奏 | 80秒 RHYTHM，100秒 TWIST_BUTT |
| 120–140秒 | 转向相对小调的弦乐，钟琴与钢琴对白 | 122.5秒狗读蝴蝶来信；蝴蝶做主角 |
| 140–180秒 | 铜管主旋律、八度加厚、钟琴对旋律、鼓花 | 140秒 ROCKYOU，160秒 RHYTHMIC_SWING |
| 180–204秒 | 主题回归、柔和谢幕、钢琴终止和弦与自然尾音 | 182.5秒狗致谢；曲末协调趴下 |

每个动作发起点落在乐句第一拍，完整预设使用原有轨迹。动作的实际时长由实机决定，
首次排练需对齐起动延迟及结束姿态。当前任务仍忙则跳过后续提示点；动作超时或结果未知会停止新指令。
每条请求18秒上限是等待预算，不是改变动作长度的参数。长动作需根据实测调整时间表和预算。
蝴蝶、人脸栏是总控编排建议；本包自动发送的是狗的六个动作和四句台词。

## 四个音频文件

- `music/preview_40s.wav`：两个代表性舞段的40秒拼接试听。
- `music/theatre_show.wav`：204秒演出伴奏，四个台词窗口预先降低约11 dB；由S100P或电脑播放。
- `music/theatre_instrumental.wav`：204秒纯器乐，适合单独听或另行剪辑。
- `music/theatre_dog_16k.wav`：纯器乐低通重采样成16 kHz/16-bit/mono，供狗端PCM工具使用。

台词由狗实时TTS产生，WAV里只有音乐。四句台词在 `profiles/theatre.json` 中直接改。
话筒识别、LLM和人脸串场由现有S100P总控调用；节目段落使用固定JSON，便于排练。

## 最短操作流程（电脑／S100P）

```bash
# 1. 离线查看全部提示点
python3 show_client.py
# 2. 只听新伴奏
python3 show_client.py --audio-only
# 3. 接口恢复后做只读预检；DOG_IP 换成实际可达地址
python3 show_client.py --base-url http://DOG_IP:9000 --token-file ./api.token --check
# 4. 现场有人监护、场地空旷、唯一控制方、物理急停就绪时联调
python3 show_client.py --base-url http://DOG_IP:9000 --token-file ./api.token --execute --confirm-motion
```

Windows用 `python`；S100P使用已有 `aplay` 或 `--audio-player ffplay`。
运行依赖Python标准库，音乐生成才需要NumPy。令牌通过私有渠道传递，交接包不含令牌。
先站起并验证空闲状态，再启动音乐；曲末取消仍活跃的任务、验证空闲，再协调趴下。
`--duration 15` 可做短演练。Ctrl+C执行音乐停止和已知任务取消。
日志在logs/；任何unknown需要核查设备，保留request_id供对账。
`--audio-delay-ms` 和 `--command-lead-ms` 可按现场测量校准（0..1000）。
当前计时基准是播放器启动加人工延迟校准，现场动作卡拍仍需验证。

## 关闭自动闲聊，保留节目台词（在狗的 SSH 终端执行）

将本包上传到 `/userdata/vbot` 下自己的目录，使用设备系统Python和官方ROS环境：

```bash
source /opt/vita/ros/humble/setup.bash
source /opt/vita/aorta/ros/local_setup.bash
export ROS_DOMAIN_ID=178
export ROS_LOCALHOST_ONLY=1
export RMW_IMPLEMENTATION=rmw_fastrtps_cpp
# 默认预览；加execute才访问设备
python3 dog_audio.py chat-query --execute
python3 dog_audio.py chat-disable --execute
# 演出完成后恢复原状态
python3 dog_audio.py chat-restore --execute
```

工具先保存原闲聊开关到 `/userdata/vbot/theatre-chat-state.json`，调用speech_control类型4，
再查询验证；重复disable会保留原快照并报错，按提示查询状态或恢复后再操作。
restore校验机器身份，恢复后将快照归档。通信超时可能结果未知，先query核对。
这里关闭的是自动闲聊；节目speak操作保持独立，命令识别和系统音量保持原设置。
舞蹈预设自带音效是否存在取决于具体资源，另作现场确认。

## 让音乐从狗身上播放（独立试听路径）

同样在狗端官方ROS环境运行：

```bash
python3 dog_audio.py pcm
python3 dog_audio.py pcm --execute --gain 0.35
```

工具按20 ms/320采样逐帧发送 `/audio/play_pcm`，默认35%数字增益；Ctrl+C停止发送。
退出由接收端排空音频，没有扬声器播放完成回执。该工具为设备端候选实现，待实机验证。
演出默认使用S100P放伴奏、狗说话，方便分别调整音量。
狗端PCM会占用扬声器播放路径并可能打断闲聊TTS；同时播放音乐与TTS的混音行为需要实测。
若最终所有声音都从狗播放，建议先把预生成台词混入音乐，统一成一条PCM流，
再为此路径单独校准动作时间；当前独立PCM试听命令和电脑演出播放器分别运行。

## 协议及验证范围

`requests/*.json` 是现有HTTP /tasks 接收器直接接受的请求，默认dry_run=true。
发送程序每轮生成新的request_id，单次结果丢失时先查任务记录。
`profiles/theatre.json` 是本客户端的时间表，不是整体POST请求。
整场204秒由多条有界请求组成，沿用每条请求最多120秒的服务约束。
`music/theatre.beats.json` 给出乐拍和段落时间。

官方事实源：本地V1.7.0-6配套参考版本
`artifacts/v1.7-reference/docs/interfaces/audio.zh-CN.md`、
`docs/interfaces/rcp-commands.zh-CN.md` 和生成的ROS消息。
项目测试在docker-dev-1中运行，模拟HTTP与ROS消息，不连接机器人。
`test_suite.py` 验证音频、JSON兼容性、定时speak与动作发送、离线默认行为。
`test_regression.py` 沿用上一版发送器故障处理回归测试。
