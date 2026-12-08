# Sophgo 产测工具 — 开发/部署说明

> **版本**: v1.1.0 | **日期**: 2026-12-08
> **面向产线操作员的完整使用手册**：[docs/desktop使用手册.md](docs/desktop使用手册.md)（扫描、DTS、接口测试、结果查询、FAQ）
> **适用产品**: SE9 (BM1688/CV186AH) / SE13 (CV84X6)
> **运行环境**: Windows 10/11（完全离线）

---

## 一、产品介绍

Sophgo 产测工具是一个 Windows 桌面程序，用于 SE9/SE13 系列产品的**整机接口功能测试**。工人在产线 PC 上双击运行 `.exe`，程序通过 SSH 连接被测设备（DUT），自动上传测试脚本并执行，根据脚本输出的**哨兵字符串**判定测试结果，结果存入本地数据库。

### 1.1 支持的硬件平台

| 产品线 | 芯片 | 测试脚本目录 |
|--------|------|-------------|
| SE9 | BM1688 / CV186AH | `platforms/SE9/scripts/` |
| SE13 | CV84X6 | `platforms/SE13/scripts/` |

### 1.2 DUT 网口角色

| 网口 | 角色 | IP 方式 | 产测用途 |
|------|------|---------|---------|
| **eth0** | 业务口 | DHCP（路由器分配唯一 IP） | **产测主用**，多设备并发 |
| **eth1** | 管理口 | **固定 192.168.150.1** | 产测辅用，单台直连调试 |

> ⚠️ 每个 DUT 的 eth1 都是相同的固定 IP `192.168.150.1`，**不可同时接路由器**（IP 冲突）。

### 1.3 离线运行

本工具**完全离线运行**，产线部署不依赖任何外网：

- 程序内部不含任何联网客户端，不会发起 HTTP/HTTPS 请求，也不上报数据；
- 测试脚本只使用 DUT 本地命令，运行时不执行 `curl` / `wget` / `apt-get` / `pip install`；
- 唯一的网络行为是**与 DUT 同网段的 SSH/SFTP 连接**（局域网内）；
- 打包后的 `.exe` 已内置 Python 解释器、PyQt5、paramiko 等全部依赖，产线 PC 无需联网、无需安装 Python。

因此产线只需保证：Windows PC 与 DUT 处于同一局域网（经产线交换机/路由器直连即可），路由器 WAN 口不接外网。

---

## 二、测试资源

### 2.1 硬件资源

| 资源 | 数量 | 用途 |
|------|------|------|
| Windows PC（测试机） | 1 台 | 运行产测工具 |
| 独立产线路由器/交换机 | 1 台 | DUT 与 PC 组网，**不与公司网互通** |
| 网线 | N+1 根 | N 台 DUT + PC 接路由器 |
| HDMI 显示器 + 线 | 1 套 | HDMI 接口测试（人工确认） |
| U 盘（USB 3.0） | 2 个 | USB 接口测试 |
| 母对母杜邦线 | ≥ 3 根 | SE13 Phoenix 端子跳线 |
| 3.5mm 耳麦（带麦克风） | 1 副 | 音频接口测试 |
| NVMe SSD | 1 块 | 硬盘测试（选配） |
| 4G/5G Dongle | 各 1 个 | 无线测试（选配） |

> Windows PC 参考：Windows 10/11, 4GB+ RAM, 以太网口。

### 2.2 软件资源

| 资源 | 说明 |
|------|------|
| `product_test.exe` | 本工具，双击运行 |
| `platforms/SE9/scripts/` | SE9 bash 测试脚本 |
| `platforms/SE13/scripts/` | SE13 bash 测试脚本 |

---

## 三、环境部署

### 3.1 设备连接拓扑

#### 方案 A：产线路由器组网（推荐，批量产线，多 DUT 并发）

```
┌───────────────────────────────────────────────┐
│  独立产线路由器 (隔离，不接公司网)              │
│                                               │
│   LAN1 ──→ SE9 DUT#1   eth0 (DHCP 唯一IP)     │
│   LAN2 ──→ SE9 DUT#2   eth0                   │
│   LAN3 ──→ SE13 DUT#3  eth0                   │
│   LANx ──→ Windows PC  网口 (同网段)            │
│                                               │
│   WAN 口 → 不接外网 (离线环境)                  │
└───────────────────────────────────────────────┘
```

- 每台 DUT 的 eth0 从路由器获取唯一 DHCP IP
- PC 可并发 SSH 连接多台 DUT
- 路由器的 WAN 口不接任何外网，保证离线

#### 方案 B：网线直连（单 DUT 调试/维修）

```
Windows PC                      一台 DUT
  网口: 192.168.150.223  ──直连──  eth1: 192.168.150.1 (固定)
```

- 无需路由器，一根网线即可
- PC 端 IP 固定为 `192.168.150.223`
- 每次只能连一台 DUT

### 3.2 DUT 端要求

DUT 出厂已烧录系统，产测前确认：
- **方案 A**: eth0 连产线路由器，获取 DHCP IP
- **方案 B**: eth1 直连 PC（固定 `192.168.150.1`）
- SSH 服务已开启（默认 `linaro` / `linaro`）
- `/data/` 有 ≥ 500MB 可用空间

### 3.3 Phoenix 端子跳线（SE13 专用）

测试前在 Phoenix 端子上插好以下跳线：

```
DO1 (Pin176) ──→ DI1 (Pin184)       GPIO 输出→输入
DO2 (Pin180) ──→ DI2 (Pin186)       GPIO 输出→输入
RS232 TX (Pin182) ──→ RS232 RX (Pin178)  串口回环
```

> ⚠️ **RTC 电池测试前务必断开所有跳线**，防止端子反向供电导致 RTC 异常。

**SE13 Phoenix 信号参考**：

| 信号 | GPIO | sysfs | Pin | 备注 |
|------|------|-------|-----|------|
| RS232 | UART4 | /dev/ttyS4 | 182(TX)/178(RX) | 跳线回环 |
| RS485 | UART2 | /dev/ttyS2 | 189/191 | 半双工，需双板 |
| CAN | GPIO78/83 | can0 | 14/16 | 需终端电阻或双板 |
| DI1 | GPIO0 | 480 | 184 | ← DO1 |
| DI2 | GPIO4 | 484 | 186 | ← DO2 |
| DO1 | GPIO5 | 485 | 176 | → DI1 |
| DO2 | GPIO1 | 481 | 180 | → DI2 |

**Phoenix 端子测试（`phoenix_check`）**：`test_phoenix.sh` 通过 Phoenix 端子把 CAN 与 RS232（`/dev/ttyS4`）、RS485（`/dev/ttyS2`）互连，先由 CAN 发帧、校验 232/485 收到的字节数，再由 232/485 发数据、校验 CAN 收包数，覆盖双向收发。该用例默认**关闭**（`test_case_config.ini` 中 `phoenix_check = 0`），接好端子跳线/转换器后由操作员在「外设自动检查」中勾选；通过输出 `QA_PASS_PHOENIX`，失败输出 `QA_FAIL_PHOENIX`。

### 3.4 DTS 配置流程

DTS 类型决定 DUT 该烧录哪一份设备树，测试前必须先选对。

1. **切换平台时弹窗**：在顶部下拉框从 `SE9` 切到 `SE13`（或反向）时，程序自动弹出「DTS 配置」窗口，要求选择该平台的目标 DTS 类型；启动时恢复上次平台不会弹窗，避免误触。
2. **右上角「DTS配置」按钮**：随时可重新打开该弹窗修改目标。
3. **栏位随平台变化**：
   - **SE9**：三栏 —— DTS 版本组 → 芯片类型（`bm1688` / `cv186ah`）→ 内存大小；必须先选版本才能选芯片，再选容量。
   - **SE13**：两栏 —— DTS 版本组 → 内存大小；SE13 只有 `cv84x6` 单芯片，故不显示芯片栏，减少误操作。
4. **测试前比对**：点击「开始测试」时，程序用目标 DTS 与已扫描设备的实际 DTS 逐台比对：
   - **一致**：提示「DTS 正常，可直接测试」后继续；
   - **有设备无法读取 DTS**：提示「N 台设备无法读取 DTS，已跳过比对，可直接测试」；
   - **不一致**：弹出三选一：
     - **配置并重启**：逐台写入目标 DTS，写入成功后设备重启；本轮**不会**开始测试，需等设备恢复后重新扫描；
     - **忽略并继续**：仅在状态栏留痕，按现状继续测试；
     - **取消**：中止本次测试。
5. **配置后重启**：写入 DTS 后设备必须重启才生效，程序不自动等待重连；提示等待约 **30 秒**后重新扫描并连接设备，再进行测试。

> 目标 DTS 按平台分别保存在本地设置中，切换平台不会串台。无 `dts_catalog.ini` 的平台不显示 DTS 配置入口。

### 3.5 SE13 平台说明

- `platforms/SE13/scripts/` **只包含接口功能测试脚本**（22 个，含 Phoenix 端子 `test_phoenix.sh` 与音频回环 `check_audio_all.sh` / `check_audio_loopback.sh`），不含性能/稳定性压测脚本，目录自包含（公共函数已内联，不再引用 `test_common.sh`）。
- **eth1（固定 `192.168.150.1`）**：单台直连调试时使用，PC 侧固定 `192.168.150.223`，脚本经该链路完成上传与 SSH 执行。
- **eth0（DHCP）**：批量产线测试时使用，必须接入产线路由器并取得同网段的局域网 IP（如 `192.168.1.x`），否则无法扫描/上传。
- 默认启用的测试项见 `platforms/SE13/config/test_case_config.ini`（USB / SSD / 网络 / eMMC / 4G / WiFi / 音频等接口项）。
- **音频回环（audio_check）**：`check_audio_all.sh` 依次执行 case_a（group1 mux）与 case_b（group2 直连），使用 `audio_test/ref/promise_16k_32bit_8ch_12s.wav` 参考音频做片内播放+录音比对，无需外接耳麦；总耗时约 30s。
- **选中即要求硬件在位（缺失判 FAIL）**：桌面端只执行被勾选/启用的用例；一旦用例被选中，4G 模块、WiFi 网卡、SSD、USB 存储等硬件缺失即判 **FAIL**（通常为接口识别问题），不再以 SKIP 放过。
- **SSD 裸盘会被自动分区/格式化**：`test_ssd.sh` 检测到无分区的 NVMe 裸盘时，会自动 `fdisk` 分区并 `mkfs.ext4` 格式化 `/dev/nvme0n1p1`，**该 SSD 上原有数据会被清空**；分区/格式化失败记录 FAIL 及原因。

### 3.6 OEM 号池与烧录（SE13 / SM13）

OEM/SN/MAC 由 `burn_oem.sh` 一次性写入。桌面版已对齐 Web 的**号池（pool）机制**，不再使用 `oem/*.ini` 模板：

**规则文件**：`platforms/SE13/oem/oem_rules.json`（纯 JSON，不依赖 PyYAML）

| 字段 | 说明 |
|------|------|
| `product_types` | 产品类型：`0x01` = SE13 S64-A0-A3-10；`0x16` = SM13（`module_type` 暂空，由操作员填写） |
| `fixed.vender` | 固定 VENDER（`SOPHGO`） |
| `dts_groups` / `default_dts` | DTS 分组与默认目标（与 `dts_catalog.ini` 一致） |
| `mac_prefix` | MAC 前缀（`E0`，导入时校验 12 位十六进制） |
| `reserve_ttl_seconds` | 号池占用超时（默认 600 秒，超时自动释放） |
| `csv_columns` | 号池列名（`sn0,sn1` / `mac0,mac1`） |

**号池数据（公开仓库只放样例）**

| 文件 | 用途 | 是否入库 |
|------|------|---------|
| `platforms/SE13/oem/sn_pool.csv` | 真实 SN 号池（本机放置） | ❌ 已在 `.gitignore` |
| `platforms/SE13/oem/mac_pool.csv` | 真实 MAC 号池（本机放置） | ❌ 已在 `.gitignore` |
| `platforms/SE13/oem/bindings*.csv` | 导出/归档的绑定记录 | ❌ 已在 `.gitignore` |
| `sn_pool.sample.csv` / `mac_pool.sample.csv` | 演示数据（`DEMO…` / `E0A5D0…`） | ✅ 仅样例 |

- 导入时**优先真实号池** `sn_pool.csv` / `mac_pool.csv`，不存在才回退到 `*.sample.csv`，保证新 checkout 与单元测试可直接运行。
- 导入后写入 `results.db` 的 `oem_sn_pool` / `oem_mac_pool`，按号唯一、可重复导入（幂等）。
- **真实 SN/MAC 属于生产数据，绝不提交到仓库**；产线把 CSV 放在 exe/repo 同目录的 `platforms/SE13/oem/` 下即可。

**界面与流程**

- 主工具栏「OEM烧录」：选择设备（扫描结果或手工 IP）、产品线（SE13/SM13）、产品类型、MODULE_TYPE、DTS_TYPE；从 SN/MAC 池各选一个未使用的号，预览后烧录。设备已有 SN 时默认拦截，必须勾选「强制重烧」。
- 「写入OEM」：测试面板勾选后选择**产品类型**；SM13 额外显示 `MODULE_TYPE` 输入框（必须填写）。烧录前读板上现有 OEM，已有 SN 则记 SKIP「本板已烧录」，勾选「强制重烧OEM」才继续。
- 自动产测：每台板走同一路径，从号池分配下一对 SN/MAC，烧录一次并写入绑定表。
- 烧录顺序与 Web 一致：`PRODUCT, VENDER, CHIP, HW_VERSION, PRODUCT_TYPE, MODULE_TYPE, DTS_TYPE, SN0, SN1, MAC0, MAC1`；每项执行 `burn_oem.sh <KEY> <VALUE>`，输出 `QA_PASS_OEM` 才算通过。
- 成功：号池行标记 `used`，写入 `oem_bindings`（result=`ok`）；失败/已有 SN 中止：释放 reservation，失败时记录 `result=fail`。
- `DTS_TYPE` 始终取「DTS配置」当前目标；未配置时回落到 `default_dts`。
- `burn_oem.sh` 已于 2026-12-08 同步 Web 新版（修复 SN0/SN1 回读校验键名与 MAC 十六进制归一）。

---

## 四、接口测试操作

### 4.1 启动程序

双击 `product_test.exe`：

```
┌──────────────────────────────────────────────┐
│ 产测工具 v1.0        平台: [SE9 ▾]  [设置]   │
├────────┬─────────────────────────────────────┤
│ 接口测试│                                     │
│ 结果查询│         扫描设备 + 配置测试 + 执行    │
└────────┴─────────────────────────────────────┘
```

### 4.2 扫描设备

1. 输入 IP 范围（默认 `192.168.150.1` ~ `192.168.150.254`，即 DUT eth1 管理链路网段；接产线路由器时改成路由器网段）
2. 确认 SSH 端口（22）、用户名（linaro）、密码（linaro）
3. 点击「扫描设备」

程序并发检测在线 DUT 并读取芯片、内存信息：

```
发现设备 (2 台)
┌────┬──────────┬──────────┬──────┬──────────┐
│ ☑  │ IP       │ 芯片     │ 内存 │ 平台     │
├────┼──────────┼──────────┼──────┼──────────┤
│ ☑  │ .101     │ bm1688   │ 16GB │ SE9      │
│ ☑  │ .103     │ cv84x6   │ 8GB  │ SE13     │
└────┴──────────┴──────────┴──────┴──────────┘
```

勾选要测试的 DUT。

### 4.3 选择测试项

按分组勾选/取消：

```
┌─ 烧录 ────────────────────────────┐
│ ☑ 烧录主板SN  ☑ 烧录设备SN       │
│ ☑ 烧录MAC     ☑ 烧录OEM         │
├─ 基础检查 ────────────────────────┤
│ ☑ 芯片型号  ☑ DDR容量  ☑ 固件版本 │
│ ☑ eMMC检查                       │
├─ 外设(自动) ──────────────────────┤
│ ☑ Phoenix   ☐ RS232   ☐ RS485   │
│ ☑ USB       ☐ 硬盘    ☑ 音频    │
├─ 外设(人工) ──────────────────────┤
│ ☐ LED  ☐ HDMI  ☐ 电源键  ☐ 复位键│
├─ 网络 ────────────────────────────┤
│ ☑ 以太网  ☐ 4G  ☐ 5G  ☐ WiFi    │
└──────────────────────────────────┘

☑ 写入OEM  产品类型: [0x01 SE13 S64-A0-A3-10 ▾]  MODULE_TYPE: [S64-A0-A3-10]  ☐ 强制重烧OEM   [ 开始测试 ]
```

- **写入OEM**：默认不勾选。勾选后选择产品类型（`0x01` SE13 / `0x16` SM13），程序从号池取下一对 SN/MAC 并逐项写入 `burn_oem.sh`；SM13 必须填写 `MODULE_TYPE`。板上已有 SN 时默认记 SKIP「本板已烧录」，勾选「强制重烧OEM」才继续。号池/规则说明见 [3.6](#36-oem-号池与烧录se13--sm13)。
- **外设(人工)**：执行时弹出确认对话框，工人在设备端确认

### 4.4 执行测试

点击「开始测试」后自动：SSH 连接 → **上传测试文件（始终最先执行）** → 按配置顺序执行其余项 → 清理测试文件（若启用，始终最后执行）→ 哨兵判定 → 结果入库。

> 上传固定最先、清理固定最后，与面板里的勾选顺序无关，保证全新 DUT 上脚本类测试项执行时 `/data/<platform>_test_files` 已就绪。
>
> 执行时**日志与测试项结果左右并排**显示；整批结束后弹窗提示「接口测试完成，全部通过」，有失败则列出 IP 与失败项。

```
DUT 192.168.1.101   ████████░░░░  67%  8/12
  ✅ upload_test_files       2.1s
  ✅ chip_type_check         0.3s
  🔄 phoenix_check          运行中...
  ⏳ usb_check               等待中

DUT 192.168.1.102   ██████░░░░░░  50%  6/12
  ✅ upload_test_files       2.3s
  ✅ chip_type_check         0.3s
  ❌ eth_check              10.1s
     失败: QA_FAIL_ETH: ping gateway failed
```

### 4.5 人工确认项

LED/HDMI/电源键/复位键/RTC 电池等检查项执行时弹窗：

```
┌─────────────────────────────┐
│  LED状态灯检查               │
│  请检查前面板状态灯是否点亮？  │
│  [ 通过 ]  [ 失败 ]  [ 跳过 ] │
└─────────────────────────────┘
```

### 4.6 结果判定

- ✅ 通过 → 绿色
- ❌ 失败 → 红色，悬停可见失败原因
- 🏁 全部结束 → 弹窗：全部通过 →「接口测试完成，全部通过」；有失败 → 列出 IP 与失败项

### 4.7 自动产测

工具栏「自动产测」复选框**默认勾选**。程序启动后自动按当前 IP 范围持续扫描，无需再点「扫描设备」；「停止自动产测」按钮或取消勾选即可退出。

> **有人值守模式**：自动产测不是无人值守工具。每轮测试结束后仍会弹出**模态**结果框，需要操作员点「确定」（或直接关闭窗口）后才会进入冷却/复测；LED/HDMI/电源键/复位键/RTC 等人工项会暂停并等待操作员确认（最长 30 分钟）。操作员离开期间自动循环会停在当前设备上，不会继续测试下一台。

流程（同一时刻只处理一台设备）：

```
启动 → 检查 DTS 目标
        ├─ 未配置 → 弹出 DTS 配置；取消则暂停并提示「未配置 DTS」
        └─ 已配置 → 循环扫描 IP 段
                     ↓ 发现设备
              连接并重新读取当前 DTS（不使用扫描缓存）
                     ├─ 一致 → 执行当前勾选的测试项 → 结果弹窗（模态）
                     │          → 操作员确认后冷却 5 秒 → 复测同一台
                     └─ 不一致 → 写入目标 DTS → 重启 → 等待设备重新上线
```

- **DTS 优先**：未配置目标 DTS 时不会扫描/测试；补齐目标后自动恢复。
- **串行**：DTS 检查、写盘、测试、人工确认、结果弹窗依次进行，忙碌时忽略新的扫描结果。
- **结果弹窗**：保持模态；`notify_test_finished`（冷却/复测）只在弹窗关闭后执行，X/Esc 关闭同样视为已确认，不会卡死循环。
- **人工确认项**：自动模式下仍会暂停等待操作员，确认后继续；LED/HDMI 等确认与 SN/MAC 文本输入等待上限均为 30 分钟，停止自动产测可立即打断。
- **复测**：结果弹窗关闭后冷却约 5 秒；设备仍在线则再次测试，直到操作员停止。
- **连续失败**：同一 IP 连续失败 3 次（DTS 读取/写盘错误或测试失败）会弹模态告警并**跳过该 IP**，继续处理下一台 SSH 可用设备；该 IP 从扫描结果中消失或重新开始自动产测后失败计数清零。
- **芯片守卫**：写入前以本轮重读的 DTS 芯片前缀为准；若与扫描缓存冲突，报「芯片信息不一致」并拒绝写入。
- **写入失败**：记录状态并跳过该设备，下一轮扫描自动重试；不会在未确认芯片时写盘。
- **重启等待**：写入成功后状态显示「等待设备重启」，由扫描循环在设备重新上线后继续。
- **停止**：停止自动扫描，并同时中止正在运行的测试/DTS 写入。
- **手动操作**：手动「扫描设备」仍然可用；点「开始测试」会先退出自动产测，避免两套流程同时占用设备。
- **看门狗**：自动流程处于忙碌状态超过 60 分钟（严格长于 30 分钟人工等待）会弹「自动产测超时」告警并停止自动产测，避免测试线程异常时静默停摆。

> 安全门禁与手动流程一致：目标类型必须存在于设备 `dts_tool` 清单、设备芯片必须与目标芯片一致；当前 DTS 读不到时本轮跳过，不猜测、不写盘。

#### 4.7.1 长时间运行的已知限制

- **结果库增长**：自动模式每轮写入 `test_runs` 与 `test_results`，长时间运行后 `results.db`（及 `-wal`）会持续增长；当前不做自动清理，建议定期归档/手动清理 `results.db`。
- **每轮上传测试文件**：`upload_test_files` 每轮都会通过 SFTP 重新上传，尚未做「上传一次」缓存，长时间运行会增加网络流量与板载存储写入。
- **多板公平性**：自动模式按用户选择优先复测同一块成功设备；除「连续 3 次失败跳过」外，不做多板轮转调度。


---

## 五、测试结果查询

- 按平台、DUT IP、日期范围筛选
- 双击记录查看每步耗时、输出详情与**失败原因**（PASS 绿 / FAIL 红 / SKIP 灰）
- 支持导出 CSV

结果存储：`<exe目录>/results.db` (SQLite)

---

## 六、软件设置

| 设置项 | 默认值 | 说明 |
|--------|--------|------|
| SSH 用户名 | linaro | DUT SSH 登录名 |
| SSH 密码 | linaro | DUT SSH 密码 |
| SSH 端口 | 22 | DUT SSH 端口 |
| 默认平台 | 上次选择 | 启动时默认平台 |
| IP 扫描范围 | 192.168.150.1~254 | DUT eth1 管理网段；接路由器时改路由器网段 |

---

## 七、配置文件说明

### test_case_config.ini（测试项开关）

`platforms/<name>/config/test_case_config.ini`：
```ini
[SE9_interface_test]
chip_type_check = 1    ← 1=启用, 0=禁用
rs232_check = 0         ← 无 RS232 外设时禁掉
```

### script_cmd_cfg.ini（命令与哨兵）

`platforms/<name>/config/script_cmd_cfg.ini`：
```ini
[ETH]
exec_cmd = "./test_eth.sh"
pass_flag = QA_PASS_ETH
fail_flag = QA_FAIL_ETH
case_timeout = 120
```

---

## 八、常见问题

| 现象 | 可能原因 | 解决 |
|------|---------|------|
| 扫描不到设备 | eth0 未接路由器 / IP 不在范围 | 确认 eth0 连产线路由器、DHCP 已获取 |
| 多台同时连不通 | 误接了 eth1（IP 相同冲突） | 改为 eth0 接路由器 |
| SSH 连接失败 | 用户名/密码错误 | 确认 linaro/linaro |
| 上传失败 | /data/ 空间不足 | `df -h`，清理 /data/ |
| Permission denied | chmod 未生效 | 程序自动重试 chmod +x |
| RS232 失败 | TX↔RX 跳线松动 | 重插 Pin182↔Pin178 |
| GPIO 失败 | DO→DI 跳线未接 | 确认 DO1→DI1, DO2→DI2 |
| RS485 失败 | SE13 半双工 | 需 2 台对测 |
| CAN 失败 | 缺终端电阻 | 加 120Ω 电阻或双板对测 |
| 音频失败（SE13） | 回环声卡未注册 / 参考音频缺失 | 确认 `group1_loopback`、`group2_loopback` 存在，`audio_test/ref/*.wav` 已上传；SE13 无需耳麦 |
| 4G/WiFi/USB 存储/SSD 失败 | 选中该用例但硬件缺失或未识别 | 该用例选中即要求硬件在位，缺失判 FAIL；检查模块插接、驱动与 `lsusb`/`lspci`/`lsblk` 枚举 |
| SSD 测试前提示格式化 | NVMe 为裸盘（无分区） | `test_ssd.sh` 会自动分区并 `mkfs.ext4`，**SSD 数据会被清空**，请勿使用有数据的盘 |

---

## 九、构建打包

> ⚠️ PyInstaller 不支持跨平台打包。**打包 Windows .exe 必须在 Windows 10/11 上执行**。

### 9.1 环境准备

在 Windows 打包机上安装：

1. **Python 3.8+**（推荐 3.10）：https://www.python.org/downloads/
   - 安装时勾选 "Add Python to PATH"
2. 验证安装：
   ```cmd
   python --version
   pip --version
   ```

### 9.2 准备项目文件

将整个 `desktop/` 目录复制到 Windows 打包机，目录结构需保持：

```
desktop/
├── main.py
├── app/           ← 所有 Python 源码
├── platforms/     ← 测试脚本 + 配置
│   ├── SE9/
│   │   ├── config/    ← test_case_config.ini + script_cmd_cfg.ini
│   │   └── scripts/   ← 测试 bash 脚本
│   └── SE13/
│       ├── config/
│       ├── oem/       ← oem_rules.json + 号池样例（真实号池本地放置，不入库）
│       └── scripts/
├── build/
│   └── product_test.spec    ← PyInstaller 配置
└── requirements.txt
```

> **重要**: 打包前确认 `platforms/SE9/config/` 和 `platforms/SE13/config/` 中的 `test_case_config.ini` 已按产线需求配置好（哪些测试启用/禁用）。

### 9.3 安装依赖 + 打包

在 `desktop/` 目录下打开命令提示符（cmd）或 PowerShell，执行：

```cmd
:: 1. 安装 Python 依赖
pip install -r requirements.txt

:: 2. PyInstaller 打包（在项目根目录 desktop\ 下执行）
pyinstaller build\product_test.spec --clean -y

:: 3. 验证产物
dir dist\
```

### 9.4 产物说明

打包完成后在 `desktop/dist/` 生成：

```
dist/
├── product_test.exe       ← 主程序（双击运行）
└── platforms/             ← 自动复制（测试脚本+配置）
    ├── SE9/config/
    ├── SE9/scripts/
    ├── SE13/config/
    ├── SE13/oem/
    └── SE13/scripts/
```

### 9.5 分发到产线

将整个 `dist/` 目录复制到产线 Windows PC 即可。**不需要安装 Python 或其他依赖**。

产线目录建议：
```
C:\sophgo_factory_test\
├── product_test.exe
├── platforms\
│   ├── SE9\...
│   └── SE13\...
└── results.db          ← 首次运行自动生成
```

### 9.6 常见打包问题

| 现象 | 原因 | 解决 |
|------|------|------|
| `paramiko` not found | 未安装依赖 | `pip install -r requirements.txt` |
| `PyQt5` import error | PyQt5 安装不完整 | `pip install PyQt5 --force-reinstall` |
| exe 运行闪退 | 缺依赖或代码异常 | 将 `console=False` 临时改为 `console=True` 重新打包，查看控制台错误日志 |
| `ModuleNotFoundError: PyQt5` | PyInstaller 未收集 PyQt5 | 重新打包（spec 已用 `collect_submodules` 修复）|
| 缺少 `platforms/` 目录 | exe 不在 `dist/` 子目录 | 确认 exe 与 `platforms/` 在同一目录 |
| exe 体积过大 (~80MB) | PyQt5 自带 Qt 库 | 正常现象；可用 UPX 压缩 |
| Windows Defender 拦截 | 未签名 exe | 点击"更多信息"→"仍要运行" |
| `__pycache__` 打包进 exe | 开发残留 | 打包前删除 `__pycache__` 目录 |

---

## 十、版本历史

| 版本 | 日期 | 说明 |
|------|------|------|
| v1.0.0 | 2026-11 | 初始版本，支持 SE9/SE13 接口测试 |
| v1.1.0 | 2026-12-08 | OEM 烧录对齐 Web 号池：产品类型 0x01/0x16、SN/MAC 池占用与绑定、真实号池不入库、已有 SN 拦截与强制重烧 |

---

## 十一、参考资料

| 文档 | 说明 |
|------|------|
| SE13 产品用户指导手册 | 硬件规格与接口定义 |
| SE9 产测指导 v3 | SE9 产测流程参考 |
| product_test | https://github.com/Xuan-yangyi/product_test |