# gerrit_version.md — 桌面产测工具变更记录

> 版本：v1.1.0　日期：2026-11-30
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
- `platforms/SE13/`：接口脚本 21 个（内联公共库、自动 sudo，无 `lib/` 依赖）；`[AUDIO]` 使用 `check_audio_all.sh`（case_a+case_b）+ `audio_test/ref/promise_16k_32bit_8ch_12s.wav`，SE13 真机实测 membership 1.000；`script_cmd_cfg.ini` 与 `[SE13_interface_test]` 对齐 Web。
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

---

## 三、测试与验证

| 项 | 结果 |
|----|------|
| 单元/界面测试（stdlib unittest + Qt offscreen） | **102/102 PASS** |
| 修改脚本 `bash -n` | 全部通过 |
| 真机只读验证（SE13 真机） | 当前 DTS `cv84x6_wevb_emmc`；枚举 11 条（wevb 2 / se13v1 5 / sm13v1 4）；类型匹配与 `config-` 前缀归一正确；**未写盘、未重启** |
| 真机写入/重启 | **未执行**（需授权与牺牲板） |
| Windows GUI / exe | **未执行**（需 Windows 打包机） |

---

## 四、已知限制

1. SE13 `burn_oem` 需要 `<name> <value>` 参数，桌面版暂无 profile 选择；`burn_oem` 默认关闭。
3. 空 SSD 自动分区使用 MBR 风格 fdisk 交互；GPT 标签空盘可能提示不同，需真机确认。
4. DTS 写入/重启路径仅通过 mock 与真机只读验证，正式发布前建议在牺牲板上执行一次完整写入。
5. `pass_flag = 0x00000` 为 Web 原配置的宽松子串匹配（SE9/SE13 芯片检查）。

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
