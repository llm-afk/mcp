# SIGLENT SDS1204X HD MCP

Windows + Python 3.12，stdio，SCPI TCP 5025。使用仓库根目录 requirements.txt。每次调用先查 *IDN?，仅接受型号和序列号匹配的设备。单个进程内串行访问。不要同时使用其他控制客户端写入设置。

在本目录新建 scope.local.json（Git 已忽略），填入实际地址与序列号。环境变量 SIGLENT_HOST、SIGLENT_SERIAL 优先。电脑有线接口需能到达仪器所在网段。

```json
{"host":"192.0.2.10","serial":"replace-with-device-serial"}
```

从本目录运行 `..\.venv\Scripts\python.exe -B server.py`。离线测试用 `..\.venv\Scripts\python.exe -B -m unittest discover -s tests`。

| 工具 | 用法 |
|---|---|
| sds_status | 读机型、时基、触发、四通道 |
| sds_channel | channel 为 C1 至 C4，可设置 display、scale_per_div、offset、coupling |
| sds_timebase | 可设置 seconds_per_div 和 delay_s |
| sds_edge | 设置 channel、level 和 slope（rise / fall / either），切换为边沿触发 |
| sds_acquire | status / run / stop / single / force。single 只布防，不等待触发 |
| sds_screenshot | 返回 PNG 图片及电脑保存路径 |
| sds_capture | 正常 YT 模式下导出单个已开启通道的 CSV 并计算统计值。start 从 0 开始，一次最多 100 万点 |

输出在 captures/，可用 SIGLENT_OUTPUT 更改。读取波形会临时修改并恢复 WAV 传输参数，不主动停机。多通道同帧或分段读取前先手动停止采集，结束后按需要恢复。运行中截图和 CSV 可能来自不同帧。时间列按记录中心加水平延迟计算，幅值按描述符中的增益、偏移和探头倍率计算。仅验证过普通模拟通道，不适用序列、滚动、FFT。通信中断时应先核对仪器状态再决定是否重试。

参考 [SIGLENT SDS 编程手册](https://siglentna.com/wp-content/uploads/dlm_uploads/2024/09/SDS2000X-HD_ProgrammingGuide_EN11G.pdf)。
