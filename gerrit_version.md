# gerrit_version.md — 桌面产测工具变更记录

> 版本：v1.1.0　日期：2026-12-08
> 适用：`product_test_desktop`（Windows 桌面产测工具，PyQt5）
> 基线：v1.0.0（SE9/SE13 接口测试初版）

---

## 一、需求（REQ）

| 编号 | 需求 | 状态 |
|------|------|------|
| REQ-001 | 选择平台时弹出 DTS 配置（SE9 三栏：版本/芯片/内存；SE13 两栏：版本/内存）；右上角常驻「DTS配置」按钮 | ✅ |
| REQ-002 | 扫描显示每台设备当前 DTS；开始测试前比对；不一致可「配置并重启」，重启后人工重新扫描测试 | ✅ |
| REQ-003 | SE13 平台与 Web 版对齐（测试项/分组/脚本/配置/哨兵），只保留接口测试脚本 | ✅ |
| REQ-004 | 桌面版可完全离线运行；移除内网信息；选中但缺失的硬件判 FAIL；空 SSD 自动分区+格式化 | ✅ |
| REQ-005 | SE13 网络测试适配桌面拓扑：eth1 上传链路只读，eth0 自动配置可用局域网 IP 并在退出时恢复 | ✅ |
| REQ-006 | Phoenix 端子测试对齐 Web：新增 `test_phoenix.sh`（CAN ↔ RS232/RS485 双向），默认关闭，哨兵 `QA_PASS_PHOENIX` / `QA_FAIL_PHOENIX` | ✅ |
| REQ-007 | OEM 模板机制：`platforms/<平台>/oem/*.ini`、界面模板下拉框、逐项 `burn_oem.sh <key> <value>`、`DTS_TYPE` 跟随 DTS 目标（**已由 REQ-009 取代**） | ✅ |
| REQ-008 | 自动产测：启动后持续扫描，逐台检查/写入 DTS 并测试；同一台设备冷却后复测；停止按钮可中止扫描与测试 | ✅ |
| REQ-009 | OEM 烧录对齐 Web 号池：`oem_rules.json`（`0x01` SE13 / `0x16` SM13）、SN/MAC 池占用/释放/绑定、样例与真实号池隔离（真实数据不入库）、已有 SN 拦截 + 强制重烧、工具栏「OEM烧录」弹窗、测试/自动模式按产品类型烧录 | ✅ |

---

## 二、主要改动

### 1. DTS 配置（新增）

| 文件 | 说明 |
|------|------|
| `app/models/dts_catalog.py` | 解析 `platforms/<平台>/config/dts_catalog.ini`；类型串 `<chip>_<group>_<size>`；`config-` 前缀归一 |
| `app/models/dts_manager.py` | `dts_tool` 输出解析、命令构建、单台写入、批量 `QThread`；**非 root 用 `sudo -k -S` 保证密码不被当成序号** |
| `app/dialogs/dts_config_dialog.py` | SE9 三栏 / SE13 两栏弹窗；右侧随上游联动；目标类型串预览 |
| `app/main_window.py` | 右上角「DTS配置」按钮；切平台弹窗；测试前三选一（配置并重启 / 忽略继续 / 取消）；写 OEM 互斥告警 |
| `app/widgets/device_scan_panel.py` | 新增「当前DTS」列；不一致标红；切平台清空 |
| `app/models/device_scanner.py` | 读取 boot1 / OEMconfig 当前 DTS；按 DTS 前缀推导芯片与平台 |
| `platforms/SE9/config/dts_catalog.ini` | 9 组 × 2 芯片 × 各自容量 |
| `platforms/SE13/config/dts_catalog.ini` | wevb / se13v1 / sm13v1 |

**安全规则**

- 写入前双重校验：设备芯片 == 目标芯片；目标类型存在于设备 `dts_tool` 列表。
- 芯片未知：先从 `dts_type` 派生；仍未知则**拒绝写入**。
- 写入成功判定：退出码 0 且输出含 `DTS type configuration completed successfully.`
- 枚举返回 1 属正常（只列不写），忽略退出码。
- 写盘后由操作员确认重启；重启后 `bmrt_setup.service` 自动重建 OEMconfig，再人工重新测试。
- `burn_oem` 与 `dts_tool` 同写 boot1 offset 160，勾选「写入OEM」且已配 DTS 时弹提示。
- 测试前：DTS 一致时提示「DTS 正常，可直接测试」；配置并重启后提示等待约 **30 秒**后重新扫描并连接设备。

### 2. SE13 对齐 Web

- `app/models/config_service.py`：7 组（烧录 / 基础检查 / 外设自动 / 外设人工 / 网络 / 存储文件 / 凤凰端子IO），与 Web 同序同成员；补充中文标签。
- `app/models/script_runner.py`：新增 CAN / SSD / HDMI_RESOLUTION / USB_FLASH / MEMORY_STORAGE / HW_STATUS 映射。
- `app/models/test_executor.py`：
  - `chip_type_check` / `firmware_version_check` 改为配置驱动；
  - `ddr_size_check` 增加「实际 DDR vs `DTS_TYPE` 容量」比对，`emmc_64G` 等非 DDR 容量判 SKIP；
  - `upload_test_files` 前置、`remove_test_files` 后置；
  - SE13 跳过 `burn_sn` / `burn_mac`（由 `burn_oem` 统一写入）。
- `platforms/SE13/`：接口脚本 22 个（含 `test_phoenix.sh`，内联公共库、自动 sudo，无 `lib/` 依赖）；`[AUDIO]` 使用 `check_audio_all.sh`（case_a+case_b）+ `audio_test/ref/promise_16k_32bit_8ch_12s.wav`，SE13 真机实测 membership 1.000；`script_cmd_cfg.ini` 与 `[SE13_interface_test]` 对齐 Web。
- 删除全部性能/压测脚本与 `test_common.sh`，只保留接口测试。

### 3. 离线与清理

- `app/` 无 `requests` / `urllib` / `http(s)://`；唯一网络是 SSH 到 DUT。
- 新增 `tests/test_offline.py`：禁止内网 IP、外网客户端、脚本下载命令。
- 移除文档中的内网主机/账号/密码；保留产品自有的 eth1 管理链路 `192.168.150.x` 与 SDK 默认账号 `linaro`。
- 开发 E2E 脚本改用 `DUT_IP` 环境变量（默认 `192.168.1.100`）。

### 4. UI 改进（2026-11-30 第二批）

- 扫描默认 IP 段改为 `192.168.150.1~254`（DUT eth1 管理网段）。
- 结果查询：持久化并展示失败原因（`fail_reason`）；PASS 绿 / FAIL 红 / SKIP 灰；状态列着色。
- 执行面板：日志与测试项结果改为左右并排。
- 整批结束弹窗：全部通过 / 列出失败项（IP + 测试项标签）。

### 5. 硬件缺失与 SSD 策略（按产品确认）

- **选中**的 4G / WiFi / SSD / U 盘测试，硬件缺失 → **FAIL**（通常为接口未识别）；未选中则不测试。
- 空 NVMe SSD → **自动分区 + `mkfs.ext4`**，随后挂载读写测试；**SSD 数据会被清空**，产线需知悉。

### 5. SE13 网络脚本（`platforms/SE13/scripts/test_network.sh`）

- **eth1**（管理/上传链路）：只读，不修改 IP；链路 + 速率 + `ping -I eth1 192.168.150.223`。
- **eth0**（业务口）：先 `ip link set up`；已有 IPv4 直接用；否则 DHCP（`udhcpc` / `dhclient`）；仍无则临时静态 `--eth0-ip`（默认 `192.168.1.100/24`）；有对端/网关则 ping，无对端只校验链路+速率。
- 退出（正常 / 错误 / SIGINT / SIGTERM）删除临时静态 IP 并复核；删除失败判 FAIL。
- 去掉「无默认网关直接 FAIL」的旧逻辑。

### 6. Phoenix 端子与 OEM 模板（2026-12-04）

#### 6.1 Phoenix 端子测试（对齐 Web）

| 文件 | 说明 |
|------|------|
| `platforms/SE13/scripts/test_phoenix.sh` | 从 Web 端同步：配置 UART2（RS485，`ttyS2`）/ UART4（RS232，`ttyS4`）/ CAN，验证 CAN→232/485 与 232/485→CAN 双向收发，输出 `QA_PASS_PHOENIX` / `QA_FAIL_PHOENIX` |
| `platforms/SE13/config/script_cmd_cfg.ini` | 新增 `[PHOENIX]`（`case_timeout = 120`） |
| `platforms/SE13/config/test_case_config.ini` | 新增 `phoenix_check = 0`（与 Web 一致，默认关闭，操作员接好端子跳线后启用） |
| `tests/test_se13_platform.py` | `phoenix_check` 纳入哨兵/关键用例校验；新增脚本存在、双哨兵、`sh -n` 语法与默认关闭测试 |

`CASE_TO_SECTION` 原有 `phoenix_check -> PHOENIX` 映射直接复用。**未修改** RS232/RS485 脚本（桌面版本已带 QA 哨兵）。

#### 6.2 OEM 模板机制

| 文件 | 说明 |
|------|------|
| `platforms/SE13/oem/SE13_default.ini` | 7 项 key=value 模板；注释明确为占位值，量产前须按实际产品确认 |
| `app/models/config_service.py` | `get_oem_profiles()` 列出 `oem/*.ini` 名；`get_oem_pairs()` 按行解析，跳过空行/`#`/`;`/`[section]` |
| `app/widgets/test_config_panel.py` | 「写入OEM」右侧新增模板下拉框；仅勾选写入OEM 且存在模板时可用；信号改为 `(cases, write_oem, oem_profile)` |
| `app/main_window.py` → `TestExecutionPanel.start` → `TestManager.start_tests` → `DutTestThread` | 模板名全程透传，保留默认参数兼容旧调用 |
| `app/models/test_executor.py` | `_handle_burn_oem` 逐项执行 `run_ssh(..., extra_args="KEY VALUE")`；未选模板/模板为空直接 FAIL；`build_oem_pairs()` 用当前 DTS 目标覆盖 `DTS_TYPE`（大小写不敏感），其余键原样保留；累计耗时，汇总失败键与原因 |
| `tests/test_oem_profile.py` | 模板发现/解析、DTS 覆盖纯函数、执行器逐项调用与失败路径、UI 下拉框启用与信号（offscreen） |
| `tests/test_main_window_flow.py` | 新增模板名透传到执行面板的回归 |

- 「写入OEM」仍默认关闭；未选模板时执行器提示「未选择 OEM 配置模板」，不会无参调用 `burn_oem.sh`。
- OEM 与 DTS 同写 boot1 offset 160：勾选写入OEM 且已配置 DTS 时仍保留原有互斥告警。

### 7. 自动产测（2026-12-07）

| 文件 | 说明 |
|------|------|
| `app/models/auto_runner.py` | 新增 `AutoScanWorker`（循环扫描）、`AutoDtsWorker`（单台重读 DTS + 必要时写入/重启）、`AutoTestController`（串行状态机、冷却复测、停止）；worker 工厂为类级测试 seam |
| `app/main_window.py` | 工具栏「自动产测」复选框（默认勾选）+「停止自动产测」+ 状态标签；启动后延迟自动开始；无目标先弹 DTS 配置；连接扫描结果/测试完成/停止；`closeEvent` 停止后台线程 |
| `app/widgets/device_scan_panel.py` | 新增 `set_devices()`（自动扫描结果入表，并保留手动勾选）与 `scan_params()` |
| `app/widgets/test_config_panel.py` | 新增公共 `enabled_cases()` / `write_oem()` / `product_type()` / `module_type()` / `force_oem()`，与手动开始共用 |
| `app/widgets/test_execution_panel.py` | 新增公共 `abort()`，供自动产测停止时中断测试 |
| `tests/test_auto_runner.py` | 控制器状态机、扫描线程停止/错误、DTS 线程各分支、工具栏与配置面板公共接口（offscreen） |

**流程与安全**

- 启动 → 检查 `dts_target_<平台>`；为空则弹 DTS 配置，取消则暂停并提示「未配置 DTS，自动产测暂停」。
- 扫描到设备后**重新读取**当前 DTS，不信任扫描缓存；一致 → 测试；不一致 → 走原有 `apply_one` 芯片守卫 + `dts_tool` 清单校验 → 写入 → 重启 → 等待重新上线。
- 严格串行：`busy` 期间忽略新扫描结果；测试完成弹窗后冷却约 5 秒再复测同一台。
- 写入失败/读不到 DTS：记录状态、跳过本轮，下一轮扫描重试；不猜测、不写盘。
- 停止按钮停止扫描并中止测试/DTS 写入；手动「开始测试」会先退出自动产测，避免并发。

### 8. 长时间稳定性与 OEM 复测行为（2026-12-07）

| 文件 | 说明 |
|------|------|
| `app/models/test_executor.py` | `DutTestThread.run` 外层 try/finally 保证 `finished_signal` 恰好发一次；人工确认与 SN/MAC 文本输入等待均改为 30 分钟且 stop 可打断；`TestManager` 在 `QThread.finished` 后移除/析构线程，`stop_all` 容忍已析构对象；新增 OEM `(SN, 模板)` 记忆 + DUT marker + 强制重烧；新增 `shutdown/wait_all` |
| `app/models/auto_runner.py` | `stop()` 先连接 `finished` 再 wait 并清理已结束 worker；扫描线程透传 stop_event；新增 busy 看门狗、每 IP 连续失败计数/跳过、冷却复测使用最新扫描结果；芯片判定以重读 DTS 为准并在冲突时拒绝写入 |
| `app/models/device_scanner.py` | `scan(..., stop_event=)`：TCP/SSH 阶段与逐设备探测可中断（手动扫描不传，行为不变） |
| `app/models/ssh_client.py` | SFTP 通道设置 120s socket 超时，防止上传永久阻塞 |
| `app/widgets/test_execution_panel.py` | 完成弹窗关闭后再发 `finished_acknowledged` 推进自动状态机；只连接本批次线程；新增 `shutdown()` |
| `app/widgets/device_scan_panel.py` | `ScanWorker` 可停止并保证发 finished；新增 `shutdown()` |
| `app/widgets/test_config_panel.py` | 新增「强制重烧OEM」复选框与 `force_oem()` |
| `app/main_window.py` | 关窗停止自动控制器/测试线程/手动扫描并等待；连接连续失败与看门狗模态告警；OEM force 透传 |
| `tests/test_stability_fixes.py` | 线程清理、异常发信号、3 次失败跳过/计数重置、最新扫描复测、芯片冲突、watchdog（60 分钟，长于 30 分钟人工等待）、OEM 记忆、30 分钟等待、关窗停止、扫描/SFTP 超时（offscreen） |

**行为变化**

- 结果弹窗保持模态（有人值守）；`notify_test_finished` 只在弹窗关闭（含 X/Esc）后执行。
- 人工确认项（LED/HDMI/电源键/复位键/RTC）等待 30 分钟，停止自动产测可立即打断，等待期间自动流程保持忙碌。
- 同一 IP 连续 3 次失败（DTS 或测试失败）弹模态告警并跳过该 IP，继续下一台；IP 消失或重新开始自动产测后计数清零。
- OEM 每块板只烧一次：烧录前读板上 SN，已有 SN 默认 SKIP「本板已烧录」；勾选「强制重烧OEM」才继续（不再使用内存 memo / DUT marker）。
- busy 超过 60 分钟（严格长于 30 分钟人工等待）触发看门狗：弹「自动产测超时」并停止自动产测。

### 9. OEM 号池对齐 Web（2026-12-08）

| 文件 | 说明 |
|------|------|
| `platforms/SE13/scripts/burn_oem.sh` | 同步 Web 新版（md5 `2786c5e0…`）：修复 SN0/SN1 回读校验键名（SN / DEVICE_SN）与 MAC 十六进制归一 |
| `platforms/SE13/oem/oem_rules.json` | 规则：产品类型 `0x01`(SE13 S64-A0-A3-10) / `0x16`(SM13，module 暂空)、固定 VENDER、DTS 分组、默认 DTS、MAC 前缀 `E0`、占用 TTL 600s、CSV 列名 |
| `platforms/SE13/oem/sn_pool.sample.csv` / `mac_pool.sample.csv` | 仓库内仅样例（`DEMO…` / `E0A5D0…`）；真实号池与 `bindings*.csv` 已加入 `.gitignore` |
| `app/models/oem_service.py` | `load_rules`（JSON，无 PyYAML）、`OemStore`（`oem_sn_pool` / `oem_mac_pool` / `oem_bindings` / `oem_settings`，与 `results.db` 同库）、`OemBurner`、`OemService` 门面 |
| `app/dialogs/oem_burn_dialog.py` | 设备/产品线/产品类型/MODULE_TYPE/DTS 分组、当前 OEM 只读、SN/MAC 池、已选预览、强制重烧、刷新/烧录/关闭 |
| `app/main_window.py` | 工具栏「OEM烧录」按钮；测试启动参数改为 `product_type/module_type/force_oem`；自动产测透传 |
| `app/widgets/test_config_panel.py` | 「模板」下拉框 → 产品类型下拉框 + SM13 MODULE_TYPE 输入框；信号携带 5 个参数 |
| `app/models/test_executor.py` | `_handle_burn_oem` 改为 `OemService.allocate_and_burn`；移除 INI 模板/内存 memo/marker 逻辑 |
| `app/models/config_service.py` | 删除 OEM INI 解析（`get_oem_profiles` / `get_oem_pairs`） |
| `tests/test_oem_service.py` / `tests/test_oem_dialog.py` | 号池导入/占用/释放/绑定、假 SSH 烧录顺序与失败释放、弹窗字段与池表 |

**流程要点**

- 号池导入：真实 `sn_pool.csv` / `mac_pool.csv` 优先，缺失回退 `*.sample.csv`；按号唯一、重复导入幂等。
- 烧录顺序：`PRODUCT, VENDER, CHIP, HW_VERSION, PRODUCT_TYPE, MODULE_TYPE, DTS_TYPE, SN0, SN1, MAC0, MAC1`，每项必须 `QA_PASS_OEM`。
- 成功标记 `used` 并写绑定（`result=ok`）；失败/已有 SN 中止释放 reservation，失败记录 `result=fail`。
- 产品类型校验：未知类型报错；SM13 的 `MODULE_TYPE` 必须非空。
- 自动模式与手动模式共用同一路径：每台板从池中取下一对 SN/MAC，烧录一次并绑定。

---

## 三、测试与验证

| 项 | 结果 |
|----|------|
| 单元/界面测试（stdlib unittest + Qt offscreen） | **194/194 PASS** |
| 修改脚本 `bash -n` / `sh -n`（含 `test_phoenix.sh`） | 全部通过 |
| 真机只读验证（SE13 真机） | 当前 DTS `cv84x6_wevb_emmc`；枚举 11 条（wevb 2 / se13v1 5 / sm13v1 4）；类型匹配与 `config-` 前缀归一正确；**未写盘、未重启** |
| 真机写入/重启 | **未执行**（需授权与牺牲板） |
| Windows GUI / exe | **未执行**（需 Windows 打包机） |

---

## 四、已知限制

1. 真实 SN/MAC 号池为生产数据，仓库只带 `*.sample.csv`；产线需把 `sn_pool.csv` / `mac_pool.csv` 放到 `platforms/SE13/oem/`。SM13 的 `MODULE_TYPE` 规则值为空，必须界面手工填写。
3. 空 SSD 自动分区使用 MBR 风格 fdisk 交互；GPT 标签空盘可能提示不同，需真机确认。
4. DTS 写入/重启路径仅通过 mock 与真机只读验证，正式发布前建议在牺牲板上执行一次完整写入。
5. `pass_flag = 0x00000` 为 Web 原配置的宽松子串匹配（SE9/SE13 芯片检查）。
6. 长时间运行 `results.db` / `-wal` 持续增长，当前无保留策略，需定期归档或手动清理。
7. 自动模式每轮都会重新上传测试文件，尚未实现「上传一次」缓存。
8. 自动产测为有人值守：模态结果弹窗与人工确认项会暂停循环；多板调度仅通过「连续 3 次失败跳过」避免队列饥饿，不做轮转。

---

## 五、回滚

- 代码：回滚本次提交即可。
- SE13 脚本/配置：恢复上一版 `platforms/SE13/{config,scripts}`。
- 设备 DTS：用 `dts_tool` 选回原值，重启后 OEMconfig 自动同步。
- SSD：格式化不可逆；空盘自动分区前请确认盘内无重要数据。

---

## 六、Gerrit 提交建议

```
feat(desktop): 新增 DTS 配置与 SE13 对齐 Web，支持离线产测

- DTS 配置弹窗（SE9 三栏 / SE13 两栏）、右上角按钮、持久化、
  扫描当前 DTS、测试前比对与配置并重启流程
- SE13 对齐 Web：7 组测试项、接口脚本/配置、chip/fw 配置驱动、
  DDR 与 DTS 容量比对、burn_sn/mac 跳过
- SE13 网络脚本适配 eth1 上传 / eth0 局域网 IP，退出恢复
- 选中但缺失的 4G/WiFi/SSD/USB 判 FAIL；空 SSD 自动分区+格式化
- 清理内网信息与压测脚本；离线回归测试与 README

REQ-001 REQ-002 REQ-003 REQ-004 REQ-005

Co-Authored-By: Claude <noreply@anthropic.com>
```

### 本次 OEM 号池提交建议

```
feat(desktop): OEM 烧录对齐 Web 号池（产品类型/SN-MAC 池/绑定）

- 新增 oem_rules.json 与 sample 号池；真实号池与 bindings 不入库
- OemStore/OemBurner/OemService：导入、占用/释放、绑定、已有 SN 拦截
- 工具栏「OEM烧录」弹窗；测试面板产品类型 + SM13 MODULE_TYPE
- 自动产测按板从号池分配并烧录；同步新版 burn_oem.sh

REQ-009

Co-Authored-By: Claude <noreply@anthropic.com>
```
