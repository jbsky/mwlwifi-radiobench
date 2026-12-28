#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""held.py DEV IP MAC N - on the router: N echo requests of 84 bytes to a client asleep.  The neighbour entry is fixed first, so that they wait in the
firmware and not behind the ARP probes of the router.  (The ping and the ip of BusyBox take neither an interval below 1 s nor a neighbour.)"""
import fcntl
import socket
import struct
import sys
import time

dev, ip, mac, n = sys.argv[1], sys.argv[2], bytes(int(x, 16) for x in sys.argv[3].split(':')), int(sys.argv[4])
req = struct.pack('=HH4s8x', socket.AF_INET, 0, socket.inet_aton(ip)) + struct.pack('=H14s', 1, mac) + struct.pack('=i16x16s', 0x02 | 0x04, dev.encode())
fcntl.ioctl(socket.socket(socket.AF_INET, socket.SOCK_DGRAM), 0x8955, req)	# SIOCSARP, complete and permanent
s = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP)
for k in range(n):
    p = struct.pack('>BBHHH', 8, 0, 0, 0x8964, k) + bytes(56)
    c = sum(struct.unpack('>32H', p))
    c = (c >> 16) + (c & 0xFFFF)
    s.sendto(p[:2] + struct.pack('>H', ~(c + (c >> 16)) & 0xFFFF) + p[4:], (ip, 0))
    time.sleep(0.1)
print(f'held: {n} echo requests sent')
