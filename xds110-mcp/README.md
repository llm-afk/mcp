# XDS110 MCP 0.1.4 · F28035

本服务 面向 Windows x64、XDS110 和 F28035 调试流程。使用 CCS DSS 原生引擎，复用一个常驻进程和目标会话。公开仓库只包含源码。请准备 TI CCS/DSS、Java 和 XDS110 驱动。

## 公开源码启动

在英文路径下安装 Python 3.11 及支持 F28035 的 CCS。设置 XDS110_MCP_RUNTIME 指向同时包含 ccs_base 和 jre 的 CCS 目录。进入 xds110-mcp 后运行以下命令。

~~~powershell
python -m pip install .
python -m xds110_mcp --doctor
python -m xds110_mcp
~~~

## 本地离线包启动（仅适用于另有 vendor 目录的环境）

将本地离线包放在英文目录后运行以下命令。首次启动在仓库内准备依赖，后续启动复用。可使用带空格的路径；旧 TI 原生组件不支持中文路径，启动器会提前给出明确提示。建议使用 `C:\work\xds110-mcp` 或桌面的英文目录。

```powershell
.\setup.cmd
.\start.cmd --doctor
```

无需预装 Python、Java 或 CCS。所有离线依赖在 `vendor`，有 SHA256 清单，TI 归档分为 32 MiB 分片。首次部署按清单校验并解包到 `.runtime`。Python 依赖已预装，首次启动不运行 pip、不联网，不使用 Git LFS。

如果已接入的 XDS110 驱动异常，启动器会使用包内签名驱动并弹出 Windows UAC。系统管理员授权由 Windows 要求。驱动已经正常时直接运行。未连接探针时也可以完成软件部署。显式修复驱动可运行 `setup.cmd -DriversOnly`。

`mcp-config.json` 在首次 setup 后生成，包含当前 clone 路径，可复制到支持 `mcpServers` 的客户端。准备好环境后，客户端直接运行仓库内的 `.runtime\python\python.exe -B -m xds110_mcp`，跳过每次启动时的安装和驱动检查。`start.cmd` 仍支持手动启动。移动仓库后重新执行 `setup.cmd`，并同步客户端路径。已有驱动时也可使用 `.\setup.ps1 -SkipDrivers` 更新路径。MCP 以 stdio 通信，准备信息写 stderr。

运行需要 Windows 10/11 x64。当前没有 Linux、macOS 或 Windows ARM64 离线包。新电脑需要允许执行本仓库内的程序及安装 USB 驱动。

## 调试接口

| 工具 | 功能 |
| --- | --- |
| discover | 检查私有运行库、枚举 XDS110 USB，不连接 CPU |
| session | open / status / close，返回本次 session_id |
| read | 批量读内存、CPU 寄存器、C 全局变量及字段 |
| write | 显式暂停后的内存、寄存器写入和可选读回 |
| control | halt / resume / reset / step / wait / 硬件断点 / Flash 仿真启动 |
| inspect | 符号地址、目标支持的断点类型 |
| firmware | 校验符号、比对 BIN、备份、指定扇区烧录并校验 |

除了 discover，参数统一放在 `request`。字段用 Pydantic 严格联合模型校验。每次目标操作必须带有效 session_id。所有操作共享锁，Flash 或连接超时不自动重试，未知完成状态会使会话失效。目标断连返回 `TARGET_DISCONNECTED` 并清除会话、符号验证与项目标记；调用方需重新 open。

### 配置项目

profiles/mc.json 默认支持 ADM32F036 的实时内存读取和 APP 操作，无需先构建特定版本。调试 C 变量时，复制为 profiles/local-profile.json，在 symbols 中指定与目标程序匹配的 OUT 文件，路径相对该 JSON。加载后先执行 verify_symbols。已有本地配置仍会保留。

CCXML 选择目标，调试实现不固定 XDS110 序列号或项目内存布局。本分支只封装 F28035 所需的设备、外设描述和烧录算法，同时保留 DSS 动态查找核心/驱动所需的公共目录。不包含其他芯片的完整支持包。

`connection="polite"` 尊重目标 DBGM，可能返回 `-1133`。`connection="live"` 显式选择普通实时内存访问，禁用 halt-on-connect 和 reset-on-connect。两种模式都要求该核心在 CCXML 中明确配置空 GEL File，避免 TI 默认 GEL 在连接时复位。`configured` 按调用方的原始 CCXML/GEL 执行，回调可能复位或初始化硬件。

**C28x 的 address 和 count 使用 16 位 word。** `width=32,count=2` 读取 4 个地址单位，共 8 字节。页 0、页 1 分开检查。字节寻址芯片使用 `address_unit_bits=8`。

### 调用示例

```json
{"request":{"action":"open","profile":"C:/work/xds110-mcp/profiles/mc.json","connection":"live"}}
```

运行中读 GPIO 内存

```json
{"request":{"session_id":"返回的 ID","consistency":"live","items":[{"kind":"memory","page":1,"address":28550,"count":1,"width":16}]}}
```

查看目标中已采集的 1024 个浮点样本是否变化，先取摘要，再按峰值下标缩小读取范围。下面的地址仅作参数演示，实际使用前核对本次固件对应的缓冲区地址和类型。

```json
{"request":{"session_id":"返回的 ID","consistency":"halted","items":[{"kind":"memory","page":1,"address":38912,"count":1024,"width":32,"encoding":"float32","output":"summary"}]}}
```

- 默认 `encoding="uint"`、`output="values"`，保持原有返回。补码整数选 `int`，IEEE 754 单精度选 `float32` 和 `width=32`。遇到 NaN 或 Inf 会返回 `NONFINITE_FLOAT`，可读无符号原始位。
- `summary` 返回数量、首尾、最小值、最大值、峰峰值、首次极值下标和相邻值变化次数。下标从 0 开始，C28x 的 32 位元素下标 i 对应起始 word 地址加 2i。`changes=0` 表示这组读数相同。摘要减少返回给客户端的数据量，目标仍会读取全部指定样本。
- 按地址递增排列相邻内存项，服务自动合并同一区域的 RAM 或 Flash 读取，合并后最多 4096 个地址单位。每项按各自宽度和字节序拆回原顺序。外设、跨页、重叠、重复、间隔和跨区域项保持分开读取。运行态读不保证原子快照，波形比较宜用固件已冻结的缓冲区。

显式暂停后校验当前 OUT/ELF，再按 TI 符号信息读变量

```json
{"request":{"session_id":"返回的 ID","action":"halt"}}
{"request":{"session_id":"返回的 ID","action":"verify_symbols"}}
{"request":{"session_id":"返回的 ID","consistency":"halted","items":[{"kind":"register","name":"PC"},{"kind":"variable","name":"motor_profile.pole_pairs"}]}}
{"request":{"session_id":"返回的 ID","action":"resume"}}
```

读取 C 变量使用 `global.member[index]`，结果保留 TI 的格式化字符串。文件静态变量能否按文件限定名解析取决于 TI 符号文件。可用 inspect 解析链接符号，再用 memory 读取原始数据。指针解引用、任意 GEL 表达式、函数调用不在此接口内。

符号默认要求本会话中 TI 的 `verifyProgram(OUT/ELF)` 成功。仅载入符号不建立映像匹配证据。复位、Flash 修改、连接丢失使证据失效。调查不匹配映像时可显式指定 `require_match=false`，返回仍会标记实际匹配状态。

固件只接受明确地址的裸 BIN。program 要求 CPU 已暂停、文件 SHA256 可选核对、目标内存可写、BIN 完整覆盖所有选定的擦除扇区。部分扇区映像在访问目标前返回 `PARTIAL_SECTOR`，需先生成覆盖完整扇区的映像并确认其内容。profile 中的 Flash 区域必须如实描述完整擦除扇区；同一扇区的所有区域均需可写并被映像覆盖。当前 MC profile 仅允许 APP 的 F/G/H，配置 E、下载区和 Boot 不允许 program。烧录包含 TI 校验和完整 BIN 读回。运行是独立的 control。

BIN 比对和备份默认 `consistency="halted"`，要求调用方先暂停。运行态调查可显式选 `live`，C28x 在某些 Boot ROM/临界状态下的读回可能不可靠。权威备份与烧录验收采用暂停读回。MC 例子将 JTAG TCLK 明确配置为本机实测通过的 5.5 MHz。

```json
{"request":{"session_id":"返回的 ID","action":"program","path":"C:/work/app.bin","address":4096000,"sectors":["FlashSectorH","FlashSectorG","FlashSectorF"]}}
{"request":{"session_id":"返回的 ID","action":"flash_boot","run":true}}
```

MC 的 flash_boot 按 TI F28035 仿真启动约定读写 RAM 的 EMU_KEY/EMU_BMODE，读回后复位并在明确指定 run 时运行。其他芯片使用自己的启动流程与 profile，不能照搬这两个地址。

内存访问遵守 profile 区域。MC profile 在暂停、运行控制、烧录前检查六路 PWM 引脚。目标运动时应使用 Axis 的 CAN 遥测。暂停 CPU 不保证外设或 DMA 停止。

## Python API 与检查

```python
from xds110_mcp.service import Debugger
from xds110_mcp.models import Open, ReadRequest, SessionOp

debug = Debugger()
try:
    opened = debug.session(Open(action="open", profile="profiles/mc.json", connection="live"))
    sid = opened["session_id"]
    result = debug.read(ReadRequest(session_id=sid, items=[
        {"kind":"memory", "address":28550, "count":1, "page":1, "width":16}
    ]))
    print(result)
finally:
    debug.close()
```

仓库内的离线回归使用标准库 unittest 与模拟后端，不连接探针。完成 setup 后可运行：

```powershell
.\.runtime\python\python.exe -B -m unittest discover -s tests -v
```

离线测试覆盖完整与部分扇区映像、受保护区域、烧录读回不匹配、断连、清理失败、符号文件在连接期间变化和内存宽度/字节序转换。

历史实机回归与性能测量脚本在工具仓库外运行。实机回归覆盖 stdio MCP 握手与七个工具、变量/寄存器、相同值的 RAM/SP 写入、硬件断点、单步、BIN 比对、仅 APP 烧录和从 Flash 复位运行。实机烧录前后暂停备份确认配置 E 与 Boot 一致。F28035 的 Flash 算法直接包含在 TI 归档中，program 前检查其存在。以下实机记录对应原验证版本，本次边界修复尚未进行实机回归。

## 性能迭代

2026-11-14，当前 Windows 电脑、XDS110、ADM32F036、APP 246，单个常驻 DSS 进程，关节失能。下表为 Python API 主机往返中位耗时。变量各 40 次，内存各 12 次，48 KiB 比对各 4 次，均先预热。

| 操作 | 0.1.0 | 0.1.1 |
| --- | --- | --- |
| 读 1 个变量 | 1.82 ms | 1.47 ms |
| 读 8 个变量 | 9.92 ms | 7.28 ms |
| 读 1024 个 word | 20.62 ms | 13.00 ms |
| 读 4096 个 word | 75.62 ms | 46.29 ms |
| 比对 48 KiB APP | 637.52 ms | 279.24 ms |

0.1.1 把批量读取合成一次 IPC 请求，原生大块数组直接交给 Java JSON 库，DSS 内存分块从 256 调整为 4096 个地址单位。APP 比对耗时降低约 56%。首次连接的 TI 初始化仍约 6–10 秒，后续请求复用该连接。

0.1.2 针对 F28035 裁剪运行包，去掉其他芯片的设备/外设数据库和烧录组件，并把 Python 依赖改为预装归档。首次准备避免了全芯片数据库解包和 pip 安装。

在同一台 Windows 电脑的全新浅 clone 中，屏蔽系统 Python / Java / CCS 环境后，完整首次 setup 为 **9.6 秒**（此前全家族包为 53.5 秒），后续 `start.cmd --doctor` 约 1.9 秒。当前离线依赖工作文件约 **165.1 MiB**，初版为 312.5 MiB；不含 Git 历史和解包后的 `.runtime`。浅 clone 本身约 9.9 秒，网络下载耗时不包括在 setup 内。

该独立 clone 已通过七个 stdio MCP 工具、硬件断点实际触发、单步、变量与寄存器读写、APP 247 烧录 / 完整读回 / 复位运行。配置 E 与 Boot 烧录前后保持一致，加载模块记录确认 TI DLL 来自该 clone 的私有运行库。USB 枚举与驱动缺失分支另有项目外检查。

当前实机为 XDS110 + ADM32F036 的 F28035 兼容调试配置。其他探针、芯片和全新 Windows 电脑上的 UAC 驱动安装尚未实机验证。

## 0.1.4 离线验证

```powershell
& .\.runtime\python\python.exe -B -m unittest discover -s tests
& .\.runtime\python\python.exe -B tests\test_read_plan.py
```

离线假后端下，32 个连续 16 位 RAM 字段从 32 次 DSS 读请求合并到 1 次，原先和现在均为一次进程间请求。单项 4096 个递增 word 的紧凑 JSON 由 19498 字节降至摘要的 286 字节。48 KiB 读回值转字节在本机的中位耗时由 2.329 ms 降至 0.335 ms，按七组、每组三十次测试。以上数据不计真实探针传输，新增功能尚未进行板上实测。

## 维护依赖

`tools/build_vendor.py --ccs <CCS目录> --python-runtime <已准备的私有Python目录>` 从维护机生成离线包。维护机按照 `vendor/requirements.lock` 准备 Python 依赖；运行包保留 TI 软件清单及 Python、Java、依赖的许可文件。升级依赖后重新生成 SHA256 清单，并执行离线部署与实机回归。同事使用运行包时无需构建这些依赖。
