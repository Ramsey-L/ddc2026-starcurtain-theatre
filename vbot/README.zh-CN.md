# VBot JSON 指令接收服务

本项目在机器狗 S100 计算板运行 HTTP + JSON 接口，将开发板提交的动作任务转换为官方 Aorta SDK / RCP 操作。

- 开发板接入、动作参数和 JSON 示例：[INTEGRATION.zh-CN.md](INTEGRATION.zh-CN.md)
- 构建、运行与打包：[README-gateway.md](README-gateway.md)
- 当前部署位置：[deployment.json](deployment.json)
- 实机接口验证记录：[device-verification.json](device-verification.json)

入口为 `http://192.168.126.2:9000`。支持动作依赖、独立资源并行、共享资源串行、任务取消、结果查询及重传去重。

SDK 与设备版本按照 APP.json 锁定；默认运行打印离线计划，设备端显式传入 --execute 后启动服务。
