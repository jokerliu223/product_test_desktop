# SE13 脚本快照说明

## 快照信息

| 项 | 值 |
|----|----|
| 快照日期 | 2026-11-27（2026-12-04 同步 Phoenix 端子脚本；2026-12-08 同步 burn_oem.sh） |
| 内容范围 | 仅接口功能测试脚本（性能/稳定性压测脚本已剔除） |

## 文件清单与 MD5

`platforms/SE13/scripts/` 下现有 22 个接口测试脚本的 MD5（`md5sum *.sh` 复算）：

```
2786c5e02c5e7037e405cd95d7eb3524  burn_oem.sh
2253611b0a279773789a553b1948975c  check_emmc.sh
2afaf2f90ace1c24d5eea1d058f91dc1  hw_status.sh
f0199c85d86f36474b366cf59e2e5109  se13_usb_4g_combined.sh
980290b29cf73a1d40847857d3e0b0a6  set_interface_flag.sh
7e960efc6cf82df136e677e169485a8e  test_4g_modem.sh
dc940de3025d2398956565b76f087a0d  test_can.sh
94dd9716a8e54c180dc47c1611747e3e  test_hdmi_resolution.sh
617bf36834a112f86e4867226e9b9ce9  test_hdmi.sh
af4e4282a6cb23e80876b4a38bed6a05  test_io.sh
c8305e02e7f910ca2115272ad297dddb  test_memory_storage.sh
56df30338fb5e281e1d7606688548b1a  test_network.sh
05ece0bb6a5509cd2ca87254c26bb053  test_phoenix.sh
91b055209d7e110d6ecab8bbf3765506  test_rs232.sh
d229328def54899a13ca3928bf23db16  test_rs485.sh
ff47f8920e80bb74e4aa5218290ca577  test_rtc.sh
42bd22764ec1469c4cde96e6be6022ef  test_ssd.sh
322ed5cfcfc314b1fb632887aa8065b3  test_usb_flash.sh
12a1149ae3754848de34149d33f69eb1  test_usb.sh
08fc87b6fba80ad2e5c27a242a47108d  test_wifi.sh
40da05e61f6e6da3bd7af21cb683ca26  check_audio_all.sh
65ae4b2fc28c3440b46c9971769add46  check_audio_loopback.sh
ada8eaf191ba94018a1417bf0c1e94bd  audio_test/ref/promise_16k_32bit_8ch_12s.wav
```

## 本地适配说明

以下脚本在本地做过适配（与上游快照原始内容不同）：

`test_network.sh`、`test_rs232.sh`、`test_rs485.sh`、`test_ssd.sh`、
`test_4g_modem.sh`、`test_wifi.sh`、`test_usb.sh`、`check_emmc.sh`

音频脚本 `check_audio_all.sh` / `check_audio_loopback.sh` 与 8ch 参考音频来自 Web 端 2026-11-30 更新，未做本地修改。

`test_phoenix.sh` 于 2026-12-04 从 Web 端原样同步，未做本地修改。

## 测试语义（重要）

- **Phoenix 端子测试（`phoenix_check`，默认关闭）**：`test_phoenix.sh` 通过 Phoenix 端子把 CAN 与
  RS232（`/dev/ttyS4`）、RS485（`/dev/ttyS2`）互连，先由 CAN 发帧校验串口收到 6 字节，再由
  232/485 发数据校验 CAN 收包数，覆盖双向收发；通过输出 `QA_PASS_PHOENIX`，失败输出
  `QA_FAIL_PHOENIX`。该用例默认 `0`，需接好端子跳线/转换器后由操作员手动启用。

- **缺失选中硬件 = FAIL**：桌面端只执行被勾选/启用的用例。一旦该用例被选中，
  4G 模块、WiFi 网卡、SSD、USB 存储等硬件缺失即判定为 **FAIL**（通常意味着接口识别问题），
  不再以 SKIP 放过。对应哨兵为 `QA_FAIL_4G_MODEM`、`QA_FAIL_WIFI`、`QA_FAIL_USB`、
  `QA_FAIL_SSD` 等。
- **裸盘 SSD 自动分区/格式化**：`test_ssd.sh` 检测到 NVMe 裸盘（无分区）时，会自动
  `fdisk` 分区并 `mkfs.ext4` 格式化 `/dev/nvme0n1p1`，**该 SSD 上原有数据会被清空**；
  分区或格式化失败会记录 FAIL 及原因，不再继续挂载测试。

## 危险操作核查结论

扫描命令：

```bash
grep -nE "rm -rf|mkfs|dd if=|reboot|shutdown|:>|> */dev/" platforms/SE13/scripts/*.sh
```

逐类确认，全部属于测试流程本身，无误伤：

| 命中 | 位置 | 结论 |
|------|------|------|
| `dd if=... of=/dev/mmcblk0boot1` | `set_interface_flag.sh`、`burn_oem.sh` | 有意写入 eMMC boot1 分区的接口标志 / OEM 信息，对应 `set_interface_flag`、`burn_oem`、`SN/MAC` 功能；默认配置下 `burn_oem=0`、`set_interface_flag=0`，不触发。 |
| `mkfs.ext4 -F /dev/nvme0n1p1` | `test_ssd.sh` | 仅在 NVMe 裸盘（无分区）时自动分区并格式化该 SSD 以做读写测试，**会清空 SSD 上原有数据**；分区/格式化失败记录 FAIL，不再继续。 |
| `dd if=/dev/zero of=<挂载点内临时文件>` | `test_usb.sh`、`test_usb_flash.sh`、`test_ssd.sh`、`test_memory_storage.sh`、`se13_usb_4g_combined.sh` | 写入临时测试文件（含结束清理），不写裸块设备；`dd if=<文件> of=/dev/null` 仅读取。 |
| `> /dev/...` 类 | 大量 `2>/dev/null` | 仅丢弃 stderr，无破坏性。 |
| `fuser -k` | `test_rs232.sh`、`test_rs485.sh` | 结束占用串口的进程，属串口测试准备。 |
| `kill -9` | `test_phoenix.sh` | 结束脚本自己启动的 `cat` / `candump` 后台进程，不针对系统进程。 |

未出现 `rm -rf`（脚本内）、`reboot`、`shutdown`、`mkfs` 之外的危险格式化操作。

## 已知不一致（保留原样）

- `[AUDIO]` 已由 Web 端 2026-11-30 更新为 `./check_audio_all.sh`（case_a+case_b），参考音频 `audio_test/ref/promise_16k_32bit_8ch_12s.wav` 一并落盘；桌面端 `audio_check = 1`。
- `[SN]`/`[MAC]` 段同样指向 `./burn_oem.sh`（原始配置如此）；桌面端 `SE13_SKIP_CASES` 会在 SE13 上跳过 `burn_sn`/`burn_mac`，故不受影响。
- 所有接口脚本已将公共函数内联，不再 `source ../lib/test_common.sh`，目录自包含。
