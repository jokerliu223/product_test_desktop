#!/bin/bash
# SE9 以太网测试
# 适配: ifconfig→ip, 动态获取默认网关
date
GW=$(ip route | grep default | awk '{print $3}')
[ -z "$GW" ] && GW="192.168.1.1"
echo "eth0 test start, gateway=$GW"
ping $GW -c 3
if [ $? -ne 0 ]; then
	echo "eth0 test failed"
	echo "QA_FAIL_ETH"
	exit 1
fi
echo "eth0 test pass"
echo "QA_PASS_ETH"