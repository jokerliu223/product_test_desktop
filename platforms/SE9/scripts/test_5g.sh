#!/bin/bash
date

test_fail() {
	echo "QA_FAIL_5G"
	exit 1
}

cp test_5g/80-net-setup-link.rules /etc/udev/rules.d/
cp test_5g/lteModem.py /usr/sbin/lteModem.py
cp test_5g/lteModemCfg.ini /usr/sbin/lteModemCfg.ini
sync

udevadm control --reload-rules
udevadm trigger
ifconfig usb0 down

lsusb | grep 'FM650'
if [ $? -ne 0 ]; then
	echo "check 5g device failed"
	test_fail
fi

systemctl restart lteModemManager
if [ $? -ne 0 ]; then
	echo "restart lteModemManager failed"
	test_fail
fi

sleep 30

ifconfig -a | grep 'usb0'
if [ $? -ne 0 ]; then
	echo "check USB NIC failed"
	test_fail
fi

MAX_RETRY=3
RETRY_COUNT=0
CONNECTED=false

while [ $RETRY_COUNT -lt $MAX_RETRY ]; do
	echo "Trying to connect to the Internet ($((RETRY_COUNT+1))/$MAX_RETRY)..."

	if ping -I usb0 -c 4 www.baidu.com 2>&1; then
	    CONNECTED=true
	    break
	fi

	RETRY_COUNT=$((RETRY_COUNT+1))

	if [ $RETRY_COUNT -lt $MAX_RETRY ]; then
		echo "Connection failed, retry after 30 seconds"
		sleep 30
	fi
done

if ! $CONNECTED; then
	echo "Unable to connect to the Internet"
	test_fail
fi

systemctl stop lteModemManager
if [ $? -ne 0 ]; then
	echo "stop lteModemManager failed"
	test_fail
fi

ifconfig usb0 down

date
echo "QA_PASS_5G"
