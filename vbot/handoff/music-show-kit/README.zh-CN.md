# 三套音乐与 VBot 控制交接包

这份目录交给负责 S100P 的同学即可。包含三个48秒本地WAV、拍点表、三套节目配置、逐条可交给现有狗端接口的JSON，以及Python发送程序。

音乐是本次直接编排和合成的器乐片段，全部音色由程序合成，没有第三方录音采样。音乐为合成器小样，可直接用于本次展示，也可自行替换。

| profile | 曲名 | 氛围 | BPM | 时长 | 候选动作 |
| --- | --- | --- | --- | --- | --- |
| gentle | 微风花园 | 轻柔钟琴、铺底和弦、轻打击乐 | 80 | 48秒 | RELAXED_SWING、RHYTHMIC_SWING |
| playful | 发条野餐 | 活泼马林巴音色、跳跃低音、鼓点 | 100 | 48秒 | RHYTHM、TWIST_BUTT、RHYTHMIC_SWING |
| energetic | 霓虹小爪 | 动感电子鼓、合成器低音、失真音色 | 120 | 48秒 | RHYTHMIC_SWING、ROCKYOU、TWIST_BUTT、RHYTHM |

动作名称已和当前狗端目录核对；这三套新编排的动作时长、起止姿态与实际效果仍待现场校准。程序按4小节提示点调度完整官方动作，动作内部使用原有轨迹节奏。节目文件中的时间不代表已经完成实机卡拍验证。

## 文件

- `music/*.wav`：可直接播放的立体声16-bit WAV，32000Hz。
- `music/*.beats.json`：准确的合成音乐拍点，单位秒。
- `profiles/*.json`：节目配置，包含音乐路径及每个提示点的完整请求。
- `requests/*.json`：可直接POST给狗的v1请求，默认 `dry_run=true`。
- `show_client.py`：S100P或电脑端发送程序，Python3.10+，运行仅使用标准库。
- `create_music.py`：音乐及JSON生成源代码；重新生成时需要NumPy。

`profiles/*.json` 是本交接包的格式。给狗的实际请求为每个提示点中的 `request` 对象，也可直接取 `requests/` 中的对应文件。

## 另一位同学先做这三步

1. 解压整个目录到S100P，保留子目录结构。
2. 从设备拥有者处私下取得 `api.token`，保存在S100P的私有文件中；令牌与演示包分别传递。
3. 确认S100P能访问狗的HTTP服务。狗当前已验证的有线入口是 `http://192.168.126.2:9000`；无线链路填写从S100P实际验证可达的入口。

狗的SSH用于部署维护，HTTP9000用于这些JSON控制请求。狗重启后按现有接入说明启动接收服务。

## 1. 离线查看 JSON

```bash
python3 show_client.py --profile gentle
python3 show_client.py --profile playful
python3 show_client.py --profile energetic
```

默认仅打印配置，无网络连接、无音频播放。

## 2. 只听音乐

```bash
python3 show_client.py --profile gentle --audio-only
```

Windows用 `python`，程序使用系统winsound。S100P/Linux默认使用aplay；可用 `--audio-player ffplay` 选择已有ffplay播放器。aplay来自 `alsa-utils`。先在现场选对扬声器和音量。

## 3. 只读检查狗的接口

```bash
python3 show_client.py --profile gentle \
  --base-url http://192.168.126.2:9000 --token-file ./api.token --check
```

此步骤读取health、catalog、status和tasks。确认所需预设存在、遥测新鲜、姿态空闲、当前任务已结束或已核查。

## 4. 向狗发送单条预览 JSON

```bash
curl --noproxy '*' -H "Authorization: Bearer $(cat ./api.token)" \
  -H 'Content-Type: application/json' \
  --data-binary @requests/gentle-01.json \
  http://192.168.126.2:9000/tasks
```

默认dry_run=true，返回task_id后用GET /tasks/{task_id}查看。请求头与令牌保持私密。

手动实机执行时，为新动作请求生成唯一request_id，并改dry_run为false。一次业务请求的网络重传使用原编号、原正文，客户端保存任务结果。新一轮表演使用新的编号。

## 5. 短时间现场联调，再跑全曲

现场监护、场地、唯一控制方和停止手段确认后：

```bash
python3 show_client.py --profile gentle \
  --base-url http://192.168.126.2:9000 --token-file ./api.token \
  --execute --confirm-motion --duration 12
```

去掉 `--duration 12` 即按48秒音乐运行。改profile选另外两套。

程序执行顺序：只读检查 → 站起并等待确认 → 启动音乐 → 提示点发送动作 → 曲末请求取消尚在执行的预设并等待终态 → 检查状态 → 协调趴下并等待完成。

当前动作还在执行时，后续提示点直接跳过，避免动作队列积压。HTTP响应或动作结果待核查时停止音乐、停止发送新动作，并记录原请求编号。程序按官方取消接口请求结束已知任务，现场通过实际状态和物理急停处理紧急情况。

Ctrl+C会停止本地音乐，并请求取消已知狗任务。终端输出或日志确认终态后，再按实际姿态安排下一轮。

## 时间校准

程序使用播放器启动时刻加配置延迟计时，属于软件调度时间。实际扬声器出声延迟和狗动作起动延迟由现场测量确定：

- `--audio-delay-ms 150`：音乐实际出声比启动请求晚150ms时使用。
- `--command-lead-ms 200`：动作需要提前200ms提交时使用。

两项默认0，这些数值是参数示例。程序没有给狗增加轨迹变速字段。测量后修改配置中的提示点或动作选择，使完整预设尽量与乐句相配。

每次运行在 `logs/` 留存无令牌JSONL，包含show_id、request_id、task_id、发送时间、终态与跳过的提示点。

## 后续整合到语音节目

S100P将语音风格映射为gentle/playful/energetic，待人脸开场台词结束，再调用本程序。异步整合时由现有总控启动和管理子进程，保留标准输出及退出码；总控成为唯一运动控制方。

## 开发验证

在官方开发容器中生成音乐、测试并打包。`python3 -m unittest -v test_handoff` 使用本机模拟HTTP接收器，测试协议匹配、忙碌跳过、取消收尾、故障停止和令牌处理。实机验证由现场完成。

测试脚本需要开发仓库内的既有接收服务源码，路径为本目录上两级的health_monitor。独立解压后的正常播放、离线预览和HTTP发送均仅需Python标准库；测试脚本作为开发参考附带。
