#!/bin/bash
date

lspci | grep 'b852'
if [ $? -ne 0 ]; then
	echo "check wifi device failed"
	echo "QA_FAIL_WIFI"
	exit 1
fi

lsmod | grep '8852be'
if [ $? -ne 0 ]; then
	if [ ! -f "/mnt/system/ko/3rd/8852be.ko" ]; then
	    echo "8852be.ko does not exist"
		echo "QA_FAIL_WIFI"
		exit 1
	fi

	insmod /mnt/system/ko/3rd/8852be.ko
	if [ $? -ne 0 ]; then
		echo "Failed to load 8852be.ko"
		echo "QA_FAIL_WIFI"
		exit 1
	fi
fi

ifconfig -a | grep -E 'wlan0|wlp1s0'
if [ $? -ne 0 ]; then
	echo "No wlan0 or wlp1s0 interface detected"
	echo "QA_FAIL_WIFI"
	exit 1
fi

date
echo "QA_PASS_WIFI"
