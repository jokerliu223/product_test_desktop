#!/bin/bash

# 平台通过 SSH 以 linaro 身份执行；需要 root 的脚本自动提权（sudo 密码固定 linaro）
# TEST_NETWORK_NO_SUDO=1 是单测专用旁路：让脚本主体在桩命令环境下跑，避免测试触发 sudo
if [ "$(id -u)" -ne 0 ] && [ "${TEST_NETWORK_NO_SUDO:-0}" != "1" ]; then
    printf 'linaro\n' | sudo -S -p '' bash "$0" "$@"
    exit $?
fi
# ============================================================================
# SE13 网络接口测试（桌面拓扑）
#
# 桌面拓扑: PC(192.168.150.223) --eth1--> DUT(192.168.150.1)，SSH/SFTP 上传走这条链路
#           eth0 为业务口，可接局域网，也可能没插线/没有 IP
# 测试内容:
#   - eth1: 链路/速率/ping PC，只读不改（改地址会切断上传通道）
#   - eth0: 链路/速率 -> 已有 IP 直接用；否则 DHCP；仍无则临时静态 IP
#   有对端(--eth0-peer / eth0 网关)时 ping 验证，无对端只校验链路+速率（WARN 不 FAIL）
# 预期结果: eth0/eth1 均无 FAIL，QA_PASS_NETWORK
# ============================================================================

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# === 内联公共函数库 (原 lib/test_common.sh) ===
set -o pipefail
VERBOSE=0
TEST_START_TIME=$(date '+%Y-%m-%d %H:%M:%S')
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; CYAN='\033[0;36m'; NC='\033[0m'
log_info()  { echo -e "${CYAN}[INFO]${NC}  $(date '+%H:%M:%S') $*"; }
log_pass()  { echo -e "${GREEN}[PASS]${NC}  $*"; }
log_fail()  { echo -e "${RED}[FAIL]${NC}  $*"; }
log_warn()  { echo -e "${YELLOW}[WARN]${NC}  $*"; }
log_debug() { [ "$VERBOSE" -ge 1 ] && echo -e "       [DEBUG] $*"; }
sentinel_pass() { echo "QA_PASS_$1"; }
sentinel_fail() { echo "QA_FAIL_$1: $2"; }
sentinel_skip() { echo "QA_SKIP_$1: $2"; }
run_sudo() { echo linaro | sudo -S "$@"; }
check_cmd() { command -v "$1" >/dev/null 2>&1 || { log_fail "命令 $1 未找到"; return 1; }; return 0; }
declare -a TEST_RESULTS=()
add_result() { TEST_RESULTS+=("$1|$2|$3"); }
print_summary() {
    echo ""; echo "=============================================="
    echo "  测试结果汇总  (开始: $TEST_START_TIME)"
    echo "=============================================="
    local pass_count=0 fail_count=0 skip_count=0
    for r in "${TEST_RESULTS[@]}"; do
        local name="${r%%|*}"; local rest="${r#*|}"; local status="${rest%%|*}"; local reason="${rest#*|}"
        case "$status" in
            PASS) echo -e "  ${GREEN}✓${NC} PASS: $name"; pass_count=$((pass_count+1)) ;;
            FAIL) echo -e "  ${RED}✗${NC} FAIL: $name — $reason"; fail_count=$((fail_count+1)) ;;
            SKIP) echo -e "  ${YELLOW}−${NC} SKIP: $name — $reason"; skip_count=$((skip_count+1)) ;;
        esac
    done
    echo "----------------------------------------------"
    echo -e "  ${GREEN}PASS:$pass_count${NC}  ${RED}FAIL:$fail_count${NC}  ${YELLOW}SKIP:$skip_count${NC}"
    echo "=============================================="
    if [ "$fail_count" -gt 0 ]; then
        sentinel_fail "$TEST_MODULE" "${fail_count}项失败"
        exit 1
    else
        sentinel_pass "$TEST_MODULE"
        exit 0
    fi
}
parse_args() {
    while [ $# -gt 0 ]; do case "$1" in
        --help|-h) usage; exit 0 ;;
        --verbose|-v) VERBOSE=1 ;;
        --pc-ip)
            [ -n "$2" ] || { echo "参数 $1 缺少取值"; usage; exit 1; }
            PC_IP="$2"; shift ;;
        --eth0-ip)
            [ -n "$2" ] || { echo "参数 $1 缺少取值"; usage; exit 1; }
            ETH0_IP="$2"; shift ;;
        --eth0-peer)
            [ -n "$2" ] || { echo "参数 $1 缺少取值"; usage; exit 1; }
            ETH0_PEER="$2"; shift ;;
        --eth0-gw)
            [ -n "$2" ] || { echo "参数 $1 缺少取值"; usage; exit 1; }
            ETH0_GW="$2"; shift ;;
        *) echo "未知参数: $1"; usage; exit 1 ;;
    esac; shift; done

    # ip addr add 需要前缀长度，允许只传地址
    case "$ETH0_IP" in
        */*) ;;
        *) ETH0_IP="$ETH0_IP/24" ;;
    esac
}
check_device_reachable() {
    local ip="$1"
    [ -z "$ip" ] && return 0
    if ping -c 1 -W 2 "$ip" >/dev/null 2>&1; then
        log_info "设备 $ip 可达"; return 0
    else
        log_fail "设备 $ip 不可达"; add_result "设备连接" "FAIL" "ping 不通 $ip"; print_summary
    fi
}
gpio_export() { local n="$1"; [ -d "/sys/class/gpio/gpio$n" ] && return 0; run_sudo sh -c "echo $n > /sys/class/gpio/export" 2>/dev/null; sleep 0.1; }
gpio_unexport() { local n="$1"; run_sudo sh -c "echo $n > /sys/class/gpio/unexport" 2>/dev/null; }
gpio_set_dir() { local n="$1" d="$2"; run_sudo sh -c "echo $d > /sys/class/gpio/gpio$n/direction"; }
gpio_read() { local n="$1"; cat "/sys/class/gpio/gpio$n/value" 2>/dev/null; }
gpio_write() { local n="$1" v="$2"; run_sudo sh -c "echo $v > /sys/class/gpio/gpio$n/value"; }
# === 公共函数库结束 ===

TEST_MODULE="NETWORK"

# 桌面拓扑默认值（与 .claude/notes/se13_kc31 权威脚本的口径一致）
PC_IP="192.168.150.223"      # eth1 对端（PC 管理口）
ETH0_IP="192.168.1.100/24"   # eth0 DHCP 失败时的临时静态地址
ETH0_PEER=""                 # eth0 ping 对端，可选
ETH0_GW=""                   # eth0 网关，可选
ETH0_TEMP_STATIC=0           # 1 表示当前 eth0 地址是本脚本临时添加的，退出必须删除
CLEANUP_FAIL_REPORTED=0      # 恢复失败只上报一次，避免 EXIT trap 重试时重复记账

usage() {
    echo "用法: $0 [选项]"
    echo "  SE13 网络接口测试（桌面拓扑：eth1 管理口 / eth0 业务口）"
    echo "选项:"
    echo "  --pc-ip <ip>       eth1 对端 PC 地址，默认 192.168.150.223"
    echo "  --eth0-ip <cidr>   eth0 DHCP 失败时使用的临时静态地址，默认 192.168.1.100/24"
    echo "  --eth0-peer <ip>   eth0 连通性 ping 对端（不填则尝试 eth0 默认网关）"
    echo "  --eth0-gw <ip>     eth0 网关，可作为 ping 对端"
    echo "  --help, -h         显示帮助"
    echo "  --verbose, -v      详细输出"
    echo "说明: eth1 的 IP 不会被修改；eth0 临时静态 IP 在退出时自动删除。"
}

# --- 链路 / 地址工具 ---

iface_exists() { ip link show "$1" >/dev/null 2>&1; }

iface_carrier() { [ "$(cat "/sys/class/net/$1/carrier" 2>/dev/null)" = "1" ]; }

iface_ipv4() {
    # 不用 ip -o/-4，兼容 busybox 与 iproute2；$1=="inet" 天然排除 IPv6
    ip addr show dev "$1" 2>/dev/null | awk '$1 == "inet" {print $2; exit}'
}

# 精确判断某个 CIDR 是否还挂在接口上（用于确认删除真的生效，而不是只看命令返回码）
# 读取失败/输出为空按“地址可能仍在”处理：把未知当已删除会在地址残留时误报 PASS。
iface_has_addr() {
    local out
    if ! out=$(ip addr show dev "$1" 2>/dev/null) || [ -z "$out" ]; then
        log_warn "$1: 无法读取地址列表，不能确认 $2 已删除"
        return 0
    fi
    echo "$out" | awk '{print $2}' | grep -qx "$2"
}

# 返回 0=链路就绪 2=不存在 3=无载波（载波缺失多为没插线，记 WARN/SKIP 而不是 FAIL）
check_link() {
    local iface="$1"
    iface_exists "$iface" || { log_warn "$iface 不存在"; return 2; }
    if iface_carrier "$iface"; then
        log_info "$iface: 链路 UP (carrier=1)"
        return 0
    fi
    log_warn "$iface: NO-CARRIER（网线未插或对端未上电）"
    return 3
}

check_speed() {
    local iface="$1"
    command -v ethtool >/dev/null 2>&1 || { log_warn "$iface: 无 ethtool，跳过速率检查"; return 0; }
    local speed
    speed=$(timeout 10 ethtool "$iface" 2>/dev/null | grep -i '^[[:space:]]*Speed:' | awk '{print $2}')
    if [ -z "$speed" ] || [ "$speed" = "Unknown!" ]; then
        log_warn "$iface: 速率未知"; return 0
    fi
    log_info "$iface: Speed=$speed (期望 1000Mb/s)"
    if [ "$speed" = "1000Mb/s" ]; then
        log_pass "$iface: 速率符合预期"
    else
        log_warn "$iface: 速率=$speed (期望 1000Mb/s)"
    fi
    return 0
}

# --- eth0 IP 配置与恢复 ---

# eth0 无 IP 时按 DHCP -> 临时静态 补齐；静态地址只在本次测试期间存在
ensure_eth0_ip() {
    local cur
    cur=$(iface_ipv4 eth0)
    if [ -n "$cur" ]; then
        log_info "eth0: 已有 IP $cur，直接使用"
        return 0
    fi

    # DHCP 各限时 20s：整个脚本要落在 script_cmd_cfg.ini 的 case_timeout(120s) 内，
    # 否则上层 kill 掉进程就来不及把临时静态 IP 收回去
    if command -v udhcpc >/dev/null 2>&1; then
        log_info "eth0: 尝试 DHCP (udhcpc)"
        timeout 20 udhcpc -i eth0 -n -q -t 5 >/dev/null 2>&1
        sleep 1
        cur=$(iface_ipv4 eth0)
        [ -n "$cur" ] && { log_pass "eth0: DHCP 获取到 $cur"; return 0; }
    fi

    if command -v dhclient >/dev/null 2>&1; then
        log_info "eth0: 尝试 DHCP (dhclient)"
        timeout 20 dhclient -1 eth0 >/dev/null 2>&1
        sleep 1
        cur=$(iface_ipv4 eth0)
        [ -n "$cur" ] && { log_pass "eth0: DHCP 获取到 $cur"; return 0; }
    fi

    # 仍无 IP：给临时静态地址。出厂板不能残留测试 IP，所以打标记交给 cleanup
    log_warn "eth0: DHCP 未获取到 IP，使用临时静态 $ETH0_IP"
    if ip addr add "$ETH0_IP" dev eth0 2>/dev/null; then
        ETH0_TEMP_STATIC=1
    fi
    ip link set eth0 up 2>/dev/null
    sleep 1
    cur=$(iface_ipv4 eth0)
    if [ -n "$cur" ]; then
        log_pass "eth0: 临时静态 IP $cur 生效"
        return 0
    fi
    log_fail "eth0: 配置 IP 失败"
    return 1
}

# 正常结束、异常退出、Ctrl-C 都要走到这里，避免临时测试 IP 留在成品板上
cleanup_eth0() {
    [ "$ETH0_TEMP_STATIC" -eq 1 ] || return 0
    if ip addr del "$ETH0_IP" dev eth0 2>/dev/null; then
        log_info "eth0: 已删除临时静态 IP $ETH0_IP"
    else
        log_warn "eth0: 删除临时静态 IP $ETH0_IP 失败，稍后由退出钩子重试"
    fi

    # 必须回读确认：只看 del 返回码会漏掉“命令成功但地址仍在”的情况，
    # 那样板子残留测试 IP 却还报 PASS。地址仍在就记 FAIL 且保留标志，让 EXIT trap 再试。
    if iface_has_addr eth0 "$ETH0_IP"; then
        log_fail "eth0: 地址恢复失败，仍存在 $ETH0_IP"
        if [ "$CLEANUP_FAIL_REPORTED" -eq 0 ]; then
            add_result "eth0 地址恢复" "FAIL" "删除 $ETH0_IP 后地址仍在"
            CLEANUP_FAIL_REPORTED=1
        fi
        return 0
    fi
    ETH0_TEMP_STATIC=0
}

# --- 基本功能 ---

test_eth1() {
    log_info "=== 1.1 eth1 管理口（PC 直连，脚本上传链路） ==="
    local rc=0
    check_link eth1 || rc=$?
    if [ "$rc" -ne 0 ]; then
        # eth1 是强制的管理/上传链路，断了就无法继续产测，必须算失败
        log_fail "eth1: 不存在或 NO-CARRIER，管理/上传链路不可用"
        add_result "eth1 连通性" "FAIL" "eth1 不存在或 NO-CARRIER"
        return
    fi

    local cur_ip
    cur_ip=$(iface_ipv4 eth1)
    log_info "eth1: IP=${cur_ip:-无}"
    check_speed eth1

    # 不碰 eth1 地址：本脚本经 eth1 上传/回传，改地址会切断管理通道
    if ping -c 3 -W 2 -I eth1 "$PC_IP" >/dev/null 2>&1; then
        log_pass "eth1: ping $PC_IP OK"
        add_result "eth1 连通性" "PASS" ""
    else
        log_fail "eth1: ping $PC_IP 失败"
        add_result "eth1 连通性" "FAIL" "ping $PC_IP 失败"
    fi
}

test_eth0() {
    log_info "=== 1.2 eth0 业务口（局域网） ==="
    if ! iface_exists eth0; then
        log_warn "eth0 不存在"
        add_result "eth0 连通性" "SKIP" "eth0 不存在"
        return
    fi
    # admin-down 时读取 carrier 会报 EINVAL，看起来像“没插线”，会让本口永远测不到。
    # 先把接口拉起来再看载波，保证后续 DHCP/IP/ping 流程真的执行。
    ip link set eth0 up 2>/dev/null
    sleep 1

    local rc=0
    check_link eth0 || rc=$?
    if [ "$rc" -ne 0 ]; then
        # eth0 是业务口，桌面环境可能没接局域网，缺载波不算失败
        add_result "eth0 连通性" "SKIP" "eth0 NO-CARRIER"
        return
    fi
    check_speed eth0

    if ! ensure_eth0_ip; then
        add_result "eth0 IP 配置" "FAIL" "DHCP 与临时静态均未获得 IP"
        return
    fi
    add_result "eth0 IP 配置" "PASS" "$(iface_ipv4 eth0)"

    # 对端优先级：--eth0-peer > --eth0-gw > eth0 上的默认网关
    local peer="$ETH0_PEER"
    [ -z "$peer" ] && peer="$ETH0_GW"
    if [ -z "$peer" ]; then
        peer=$(ip route show default 2>/dev/null | awk '$0 ~ /dev eth0/ {print $3; exit}')
    fi

    if [ -z "$peer" ]; then
        # 桌面环境 eth0 可能只挂了板子自己，没有对端可 ping —— 这不算失败
        log_warn "eth0: 无 --eth0-peer 且 eth0 无默认网关，仅校验链路与速率"
        add_result "eth0 连通性" "SKIP" "无对端/网关，仅校验链路+速率"
        return
    fi

    if ping -c 3 -W 2 -I eth0 "$peer" >/dev/null 2>&1; then
        log_pass "eth0: ping $peer OK"
        add_result "eth0 连通性" "PASS" ""
    else
        log_fail "eth0: ping $peer 失败"
        add_result "eth0 连通性" "FAIL" "ping $peer 失败"
    fi
}

# --- 异常测试 ---

test_eth_exception() {
    log_info "=== 2. 网络异常测试 ==="

    # 网口存在性检查
    local eth_count=0
    for eth in eth0 eth1; do
        iface_exists "$eth" && eth_count=$((eth_count+1))
    done

    if [ "$eth_count" -ge 1 ]; then
        log_info "检测到 $eth_count 个网口"
        log_info "网线插拔异常/单通收发异常需人工配合验证"
        add_result "网络异常" "SKIP" "异常注入需人工操作，$eth_count 网口检测正常"
    else
        add_result "网络异常" "FAIL" "未检测到网口"
    fi
}

# --- 主流程 ---

main() {
    parse_args "$@"
    # 先挂 trap：任何后续异常/中断都能把临时静态 IP 收回去
    trap cleanup_eth0 EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM

    log_info "SE13 网络接口测试开始 (eth1 -> PC $PC_IP, eth0 临时IP $ETH0_IP)"

    test_eth1
    test_eth0
    test_eth_exception

    cleanup_eth0   # 先恢复再汇总，保证 sentinel 之前板子已是干净状态
    print_summary
}

main "$@"
