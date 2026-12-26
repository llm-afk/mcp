# mcp

六个独立的 stdio 服务，共用一个 Git 仓库。面向 Windows x64 和 Python 3.11。按需启动，每个服务一个进程。各子目录保留各自的依赖说明、配置示例和许可信息。

| 服务 | MCP 工具 | 启动命令（在子目录运行） |
|---|---|---|
| [CANable](canable-mcp/) | session、send、receive | `python -B server.py` |
| [DRK10020](drk10020-mcp/) | inspect、set_target、sample、enable、disable | `python -B server.py` |
| [J-Link](jlink-mcp/) | discover、session、read、write、control、inspect、firmware、channel | `python -B -m jlink_mcp` |
| [SIGLENT SDS1204X HD](siglent-scope-mcp/) | 状态、通道、时基、边沿触发、采集、截图、波形 CSV | python -B server.py |
| [Tektronix MSO44B](tek-scope-mcp/) | scope_status、scope_channel、scope_timebase、scope_edge、scope_acquire、scope_capture、scope_screenshot | `python -B server.py` |
| [XDS110](xds110-mcp/) | discover、session、read、write、control、inspect、firmware | `python -B -m xds110_mcp` |

## 安装

在项目根目录运行以下命令准备 Python 环境。启动客户端时使用虚拟环境内解释器的绝对路径，并将工作目录设为对应子目录。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

硬件依赖按服务单独准备。仓库不分发设备驱动、厂商运行库、SVD 和私有 SDK。

- CANable 使用 canable-sdk 0.1.4 的 WinUSB 接口，需能导入 `canable` 并提供 list_devices、open_can 和 Frame。
- DRK10020 使用 drk10020_sdk 0.3.0。安装到解释器，或将 `DRK10020_SDK_DIR` 指向含该包的目录。两个 USB 服务均按需加载 SDK，离线测试无需接设备。
- J-Link 安装 SEGGER 软件。需要外设解析时设置 `JLINK_SVD_DIR`。J-Link 代码保留[原 MIT 许可](jlink-mcp/LICENSE)。
- 示波器设置 `TEK_SCOPE_HOST` 和 `TEK_SCOPE_SERIAL`，也可使用本地 scope.local.json。
- XDS110 需要 TI CCS/DSS 和驱动，详见[源码启动说明](xds110-mcp/README.md)。没有本地离线包时请直接使用 Python 入口。

## 旧接口迁移

| 服务 | 旧调用 | 新调用 |
|---|---|---|
| CANable | list_devices / connect / disconnect | session 的 action 分别为 list / open / close，open 需要 bitrate |
| DRK10020 | detect / settings | inspect() / inspect(port="COM3")，枚举结果在 devices 数组 |
| 示波器 | scope_waveform(channel="CH1") | scope_capture(channels=["CH1"], output="csv")，结果按通道分组，连续采集会短暂停止再恢复 |

迁移后重启客户端中的 MCP 进程并刷新工具列表。调试器保留工具名和请求结构。等待硬件访问权的调用在进入工作线程前排队，取消排队请求不会触发后续设备操作。已经发出的写入、上电、烧录等操作可能完成，超时后先核对状态，勿自动重发。电源 sample 会发送控制帧，读取面板用 inspect。

## 离线验证

以下基准覆盖原有五个服务。鼎阳服务的独立离线测试见 [使用说明](siglent-scope-mcp/)。

```powershell
python -B tools/test_contract.py
foreach ($service in 'jlink-mcp','tek-scope-mcp','xds110-mcp') {
    Push-Location $service
    try { python -B -m unittest discover -s tests } finally { Pop-Location }
}
python -B tools/bench.py --count 100
```

基准使用真实 MCP 客户端和独立 stdio 进程，设备调用由模拟后端替代。CANable 和电源执行枚举，调试器执行 discover，示波器查询采集状态。每项预热 5 次后串行测 100 次。工具大小按紧凑 UTF-8 JSON 计算。下表是一次 Windows 本机对照，不含冷启动、USB 往返和硬件吞吐，系统负载会影响延迟。

| 服务 | 工具数 | 描述字节 | 中位数 ms | P95 ms |
|---|---:|---:|---:|---:|
| CANable | 5 → 3 | 1998 → 1798 | 0.850 → 0.822 | 1.031 → 1.035 |
| DRK10020 | 6 → 5 | 2075 → 1741 | 2.691 → 0.822 | 3.496 → 1.045 |
| J-Link | 8 → 8 | 42674 → 39240 | 0.909 → 1.206 | 1.245 → 1.832 |
| 示波器 | 8 → 7 | 4407 → 3798 | 0.944 → 0.884 | 1.335 → 1.106 |
| XDS110 | 7 → 7 | 11316 → 10487 | 0.792 → 0.833 | 1.583 → 1.327 |

合计 34 → 30 个工具，描述减少 8.7%。本轮电源枚举耗时下降，J-Link 单次调用耗时上升。公开版可以复测当前值，旧基线来自整理前的本地源文件。
