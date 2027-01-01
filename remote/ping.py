#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""ping.py HOST SECONDS SOURCE - 50 pings a second: the median, the 90th percentile and how many were lost.  Several at once do not take the answers of each other."""
import select
import socket
import struct
import sys
import time

host, secs, source, ID = sys.argv[1], float(sys.argv[2]), sys.argv[3], 0x5a5a
s = socket.socket(socket.AF_INET, socket.SOCK_RAW, 1)
s.bind((source, 0))
s.setblocking(False)


def request(seq):
    b = struct.pack('!BBHHH', 8, 0, 0, ID, seq) + b'x' * 56
    n = sum(struct.unpack(f'!{len(b) // 2}H', b))
    n = (n >> 16) + (n & 0xffff)
    return b[:2] + struct.pack('!H', ~(n + (n >> 16)) & 0xffff) + b[4:]


time.sleep(0.5)
start = following = time.monotonic()
seq, sent, ms = 0, {}, []
while time.monotonic() < start + secs + 0.3:
    now = time.monotonic()
    if following <= now < start + secs:
        try:
            s.sendto(request(seq), (host, 0))
            sent[seq] = now
        except OSError:
            pass
        seq += 1
        following += 0.02
    if select.select([s], [], [], max(0, min(0.02, following - time.monotonic())))[0]:
        try:
            d = s.recv(2000)
        except OSError:
            continue
        kind, _, _, i, q = struct.unpack('!BBHHH', d[20:28])
        if d[12:16] == socket.inet_aton(host) and kind == 0 and i == ID and q in sent:
            ms.append((time.monotonic() - sent.pop(q)) * 1000)
ms.sort()
print(f'ping {ms[len(ms) // 2]:.1f} ms, p90 {ms[len(ms) * 9 // 10]:.1f}, lost {seq - len(ms)}' if ms else f'ping none of {seq}')
