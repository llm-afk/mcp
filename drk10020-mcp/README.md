# DRK10020 USB MCP

按[根目录说明](../README.md)安装，默认使用虚拟环境中的 drk10020_sdk 0.3.0。仅外部开发时需要 DRK10020_SDK_DIR。运行 python -B server.py 通过 stdio 提供工具。每次调用核对型号并释放串口，退出不改变输出。

- inspect() 查找电源，inspect(port) 读取设定值和开关状态。
- set_target(port, voltage_v, limit_a) 设定并回读，电源已打开时需要显式允许 allow_live。返回的电压电流采样来自本次设定帧，不能当作稳定后的测量值。
- enable(port, expected_v, expected_limit_a) 核对面板后开输出，disable(port) 关输出。
- 写入超时后先检查面板，避免盲目重试。软件控制不能代替现场断电装置。
- sample(port, expected_v, expected_limit_a) 核对电压和限流，重发当前设定以获取 22 组采样和均值。该工具会发送控制帧。只查询面板请使用 inspect(port)。
