# CANable MCP

按[根目录说明](../README.md)安装。服务通过同目录 canable.py 适配随仓库提供的 canable_sdk 0.3.0（WinUSB）。以 stdio 启动 python -B -X utf8 server.py。每个服务进程管理一条连接，退出时释放设备。不要与其他工具同时占用同一个适配器。

- session(action="list") 枚举设备。多设备时显式选择 serial。
- session(action="open", bitrate=1000000, data_bitrate=None, channel=0, serial=None, one_shot=True) 使用 bit/s，经典 CAN 可省略数据速率。正常模式会参与总线 ACK。
- send(can_id, data_hex, extended=False, fd=False, brs=False) 发送一帧，ID 为整数，数据为十六进制字符串，长度按实际字节数指定，不补齐。当前 SDK 仅支持发送数据帧，拒绝远程帧。submitted 只表示已提交。
- receive(count=1, timeout_ms=200, can_id=None, extended=None) 在总时限内取最多 256 帧，超时返回已有帧。ID 过滤会消费不匹配帧，skipped 为跳过数。events 保留错误，最多 16 条。host_ns 是主机单调时钟。当前 SDK 不提供 device_us 和 ESI，返回 null。收到的可能是已经排队的旧帧。
- session(action="close") 关闭设备。

只收发原始帧。调用方负责处理应答关联、业务超时和重发。
