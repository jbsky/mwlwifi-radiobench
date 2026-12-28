#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""flood.py ADDRESS SECONDS - on the router: small datagrams to ADDRESS (port 9), a broadcast one included, at most one every 300 us; prints how many went."""
import socket
import sys
import time

s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
n, end = 0, time.time() + float(sys.argv[2])
while time.time() < end:
    try:
        n += s.sendto(bytes(100), (sys.argv[1], 9)) == 100
    except OSError:                                     # the queue is full
        pass
    time.sleep(0.0003)
print(n)
