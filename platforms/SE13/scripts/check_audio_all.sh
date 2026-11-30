#!/bin/sh
# 音频回环汇总：依次执行 case_a(group1 mux) 与 case_b(group2 直连)
# 平台以 linaro 执行，内部自动提权 (sudo 密码 linaro)

if [ "$(id -u)" -ne 0 ]; then
    printf 'linaro\n' | sudo -S -p '' sh "$0" "$@"
    exit $?
fi

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
FAIL=0

echo "=== Audio Loopback: case_a (IIS2 TX -> IIS1 RX, group1 mux) ==="
sh "$SCRIPT_DIR/check_audio_loopback.sh" case_a || FAIL=1
echo
echo "=== Audio Loopback: case_b (IIS4 RX -> IIS3 TX, group2 direct) ==="
sh "$SCRIPT_DIR/check_audio_loopback.sh" case_b || FAIL=1
echo

if [ "$FAIL" -eq 0 ]; then
    echo "QA_PASS_AUDIO"
    exit 0
else
    echo "QA_FAIL_AUDIO"
    exit 1
fi
