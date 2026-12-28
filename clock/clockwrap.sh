#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# clockwrap.sh PHY RADIO [SECONDS|show] - runs on a WRT3200ACM with a driver built with fwmem.patch.  The clock of the 88W8964 (its low word: 32 bits, us)
# is put SECONDS (default 10) before it goes back to zero while the radio is on without sending beacons, as with a client or a scan, and the channel is changed after
# that.  RED: the firmware does not answer any more, only a restart of the router brings the radio back.
P=$1; R=$2; S=${3:-10}; D=/sys/kernel/debug/ieee80211/$P/mwlwifi; cd $D || exit 2
rd() { echo "$1 1" > fwmem && cat fwmem; }
wr() { echo "$1 = $2" > fwmem; }
show() { echo "$(cut -d' ' -f1 /proc/uptime) clock $(rd 8000a604):$(rd 8000a600) next beacon $(rd 8000a608) timed $(rd 8000a644)"; }
to() { awk '{s += $11} END {print s + 0}' hostcmd_stats; }
f=$(iw phy $P info | awk '/\* [0-9.]+ MHz \[/ && !/disabled|radar/ {print int($2)}' | sed -n 1,2p | tr '\n' ' '); set -- $f; [ $# = 2 ] || { echo 'no two channels'; exit 2; }
show; a=$(to)
[ "$S" = show ] && exit
wifi down $R; sleep 3
iw phy $P interface add wrap0 type monitor && ip link set wrap0 up && iw dev wrap0 set freq $1; sleep 1; show
c=$(printf %x $((4294967296 - S * 1000000))); wr 8000a600 $c; wr 8000a604 0; wr 8000a608 $c; wr 8000a60c 0; wr 8000a640 3; show
sleep $((S + 2)); show
iw dev wrap0 set freq $2; sleep 12; on=$(iw dev wrap0 info | grep -c "($2 MHz)")
b=$(to); [ "$a" = "$b" ] && show
if [ "$a" = "$b" ] && [ "$on" != 1 ]; then iw dev wrap0 del; wifi up $R; echo "nothing shown: the channel was not changed"; exit 2; fi
if [ "$a" = "$b" ]; then
	iw dev wrap0 del; wifi up $R
	echo "GREEN the channel changes after the clock went back to zero"
else
	echo "RED $((b - a)) commands without an answer: $(dmesg | grep 'timed out' | sed -n '$p')"; iw dev wrap0 del; exit 1
fi
