# 开发板接入协议 v1

目标：开发板发 JSON，狗端接收服务校验、调度，再调用官方 Aorta SDK / RCP。

## 连接

- 协议：HTTP/1.1 客户端兼容的 HTTP JSON 接口，UTF-8。
- 服务端口：TCP 9000；狗端监听 0.0.0.0。
- 有线直连入口：`http://192.168.126.2:9000`。
- 开发板有线地址示例：`192.168.126.101/24`；电脑已有地址 `192.168.126.100/24`。通过交换机可接入同一有线局域网。
- Wi-Fi：狗和开发板接入同一可互通的局域网，入口替换为狗的实际 Wi-Fi 地址；通过网关转发的可达性需现场验证。
- 给狗配置 Wi-Fi 的官方流程在 VBot App 中。接收服务的代码部署、监听地址和端口均可经已接通的 SSH 管理。
- 请求头：`Content-Type: application/json`；`Authorization: Bearer <TOKEN>`。
- 令牌由狗端首次启动生成，路径：`/userdata/vbot/command-server-state/api.token`。设备拥有者通过已建立的 SSH 私下交付给开发板同学。
- `/health` 提供服务就绪信息；其余接口验证令牌。

## 接口

| 方法 | 路径 | 内容 |
| --- | --- | --- |
| GET | /health | 服务存活与协议版本 |
| GET | /catalog | 本服务动作、参数和官方预设白名单 |
| GET | /status | 狗的姿态、心跳、系统状态、版本、电量及最近任务 |
| POST | /tasks | 提交任务；新任务202；同编号同内容重放200；编号冲突409 |
| GET | /tasks | 最近100条任务概要 |
| GET | /tasks/{task_id} | 任务及每个节点的状态和结果 |
| POST | /tasks/{task_id}/cancel | 请求取消；JSON正文为 `{}`；202后继续查询至终态 |
| POST | /tasks/{task_id}/resolve | 现场核查后处理unknown；正文见下文 |

HTTP 400 表示指令格式或参数错误；401表示令牌错误；404表示地址或任务不存在；409表示编号、容量或执行状态冲突；500表示服务内部错误。
错误形状：`{"error":{"code":"invalid_request","message":"..."}}`。

## JSON 请求

```json
{
  "version": 1,
  "request_id": "board-boot1-0001",
  "timeout_ms": 60000,
  "dry_run": false,
  "nodes": [
    {"id":"stand1","action":"stand","params":{},"after":[]},
    {"id":"head1","action":"head_move","params":{"pitch_rad":0.1,"yaw_rad":0.2},"after":["stand1"]},
    {"id":"speech1","action":"speak","params":{"text":"欢迎光临"},"after":["stand1"]},
    {"id":"down1","action":"lie_down","params":{},"after":["head1","speech1"]}
  ]
}
```

- version 固定整数1；request_id 为1–64位字母/数字/点/横线/下划线，以字母或数字开头。
- request_id 代表同一次业务请求。重传保持编号及正文一致；新的业务请求使用新的编号。
- timeout_ms 是实际开始执行后的总时间上限，100–120000毫秒；排队时间另在created_at/started_at显示。
- nodes 含1–32个节点；id唯一，after引用本任务节点，依赖图须无环。
- dry_run 默认为false；true执行校验和调度预览，节点结果带preview=true。
- after全部成功后，节点可开始；同一任务最多4个节点并行。重叠执行器资源的节点按提交顺序串行。
- 整个服务一次执行一个高层任务，后续任务排队；队列最多32个任务，持久记录上限512条。
- 全部任务结果写入本机SQLite。终态记录及编号去重保存24小时、上限512条；unknown记录保留至人工处理。开发板应持续使用唯一编号。
- 重启后保留编号去重记录；尚在排队的任务取消，已开始且未确认终态的任务标记unknown，等待现场核查。
- unknown结果保留请求/Goal线索，并暂停后续实际执行；任务受理和物理动作完成分别报告。

## 当前动作参数

| action | params | 说明 |
| --- | --- | --- |
| stand | {} | 必要时退出低功耗；任务报告及连续3条站立状态确认 |
| lie_down | {} | 官方协调趴下序列；任务报告及连续3条趴下状态确认 |
| safe_stop | {} | 官方正常停止序列 |
| wake | {} | 退出低功耗并观察系统完成转换 |
| sleep | {"duration_ms":500} | 本服务有限等待节点 |
| perform | {"preset":"WAVE"} | 从/catalog中选择完整官方预设；94个目录键 |
| speak | {"text":"你好"} | 1–500字符语音文本 |
| play_sound | {"name":"confirm"} | 已注册设备音效名 |
| head_move | {"pitch_rad":0.1,"yaw_rad":0.2,"duration_ms":3000} | 应用保守范围pitch±0.35、yaw±0.7弧度；100–10000ms |
| emotion | {"emotion_id":19,"duration_ms":1500} | 目录中的116个ID；1–30000ms；采用有限持有和清理 |
| light | {"mode":"BREATHING","red":0,"green":0,"blue":80,"brightness":100,"duration_ms":1500} | 颜色/亮度0–255；1–30000ms；6种官方灯效 |
| move | {"direction":"forward","distance_m":0.1} | forward/backward/left/right；应用范围0.01–0.5米 |
| rotate | {"angle_rad":0.2} | 应用范围±1.57弧度，绝对值至少0.01 |
| navigate | {"x":1,"y":0,"frame":"local","max_xvel":0.2,"stop_distance":0.2} | VLN会话；坐标±5米，local/global；限速0.01–0.3m/s，容差0.05–1米 |

这些数值范围是本接收服务的应用限制。实际动作仍遵循机器狗的状态、资源与场地约定。
参数化预设MOVE_PARAM/ROTATE_PARAM通过move/rotate表达。坐下表现选择SITUP。每项预设完整路径和资源占用以/catalog为准。
完整WAVE预设包含可选音频等资源，本服务一并预留；独立speak与该预设将按资源规则串行。head_move与speak使用不同资源，可同时执行。

## 返回数据

POST返回task_id、request_id、status、nodes等字段。以GET /tasks/{task_id}获取最终结果。

任务状态：queued、running、succeeded、failed、cancelled、unknown。
节点状态：pending、running、succeeded、failed、cancelled、unknown。
每个节点包含result或error，并记录started_at与finished_at（Unix秒）。
直接姿态操作已发出时，服务继续有界观察该操作的结果，再跳过后续节点；RCP任务通过官方取消接口结束并观察终态。

unknown表示结果待核查。现场确认机器人已空闲后，由操作人员POST `/tasks/{task_id}/resolve`，正文为 `{"verified_idle":true,"note":"现场已确认趴下、空闲，核查了原任务"}`。服务同时验证新鲜的空闲姿态及本地活动Goal，保存核查记录，将原任务结为failed。后续动作使用新的request_id提交。

## 开发板同学的最小实现

1. 取得狗的可达IP、9000端口和令牌。
2. GET /health，再带令牌GET /status、GET /catalog。
3. POST /tasks发送JSON，记录task_id。
4. 以约200–500ms间隔查询该任务，直到终态。
5. 网络重传沿用原request_id和正文，重连后先查询已有任务。

开发板可以使用任意具备HTTP客户端的语言；本工程负责狗端接收服务。

## 部署位置与运行

- 本次设备安装：`/userdata/vbot/apps/command-server-BkxOrw`。
- 日志：安装目录的 `server.log`；进程编号：`server.pid`。
- 状态库和令牌：`/userdata/vbot/command-server-state/`，服务升级保留此目录。
- 当前通过后台进程运行，退出电脑SSH后继续服务。整机重启后的启动方式如下；当前安装未配置开机自启。

设备端启动命令（已有实例运行时沿用现有实例）：

```bash
cd /userdata/vbot/apps/command-server-BkxOrw
nohup env -u PYTHONPATH -u AORTA_CORE_FFI_LIB \
  PYTHONNOUSERSITE=1 \
  ZENOH_SESSION_CONFIG_URI=/opt/vita/aorta/edu/edu_session.json5 \
  .venv/bin/python -u -m health_monitor.main --execute \
  --host 0.0.0.0 --port 9000 >>server.log 2>&1 </dev/null &
echo $! >server.pid
```

电脑端 `verify_device.ps1` 验证鉴权、真实状态、等待节点的并行依赖、取消与重传去重。站起/说话/趴下仅作为dry_run预览。真实动作组合需在现场进行后续联调。
