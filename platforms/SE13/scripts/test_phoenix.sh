#!/bin/sh
# 平台以 linaro 执行，涉及 pinmux/can/tty 需 root，自动提权（sudo 密码 linaro）
if [ "$(id -u)" -ne 0 ]; then
    printf 'linaro\n' | sudo -S -p '' sh "$0" "$@"
    exit $?
fi
date

# open 485
cvi_pinmux -w UART2_TX/UART2_TX > /dev/null
cvi_pinmux -w UART2_RX/UART2_RX > /dev/null
stty -F /dev/ttyS2 115200 cs8 -cstopb -parenb -crtscts

# open 232
cvi_pinmux -w GPIO2/UART4_TX > /dev/null
cvi_pinmux -w GPIO3/UART4_RX > /dev/null
stty -F /dev/ttyS4 115200 cs8 -cstopb -parenb -crtscts

# open can
# SE13 实测：标称 300000 时线上约 250k（与转换器 250k 匹配）；SE9 原脚本用的是 250000
CAN_BITRATE=${CAN_BITRATE:-250000}
ip link set can0 down
ip link set can0 up type can bitrate $CAN_BITRATE

sleep 5

# check can send to 485/232
cat /dev/ttyS2 &
pid_485=$!
cat /dev/ttyS4 &
pid_232=$!
rx_485_0=$(cat /proc/tty/driver/serial | grep "2:" | awk -F '[: ,]' '{ print $12 }')
rx_232_0=$(cat /proc/tty/driver/serial | grep "4:" | awk -F '[: ,]' '{ print $12 }')
cansend can0 -i 0x00 0x31 0x32 0x31 0x32 0x0a 0x0d
sleep 1
kill -9 $pid_485
kill -9 $pid_232
rx_485_1=$(cat /proc/tty/driver/serial | grep "2:" | awk -F '[: ,]' '{ print $12 }')
rx_232_1=$(cat /proc/tty/driver/serial | grep "4:" | awk -F '[: ,]' '{ print $12 }')
bytes_can_485=`expr $rx_485_1 - $rx_485_0`
bytes_can_232=`expr $rx_232_1 - $rx_232_0`
if [ $bytes_can_485 -ne 6 ]; then
	        echo "check can send to 485 failed"
		        echo "QA_FAIL_PHOENIX"
			        exit 1
fi
if [ $bytes_can_232 -ne 6 ]; then
	        echo "check can send to 232 failed"
		        echo "QA_FAIL_PHOENIX"
			        exit 1
fi

# check 485/232 send to can
ifconfig can0 down
ifconfig can0 up
candump can0 &
sleep 1
pid_can=$!
rx_can_0=$(ifconfig can0 | grep "RX packets" | awk '{print $5}')
echo 121212 > /dev/ttyS2
sleep 1
rx_can_1=$(ifconfig can0 | grep "RX packets" | awk '{print $5}')
echo 343434 > /dev/ttyS4
sleep 1
kill -9 $pid_can
rx_can_2=$(ifconfig can0 | grep "RX packets" | awk '{print $5}')
bytes_485_can=`expr $rx_can_1 - $rx_can_0`
bytes_232_can=`expr $rx_can_2 - $rx_can_1`
if [ $bytes_485_can -ne 8 ]; then
	        echo "check 485 send to can failed"
		        echo "QA_FAIL_PHOENIX"
			        exit 1
fi
if [ $bytes_232_can -ne 8 ]; then
	        echo "check 232 send to can failed"
		        echo "QA_FAIL_PHOENIX"
			        exit 1
fi


date
echo "QA_PASS_PHOENIX"


