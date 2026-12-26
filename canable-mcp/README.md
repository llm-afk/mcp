# CANable MCP

使用 Python 3.11、已安装的 canable 0.1.4（WinUSB）和 mcp.server.fastmcp。以 stdio 启动 python -B -X utf8 server.py。每个服务进程管理一条连接，退出时释放设备。不要与其他工具同时占用同一个适配器。

- session(action="list") 枚举设备。多设备时显式选择 serial。
- session(action="open", bitrate=1000000, data_bitrate=None, channel=0, serial=None, one_shot=True) 使用 bit/s，经典 CAN 可省略数据速率。正常模式会参与总线 ACK。
- send(can_id, data_hex, extended=False, fd=False, brs=False) 发送一帧，ID 为整数，数据为十六进制字符串，长度按实际字节数指定，不补齐。经典远程帧另设 remote=True 和 remote_dlc。submitted 只表示已提交。
- receive(count=1, timeout_ms=200, can_id=None, extended=None) 在总时限内取最多 256 帧，超时返回已有帧。ID 过滤会消费不匹配帧，skipped 为跳过数。events 保留错误，最多 16 条。device_us 是 32 位设备时标，host_ns 是主机单调时钟。收到的可能是已经排队的旧帧。
- session(action="close") 关闭设备。

只收发原始帧。调用方负责处理应答关联、业务超时和重发。
