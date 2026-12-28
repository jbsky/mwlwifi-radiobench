#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""foreign.py IFACE IP_ASKED [COUNT] - asks for an address (ARP) with the MAC of a machine that is not this interface, as a bridge does for what is behind it, and counts the
answers sent back to that MAC.  Over a 4-address link they arrive; over an ordinary client link the access point drops the question.  Raw sockets, Python alone."""
import socket
import struct
import sys
import time

dev, ip, n = sys.argv[1], sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 10
MAC = bytes.fromhex('02fee1900d01')
me = ip.rsplit('.', 1)[0] + '.77'
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
s.bind((dev, 0))
s.setsockopt(263, 1, struct.pack('iHH8s', socket.if_nametoindex(dev), 1, 0, b''))   # SOL_PACKET, PACKET_ADD_MEMBERSHIP, promiscuous: the answers are for another MAC
s.settimeout(0.3)
ask = b'\xff' * 6 + MAC + struct.pack('!HHHBBH', 0x0806, 1, 0x0800, 6, 4, 1) + MAC + socket.inet_aton(me) + b'\0' * 6 + socket.inet_aton(ip)
got = 0
for _ in range(n):
    s.send(ask)
    end = time.time() + 1
    while time.time() < end:
        try:
            f = s.recv(2048)
        except socket.timeout:
            continue
        if f[:6] == MAC and f[12:14] == b'\x08\x06' and f[20:22] == b'\0\2' and f[28:32] == socket.inet_aton(ip):
            got += 1
            break
print(f'{got}/{n}')
