#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""test_measure.py - the figures and the remarks of measure.py on made-up answers: no router, no client, one second"""
import contextlib
import io
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import measure as me  # noqa: E402

bad = n = 0


def check(name, got, want):
    global bad, n
    n += 1
    if got != want:
        bad += 1
        print('FAIL', name, 'gives', got, 'instead of', want)


# the order of the runs
v = me.variants('off: echo 0 > /x:y\non: echo 1 > /x:y\n')
check('settings in turn', [x[2][0] for x in me.order(2, ['a'], v)], ['off', 'on', 'on', 'off'])
check('the command of a setting', v[0][1], 'echo 0 > /x:y')
check('no setting', me.order(1, ['a'], me.variants('')), [(0, 'a', ('', ''))])
check('pings without traffic, once for each setting', [x[:2] for x in me.order(2, ['A:0:idle', 'a'], me.variants(''))], [(0, 'A:0:idle'), (0, 'a'), (1, 'a')])

# a capture: 30 pings, each one sent again after 0.3 ms and acknowledged after 0.95 ms
ROUTER, CLIENT = bytes(5) + b'\1', bytes(5) + b'\2'


def packet(us, kind, flags=0):
    return struct.pack('<IIII', us // 10**6, us % 10**6, 34, 34) + struct.pack('<HHI', 0, 8, 0) + bytes([kind, flags, 0, 0]) + CLIENT + ROUTER + bytes(10)


seen = bytes(24) + b''.join(packet(20000 * i, 0x88) + packet(20000 * i + 300, 0x88, 8) + packet(20000 * i + 950, 0x94) for i in range(30))
check('from the question to the answer, retries left out', me.in_the_air(seen, '00:00:00:00:00:01', '00:00:00:00:00:02'), 0.95)
check('too few pings', me.in_the_air(seen[:200], '00:00:00:00:00:01', '00:00:00:00:00:02'), None)

# the counters
check('A-MPDUs by rate', me.hist('SU: <4:1 >=250:10\nMU: <4:0\n\nSTA 02:00:00:00:00:01\nTOTAL MPDU tx pkt: 2500\n* ht80_sgi_3SS_MCS 9 : 100, 9, 0, 0, 0, 1\n  ht80_lgi_3SS_MCS 5 : 7, 7, 0, 0, 0, 0\n'),
      {'02:00:00:00:00:01': {'rates': {'3SS MCS9 ht80': [100, 9, 0, 0, 0, 1], '3SS MCS5 ht80 lgi': [7, 7, 0, 0, 0, 0]}, 'mpdus': 2500}})
check('A-MPDUs by rate, 802.11n', me.hist('STA 02:00:00:00:00:01\nTOTAL MPDU tx pkt: 50\n*ht40_sgi_MCS 7\t    :          5,         4,         0,         0,         1,         0\n ht20_lgi_MCS15\t    : 2, 2, 0, 0, 0, 0\n 54 Mbps             :  9, 9, 0, 0, 0, 0\n'),
      {'02:00:00:00:00:01': {'rates': {'MCS7 ht40': [5, 4, 0, 0, 1, 0], 'MCS15 ht20 lgi': [2, 2, 0, 0, 0, 0]}, 'mpdus': 50}})
st = me.stations('Station 02:00:00:00:00:01 (on x)\n\ttx packets:\t70\n\ttx retries:\t5\n\ttx duration:\t900 us\n\tsignal:  \t-61 [-62, -70] dBm\n\ttx bitrate:\t6.0 MBit/s\n')
check('counters of a station', [st['02:00:00:00:00:01'][k] for k in ('packets', 'retries', 'tx_us', 'signal')], [70, 5, 900, -61])
check('iperf3 without an answer', me.iperf('unable to connect'), {'error': 'unable to connect'})


# what the report says
def made(idle=40, drops=0, lossy=0, pings=0, thrown=0, **more):
    m = {'mbps': 700, 'curve': [700] * 4, 'each': [700], 'retrans': 0, 'rtt_ms': 9.0, 'cwnd_k': 500, 'ping': f'ping 7.0 ms, p90 9.0, lost {pings}', 'signal': -60, 'rates': {},
         'mcs': {'3SS MCS9 ht80': [100, 9, 0, 0, 0, lossy]}, 'mpdus': 2500, 'tx_us': 4000000, 'rx_us': 0, 'retries': 10, 'failed': 0, 'packets': 100, 'rx_packets': 0, 'rx_drop': 0,
         'client_radio': {'packets': 0, 'rx_packets': 99, 'retries': 0, 'failed': 0, 'rx_drop': thrown}, 'machine': {'idle': [50, idle, 90], 'softnet_drops': drops, 'softnet_squeeze': 0}} | more
    return {'image': 'x', 'scenario': 'A:4:down', 'seconds': 8, 'air': {'busy': 70, 'transmit': 60}, 'aqm_drops': 0,
            'router': {'idle': [60, 60, 60], 'temp': [60], 'kernel_lines': 0, 'softnet_drops': 0, 'softnet_squeeze': 0}, 'clients': {'A': m}}


def told(*runs):
    with contextlib.redirect_stdout(io.StringIO()) as o:
        me.report(runs)
    return o.getvalue()


def remarks(*runs):
    return told(*runs).split('To look at:\n')[1].splitlines()


for name, runs, want in (('a client with room', [made()], 'nothing stands out'),
                         ('a busy core', [made(idle=4)], 'A:4:down x A: the client has a core at its limit: not a figure of the router'),
                         ('packets dropped', [made(drops=500)], 'A:4:down x A: the client drops packets it has received'),
                         ('pings lost', [made(pings=36)], 'A:4:down x A: 36 pings lost'),
                         ('frames thrown away', [made(thrown=15)], 'A:4:down x A: the radio of the client throws away 15% of the frames it receives'),
                         ('a client that hears badly', [made(noise=-82)], 'A:4:down x A: the client hears -82 dBm of noise: it may be the one that is deaf'),
                         ('a client that hears well', [made(noise=-100)], 'nothing stands out'),
                         ('a client too near', [made(signal=-16)], 'A:4:down x A: the client is too near, -16 dBm: move it away'),
                         ('a run that failed', [made(), made(error='no route')], 'A:4:down x A: 1 of 2 runs failed'),
                         ('only runs that failed', [made(error='no route')], 'A:4:down x A: all 1 runs failed')):
    check(name, remarks(*runs), [want])
check('a rate that loses', '(lossy 10%)' in told(made(lossy=1)), True)
check('a rate that does not', 'lossy 0' in told(made()) or '(lossy' in told(made()), False)
check('frames per A-MPDU', told(made()).splitlines()[1].split()[26], '25')
check('frames per A-MPDU, not known', told(made(mcs={})).splitlines()[1].split()[26], '-')
check('without tx_hist, the rate of iw', told(made(mcs={}, rates={'866.7 MBit/s': 7})).splitlines()[1].endswith('866.7 MBit/s'), True)

print('test_measure:', f'{bad} FAIL of {n}' if bad else f'ok ({n} cases)')
sys.exit(bad > 0)
