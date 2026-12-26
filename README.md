# mcp

## Windows 一键安装全部 7 个 MCP

准备 Git for Windows、Codex 和 64 位 Python 3.12（也支持 3.11 或 uv）。将项目放在纯英文路径，例如 `C:\work\mcp`，避免 TI 原生组件的路径限制。首次安装需要联网。

```powershell
git clone https://github.com/llm-afk/mcp.git
cd mcp
.\install.cmd
```

已克隆时双击根目录的 **install.cmd**。完成后重启 Codex。升级时先 `git pull --ff-only`，再运行同一脚本。

1. 校验两个本地 SDK 包，安装本仓库六个服务及独立的[测功机 MCP](https://github.com/llm-afk/dyno-bench-mcp)。测功机版本固定在 [requirements-all.txt](requirements-all.txt)。共用项目内的 `.venv`。
2. 逐项启动服务、握手并核对 44 个工具，不打开总线、不改电源、不连接调试目标。自检失败时不会写入 Codex 配置。
3. 更新当前用户的 `CODEX_HOME/config.toml`，默认在用户目录下的 `.codex`。首次修改已有文件时自动备份，重复执行不重复注册。保留已有环境变量、超时、其他服务及可用的独立测功机入口。同名禁用、远程或自定义命令会保留并提示。
4. 自动检查 SEGGER 和 TI 运行库。缺少时可选择下载并打开厂商安装向导，需要用户完成许可和系统授权。若下载页要求确认，请按厂商页面操作。设备驱动、示波器地址和台架专用 SDK 见下文。

| 入口 | 功能 |
|---|---|
| `install.cmd --no-pause` | 安装并注册所有服务，跳过厂商安装向导和暂停 |
| `py -3.12 tools/setup_usb.py --all` | 安装和验证全部服务，不写入 Codex |
| `.\.venv\Scripts\python.exe -I -B tools/check_all.py` | 仅启动自检和检查运行库 |
| `py -3.12 tools/setup_usb.py --codex` | 仅安装和注册 CANable、电源 |

## 服务列表

| 服务 | MCP 工具 | 启动命令（在子目录运行） |
|---|---|---|
| [CANable](canable-mcp/) | session、send、receive | `python -B server.py` |
| [DRK10020](drk10020-mcp/) | inspect、set_target、sample、enable、disable | `python -B server.py` |
| [J-Link](jlink-mcp/) | discover、session、read、write、control、inspect、firmware、channel | `python -B -m jlink_mcp` |
| [SIGLENT SDS1204X HD](siglent-scope-mcp/) | 状态、通道、时基、边沿触发、采集、截图、波形 CSV | python -B server.py |
| [Tektronix MSO44B](tek-scope-mcp/) | scope_status、scope_channel、scope_timebase、scope_edge、scope_acquire、scope_capture、scope_screenshot | `python -B server.py` |
| [XDS110](xds110-mcp/) | discover、session、read、write、control、inspect、firmware | `python -B -m xds110_mcp` |
| [测功机](https://github.com/llm-afk/dyno-bench-mcp) | 设备发现、绑定、只读采集、回放 | `python -B -m dyno_bench_mcp.server` |

## 仅安装 CANable 和 DRK10020

使用 Windows x64、Git 和 64 位 Python 3.12。打开 PowerShell 运行以下命令。已有仓库时直接在根目录执行最后一行。

```powershell
git clone https://github.com/llm-afk/mcp.git
cd mcp
py -3.12 tools/setup_usb.py --codex
```

脚本校验 [两个 SDK 离线包](sdk-wheels/)，创建或复用仓库的 `.venv`，安装 USB 服务依赖，检查 DLL 和协议，再启动两个 stdio 服务并验证工具列表。最后向当前用户的 Codex 配置追加缺少的服务，重启 Codex 生效。已有同名配置指向其他位置时会提示检查，不覆盖。省略 `--codex` 可只安装和测试。使用 Python 3.11 时改用 `py -3.11`。

- 无需额外的 SDK 目录。两份 SDK 直接从仓库安装。首次安装公共 Python 包需要网络，自动优先使用 uv，未安装 uv 时使用 pip。
- CANable 的数据接口需要 WinUSB，电源通过 USB 虚拟串口通信。设备驱动按电脑和硬件另行准备。自检不打开硬件，不发帧，不改变电源输出。
- 复测可执行 `.\.venv\Scripts\python.exe -I -B tools/check_usb.py`。仅安装 USB 服务时不需要 TI 或 SEGGER 软件。

## 手动安装 Python 依赖

在项目根目录运行以下命令准备 Python 环境。启动客户端时使用虚拟环境内解释器的绝对路径，并将工作目录设为对应子目录。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-all.txt
```

硬件依赖按服务单独准备。设备驱动、TI 和 SEGGER 运行库、SVD 需另行准备。

- [CANable](canable-mcp/) 和 [DRK10020](drk10020-mcp/) 使用仓库内的 0.3.0 SDK。完整安装已包含这两个包，可再运行快速安装命令注册到 Codex。
- J-Link 安装 SEGGER 软件。需要外设解析时设置 `JLINK_SVD_DIR`。J-Link 代码保留[原 MIT 许可](jlink-mcp/LICENSE)。
- 示波器分别在 `tek-scope-mcp/` 和 `siglent-scope-mcp/` 放置本机 `scope.local.json`，格式为 `{"host":"仪器 IP","serial":"仪器序列号"}`。也可分别使用 TEK_SCOPE_HOST / TEK_SCOPE_SERIAL 和 SIGLENT_HOST / SIGLENT_SERIAL。配置文件不随 Git 同步。
- 测功机的 WH6503 只读客户端随服务提供。其他设备按[台架说明](https://github.com/llm-afk/dyno-bench-mcp)准备独立 SDK 或指定 DYNO_SDK_ROOT，换机后重新核对串口和设备绑定。
- XDS110 自动查找 C、D 盘 ti 目录下的 UniFlash 和 CCS，也支持 XDS110_MCP_RUNTIME 指定安装目录。需要 TI DSS、Java 和驱动，详见[源码启动说明](xds110-mcp/README.md)。没有本地离线包时请直接使用 Python 入口。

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
