#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""uapsd_sta.py MON BSSID CLIENT SSID SP - a client with U-APSD made of injected frames, on the host of the client (row "U-APSD of a client").  It joins an open BSS, asks for
U-APSD on its four access categories with SP frames at most in a service period, sleeps, says "asleep" on its output; one second later it sends a trigger (QoS Null), a second one, wakes, leaves.
The router must have sent its frames meanwhile.  Output: what came in, one line per frame: the time, held | sp1 | sp2 | awake, the sequence number, more data, end of the service period.
With SP 0 it asks for no U-APSD: it says "joined", falls asleep 1.5 s later, in the middle of what the router sends, then asks for its frames with three PS-Polls: poll1 | poll2 | poll3.
MON is a monitor interface on the channel; the address of CLIENT must be that of an interface which is up, idle, on the same radio: it acknowledges."""
import select
import socket
import struct
import sys
import time

mon, ssid, sp = sys.argv[1], sys.argv[4], {2: 1, 4: 2, 6: 3}.get(int(sys.argv[5]), 0)
bss, sta = (bytes(int(x, 16) for x in m.split(':')) for m in sys.argv[2:4])
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
s.bind((mon, 0))
RT = struct.pack('<BBHI', 0, 0, 8, 0)
el = lambda i, b: bytes([i, len(b)]) + b
seq = [0]
poll = not int(sys.argv[5])


def send(fc, body, flags=0):
    seq[0] += 0x10
    s.send(RT + struct.pack('<BBH', fc, flags, 0x013a) + bss + sta + bss + struct.pack('<H', seq[0]) + body)


def heard(secs):
    """the frames of the router to this client during secs, once each"""
    end, last = time.time() + secs, None
    while (left := end - time.time()) > 0:
        if select.select([s], [], [], left)[0]:
            f = s.recv(4096)
            f = f[struct.unpack_from('<H', f, 2)[0]:]
            if len(f) >= 24 and f[4:10] == sta and f[10:16] == bss:
                key = f[0], f[22:24]
                if key != last or not f[1] & 8:
                    yield f
                last = key


def answer(fc, send_it):
    for _ in range(5):                                      # nobody repeats an injected frame
        send_it()
        for f in heard(0.3):
            if f[0] == fc:
                return f
    sys.exit(f'no answer of type {fc:#x}')


def watch(what, secs):
    for f in heard(secs):
        if f[0] & 0xC == 8 and not f[0] & 0x40:             # data, not empty
            q = f[24] if f[0] & 0x80 else 0
            print(f'{time.time() - t0:.3f} {what} {struct.unpack_from("<H", f, 22)[0] >> 4} {f[1] >> 5 & 1} {q >> 4 & 1}', flush=True)


answer(0xB0, lambda: send(0xB0, struct.pack('<HHH', 0, 1, 0)))
a = answer(0x10, lambda: send(0x00, struct.pack('<HH', 0x0401, 10) + el(0, ssid.encode()) + el(1, bytes.fromhex('82848b960c121824')) + el(50, bytes.fromhex('3048606c')) +
                              el(221, bytes.fromhex('0050f2020001') + bytes([0 if poll else sp << 5 | 0xF]))))
if a[26:28] != b'\0\0':
    sys.exit(f'refused: status {a[26]}')
aid = struct.unpack_from('<H', a, 28)[0]
if poll:
    print('joined', flush=True)
time.sleep(1.5 if poll else 0.5)
t0 = time.time()
for _ in range(3):
    send(0x48, b'', 0x11)                                   # Null, to the router, asleep from now on
print('asleep', flush=True)
watch('held', 2.5)
for what in ('poll1', 'poll2', 'poll3') if poll else ():
    s.send(RT + struct.pack('<BBH', 0xA4, 0x10, aid | 0xC000) + bss + sta)
    watch(what, 0.4)
for what in () if poll else ('sp1', 'sp2'):
    send(0xC8, b'\0\0', 0x11)                               # QoS Null of the best effort category: a trigger
    watch(what, 0.7)
send(0x48, b'', 0x01)
watch('awake', 0.7)
send(0xC0, struct.pack('<H', 3))
