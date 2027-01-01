#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""measure.py - the throughput of a radio with every measure at both ends, so that one trial shows where the limit is: the air, the router or the client.

  measure.py [-c FILE] [-b 2|5] [-l] [-k WORDS] [-o FILE.jsonl] [-B FILE.jsonl] [-n NAME] [--force]
     -c, -b and --force: as for radiobench.py, with the same bench.conf
     -l lists the runs; -k gives others, separated by ;
     -o adds one line per run to a file; -B shows the runs of such a file beside the new ones
     -n the name of what is tried (default: the first digits of the firmware and of the module)
     ROUNDS=2 times each, for SECS=8 seconds; KEEP=directory: the capture of the third machine (ear), with the addresses of the neighbours in it
  measure.py report FILE.jsonl...
     the report again, of one file or more

A run is CLIENTS:CONNECTIONS:WAY[:UDP RATE]: A:4:down, A:1:up, A:16:down:50M, A:0:idle (only pings, 30 s).  Down is from the router to the client.  A is the client of bench.conf, B the small
radio of a WRT3200ACM (third_phy), A+B both at once.
The report gives the medians, one row per run, name and client; then the packets, the losses and the retries; then what stands out.
The router itself sends and receives: its processor works more than for a user behind it.

"measure.py run" does the same with an access point and clients that are already there.  Its settings come from the environment: R router, CL and CLIENT2 clients, AP_IF access point, AP_PHY its
radio, STA_IF interface of the clients, STA_PID file with the number of a process beside the client that is a radio of the router, AP_IP, A_IP, B_IP, IMG name, OUT file, SCENARIOS runs; and
if needed PORT of iperf3, PING where ping.py is on the router, AIR=root@HOST:phy the third machine, FROM=root@HOST a machine that sends and receives through the router, VARIANTS settings to
compare without a restart, one "NAME: command for the router" per line, each run being made with each of them in turn."""
import json
import os
import re
import signal
import statistics as S
import struct
import subprocess
import sys
import threading
import time

NEEDED = ('AP_IF', 'AP_PHY', 'STA_IF', 'STA_PID', 'AP_IP', 'A_IP', 'B_IP')
CONF = {k: os.environ.get(k, '') for k in NEEDED + ('R', 'CL', 'CLIENT2', 'FROM', 'AIR', 'KEEP', 'B_IF')} | {'PING': os.environ.get('PING', '/tmp/measure_ping.py'), 'PORT': os.environ.get('PORT', '5201')}
SSH = ['ssh', '-o', 'ConnectTimeout=6']
BOTH = """echo @cpu; grep ^cpu /proc/stat; echo @softnet; cat /proc/net/softnet_stat; echo @snmp; grep -hE '^(Tcp|Udp|TcpExt)' /proc/net/snmp /proc/net/netstat
echo @temp; cat /sys/class/thermal/thermal_zone*/temp 2>/dev/null; echo @kernel; dmesg | wc -l; echo @stations; """
NOISE, NEAR = -90, -25        # dBm: above them, the client hears badly, or is so near that its receiver is overloaded
COUNTED = ('InSegs', 'OutSegs', 'RetransSegs', 'TCPOFOQueue', 'TCPRcvCoalesce', 'TCPTimeouts', 'TCPRcvCollapsed', 'TCPRcvQDrop', 'TCPBacklogDrop', 'InErrors', 'RcvbufErrors')


def ssh(h, c, t=60):
    return subprocess.run(SSH + [h, c], stdin=subprocess.DEVNULL, capture_output=True, timeout=t, text=True, errors='replace').stdout


# ---- the two ends, before and after a run

def at_router():
    ap, d = CONF['AP_IF'], f"/sys/kernel/debug/ieee80211/{CONF['AP_PHY']}"
    return (BOTH + f"iw dev {ap} station dump; echo @survey; iw dev {ap} survey dump | grep -A6 'in use'; echo @aqm; cat {d}/aqm {d}/netdev:{ap}/stations/*/aqm 2>/dev/null; "
            f"echo @tx_hist; cat {d}/mwlwifi/tx_hist 2>/dev/null")


def at_client(c):
    return there(c) + BOTH + f"$NS iw dev {interface(c)} station dump; echo @survey; $NS iw dev {interface(c)} survey dump | grep -A3 'in use'"


def host(c):
    return CONF['CL' if c == 'A' else 'CLIENT2']


def interface(c):
    return c == 'B' and CONF['B_IF'] or CONF['STA_IF']


def there(c):
    """what to put before iw for client c: the third radio of the router itself is in a network of its own"""
    into = f'import os, sys; os.setns(os.open(f"/proc/{{open("{CONF["STA_PID"]}").read().strip()}}/ns/net", 0)); os.execvp(sys.argv[1], sys.argv[1:])'
    return f"ns() {{ python3 -c '{into}' \"$@\"; }}; NS=ns; " if host(c) == CONF['R'] else 'NS=; '


def sections(text):
    return {p.split('\n', 1)[0]: p.split('\n', 1)[1] for p in re.split(r'^@', text, flags=re.M)[1:]}


def stations(text):
    """address -> its counters"""
    o = {}
    for b in re.split(r'^Station ', text, flags=re.M)[1:]:
        d = dict(re.findall(r'^\s+([\w ]+):\s+(.*)$', b, flags=re.M))
        o[b[:17]] = {k: int(re.match(r'-?\d+', d.get(w, '0')).group()) for k, w in (
            ('tx_us', 'tx duration'), ('rx_us', 'rx duration'), ('retries', 'tx retries'), ('failed', 'tx failed'), ('packets', 'tx packets'), ('rx_packets', 'rx packets'),
            ('rx_drop', 'rx drop misc'), ('signal', 'signal'))} | {'rx_rate': d.get('rx bitrate', '')}
    return o


def hist(text):
    """tx_hist of the driver, for each station: how many A-MPDUs went out at each rate, then the reports on the loss of that rate (under 6 %, 6, 12, 20, 30 and more); and its frames"""
    sta = {}
    for b in re.split(r'^STA ', text, flags=re.M)[1:]:
        rates = {}
        for l in b.splitlines():
            m = re.match(r'[* ]*(\w+?)_(sgi|lgi)_(\dSS_)?MCS\s*(\d+)\s*:([\d, ]+)', l)
            if m:
                rates[f'{(m[3] or "").replace("_", " ")}MCS{m[4]} {m[1]}{"" if m[2] == "sgi" else " lgi"}'] = [int(x) for x in m[5].replace(' ', '').strip(',').split(',')]
        t = re.search(r'tx pkt: (\d+)', b)
        sta[b[:17]] = {'rates': rates, 'mpdus': int(t[1]) if t else 0}
    return sta


def machine(a, b):
    """what a machine did between two snapshots"""
    o = {}
    rows = [[list(map(int, l.split()[1:9])) for l in s['cpu'].strip().splitlines()] for s in (a, b)]
    d = [[q - p for p, q in zip(x, y)] for x, y in zip(*rows)]
    o['idle'] = [round(100 * x[3] / max(1, sum(x))) for x in d]
    o['soft'] = [round(100 * x[6] / max(1, sum(x))) for x in d]
    net = [[[int(v, 16) for v in l.split()[:3]] for l in s['softnet'].strip().splitlines()] for s in (a, b)]
    o['softnet_drops'], o['softnet_squeeze'] = (sum(y[i] - x[i] for x, y in zip(*net)) for i in (1, 2))
    c = []
    for s in (a, b):
        L, n = [l.split() for l in s['snmp'].strip().splitlines()], {}
        for h, v in zip(L[::2], L[1::2]):
            n.update({h[0] + k: int(x) for k, x in zip(h[1:], v[1:])})
        c.append(n)
    for k in c[1]:
        if k.split(':')[1] in COUNTED and c[1][k] - c[0].get(k, 0):
            o[k] = c[1][k] - c[0].get(k, 0)
    o['temp'] = [int(x) // 1000 for x in b['temp'].split()]
    o['kernel_lines'] = int(b['kernel']) - int(a['kernel'])
    return o


def iperf(text):
    try:
        d = json.loads(text)
        e = d['end']
    except (ValueError, KeyError):
        return {'error': text[-200:]}
    r = e.get('sum_received') or e.get('sum') or {}
    snd = [x['sender'] for x in e.get('streams', []) if 'sender' in x]
    each = [(x.get('receiver') or x.get('sender') or x.get('udp'))['bits_per_second'] / 1e6 for x in e.get('streams', [])]
    return {'mbps': round(r.get('bits_per_second', 0) / 1e6, 1), 'curve': [round(i['sum']['bits_per_second'] / 1e6) for i in d['intervals']], 'each': [round(x, 1) for x in each],
            'retrans': e.get('sum_sent', {}).get('retransmits'), 'rtt_ms': round(S.mean([x.get('mean_rtt', 0) for x in snd] or [0]) / 1000, 1),
            'cwnd_k': round(S.mean([x.get('max_snd_cwnd', 0) for x in snd] or [0]) / 1024), 'udp_lost_pct': (e.get('sum') or {}).get('lost_percent')}


# ---- the air, heard by another machine

def frames(d):
    """time in s, and 802.11 frame, of each packet of a pcap with radiotap headers"""
    nano, o = d[:4] == b'\x4d\x3c\xb2\xa1', 24
    while o + 16 <= len(d):
        s, u, n, _ = struct.unpack_from('<IIII', d, o)
        p = d[o + 16:o + 16 + n]
        o += 16 + n
        if len(p) >= 4:
            yield s + u / (1e9 if nano else 1e6), p[struct.unpack_from('<H', p, 2)[0]:]


def in_the_air(d, ap, sta):
    """ms from each ping of the access point to the end of the answer, seen from outside.  The end is the Block Ack that the access point sends: many monitors do not
    get the frames of others in A-MPDUs, but all get that one"""
    ap, sta = (bytes.fromhex(a.replace(':', '')) for a in (ap, sta))
    asked, ms = None, []
    for t, f in frames(d):
        if len(f) < 16 or f[4:10] != sta or f[10:16] != ap:
            continue
        if f[0] == 0x88 and not f[1] & 8:       # QoS data, not a retry
            asked = t
        elif f[0] == 0x94 and asked is not None:
            ms.append((t - asked) * 1000)
            asked = None
    return round(S.median(ms), 2) if len(ms) > 20 else None


def listen(secs):
    ear, phy = CONF['AIR'].rsplit(':', 1)
    c = (f'iw phy {phy} interface add airmon type monitor flags control otherbss && ip link set airmon up && timeout {secs} tcpdump -i airmon -s 120 -w - 2>/dev/null; iw dev airmon del')
    return subprocess.run(SSH + [ear, c], stdin=subprocess.DEVNULL, capture_output=True, timeout=secs + 30).stdout


# ---- one run

IDLE = {'mbps': 0, 'curve': [0], 'each': [0], 'retrans': 0, 'rtt_ms': 0, 'cwnd_k': 0}       # A:0:idle, only the pings: 30 s, once for each setting


def run(name, sc, secs):
    router = CONF['R']
    who, conn, way, *udp = sc.split(':')
    who, out = who.split('+'), {}
    secs = 30 if conn == '0' else secs

    def go(k, f, *a):
        def w():
            out[k] = f(*a)
        t = threading.Thread(target=w)
        t.start()
        return t

    def snap(tag):
        for t in [go((tag, 'router'), ssh, router, at_router())] + [go((tag, c), ssh, host(c), at_client(c)) for c in who]:
            t.join()

    snap('a')
    opt = f"-p {CONF['PORT']} -P {conn} -t {secs} -i 0.5 -J {'-R' if way == 'up' else ''} {'-u -b ' + udp[0] if udp else ''}"
    ts = [go(('iperf', c), ssh, CONF['FROM'] or router, f'iperf3 -c {CONF[c + "_IP"]} {opt}', secs + 40) for c in who if conn != '0']
    ts += [go(('ping', c), ssh, router, f'sleep 1; python3 {CONF["PING"]} {CONF[c + "_IP"]} {secs - 2} {CONF["AP_IP"]}', secs + 40) for c in who]
    if conn == '0' and CONF['AIR']:
        ts.append(go('air', listen, secs))
    ts.append(go('rates', ssh, router, f"for i in $(seq {secs - 1}); do sleep 1; iw dev {CONF['AP_IF']} station dump | "
                 "awk '/^Station/{s=$2} /tx bitrate/{sub(/.*tx bitrate:[ \\t]*/,\"\"); print s, $0}'; done", secs + 40))
    for t in ts:
        t.join()
    snap('b')
    a, b = ({k: sections(out[(t, k)]) for k in ['router'] + who} for t in 'ab')
    o = {'image': name, 'scenario': sc, 'from': CONF['FROM'] and 'behind' or 'router', 'time': time.strftime('%F %T'), 'seconds': secs, 'router': machine(a['router'], b['router']), 'clients': {}}
    sv = [{k: int(v) for k, v in re.findall(r'channel (\w+) time:\s+(\d+)', s['router']['survey'])} for s in (a, b)]
    act = max(1, sv[1].get('active', 0) - sv[0].get('active', 0))
    o['air'] = {k: round(100 * (sv[1].get(k, 0) - sv[0].get(k, 0)) / act) for k in ('busy', 'receive', 'transmit')}
    aq = [sum(int(x) for x in re.findall(r'(?m)^\d+ \d+ \d+ \d+ \d+ (\d+) \d+ \d+ \d+ \d+ \d+ 0x', s['router']['aqm'])) for s in (a, b)]
    o['aqm_drops'] = aq[1] - aq[0]
    sa, sb = (stations(s['router']['stations']) for s in (a, b))
    ha, hb = (hist(s['router']['tx_hist']) for s in (a, b))
    for c in who:
        mac = re.search(r'addr[: ]+([0-9a-f:]{17})', ssh(host(c), there(c) + f'$NS iw dev {interface(c)} info'))[1]
        o['clients'][c] = client(c, mac, out, [(s[c], r.get(mac, {}), h.get(mac, {'rates': {}, 'mpdus': 0})) for s, r, h in ((a, sa, ha), (b, sb, hb))], conn == '0')
        if CONF['KEEP'] and out.get('air'):
            os.makedirs(CONF['KEEP'], exist_ok=True)
            with open(os.path.join(CONF['KEEP'], re.sub(r'\W+', '-', f'air {name} {c}') + '.pcap'), 'wb') as f:
                f.write(out['air'])
    return o


def client(c, mac, out, both, idle):
    """what both ends know of the link of client c: before and after, its own snapshot, its counters and its rates at the router"""
    (sa, x, ha), (sb, y, hb) = both
    r = [l.split(' ', 1)[1] for l in out['rates'].splitlines() if l.startswith(mac)]
    m = {**(IDLE if idle else iperf(out[('iperf', c)])), 'ping': out[('ping', c)].strip(), 'machine': machine(sa, sb), 'signal': y.get('signal'), 'rx_rate': y.get('rx_rate'),
         'rates': {k: r.count(k) for k in dict.fromkeys(r)}}
    for k in ('tx_us', 'rx_us', 'retries', 'failed', 'packets', 'rx_packets', 'rx_drop'):
        m[k] = y.get(k, 0) - x.get(k, 0)
    m['air_ms'] = in_the_air(out['air'], ssh(CONF['R'], f'cat /sys/class/net/{CONF["AP_IF"]}/address').strip(), mac) if out.get('air') else None
    ca, cb = (next(iter(stations(s['stations']).values()), {}) for s in (sa, sb))      # the same link as the client counts it
    noise = re.search(r'noise:\s*(-\d+)', sb.get('survey', ''))
    m['noise'] = int(noise[1]) if noise else None
    m['client_radio'] = {k: cb.get(k, 0) - ca.get(k, 0) for k in ('packets', 'rx_packets', 'retries', 'failed', 'rx_drop')} | {'signal': cb.get('signal')}
    m['mcs'] = {k: d for k, v in hb['rates'].items() if (d := [p - q for p, q in zip(v, ha['rates'].get(k, [0] * len(v)))])[0] > 0}
    m['mpdus'] = hb['mpdus'] - ha['mpdus']
    return m


def line(o):
    s = f"{o['image']:<9} {o['scenario']:<14}"
    for c, m in o['clients'].items():
        if 'error' in m:
            s += f" | {c} FAILED {m['error'][-80:]!r}"
            continue
        s += (f" | {c} {m['mbps']:.0f} Mbit/s (min {min(m['curve'] or [0])}, each {min(m['each'] or [0]):.0f}-{max(m['each'] or [0]):.0f}), {m['retrans']} rtx, rtt {m['rtt_ms']}, {m['ping']}, "
              f"air tx {m['tx_us'] // 10000 / o['seconds']:.0f}% rx {m['rx_us'] // 10000 / o['seconds']:.0f}%, retries {100 * m['retries'] / max(1, m['packets']):.0f}%, {m['signal']} dBm, "
              f"cpu idle {m['machine']['idle'][1:]}")
    return s + f" | router idle {o['router']['idle'][1:]} | channel busy {o['air']['busy']}%, sends {o['air']['transmit']}%"


# ---- the report

def med(v):
    return S.median([x for x in v if x is not None] or [0])


def table(head, rows):
    w = [max(len(str(x)) for x in c) for c in zip(head, *rows)]
    for l in [head] + rows:
        print(' '.join(str(x).ljust(n) if i < 2 or i == len(head) - 1 else str(x).rjust(n) for i, (x, n) in enumerate(zip(l, w))).rstrip())


def mix(runs):
    """the rates of the A-MPDUs sent, or the one that iw showed most often when the driver has no tx_hist"""
    mcs, rates = {}, {}
    for m in runs:
        for k, n in m['mcs'].items():
            mcs[k] = [p + q for p, q in zip(n, mcs.get(k, [0] * len(n)))]
        for k, n in m['rates'].items():
            rates[k] = rates.get(k, 0) + n
    if not mcs:
        return max(rates, key=rates.get) if rates else ''
    sent, best = max(1, sum(n[0] for n in mcs.values())), sorted(mcs, key=lambda k: -mcs[k][0])[:4]
    lossy = {k: 100 * sum(mcs[k][3:]) // max(1, sum(mcs[k][1:])) for k in best}
    return ', '.join(f'{k} {100 * mcs[k][0] // sent}%' + (f' (lossy {lossy[k]}%)' if lossy[k] > 1 else '') for k in best)


HEAD = ('run', 'name', 'n', 'cl', 'Mbit/s', 'min-max', 'each', 'dips%', 'ping', 'p90', 'lost', 'rtx', 'rtt', 'cwnd', 'airTX%', 'airRX%', 'busy%', 'sends%', 'retry%', 'failed', 'dBm',
        'idleC%', 'idleR%', 'dropsC', 'dropsQ', 'temp', 'group', 'MCS of the A-MPDUs sent, share, lossy = reports with 12 % lost or more')
PACKETS = ('run', 'name', 'cl', 'sent', 'received', 'per s', 'retries', 'retry%', 'failed', 'rx drop', 'TCP out', 'TCP rtx', 'disorder', 'coalesced', 'timeouts', 'dropR', 'squeezeR', 'squeezeC')


def one(sc, im, c, pairs, n):
    """a row of each table, and what stands out, for one client in one run: pairs of a run and of its part for this client"""
    ok, routers = [m for _, m in pairs], [o['router'] for o, _ in pairs]
    mb, lost = [m['mbps'] for m in ok], ('TcpExt:TCPRcvQDrop', 'TcpExt:TCPBacklogDrop', 'Udp:RcvbufErrors')
    ping = [[float(x) for x in p.groups()] for m in ok if (p := re.search(r'ping ([\d.]+) ms, p90 ([\d.]+), lost (\d+)', m['ping']))]
    ci, ri = med(min(m['machine']['idle'][1:]) for m in ok), med(min(r['idle'][1:]) for r in routers)
    drops = med(m['machine']['softnet_drops'] + sum(m['machine'].get(k, 0) for k in lost) for m in ok)
    signal = med(m['signal'] for m in ok)
    groups = [m['mpdus'] / ampdus for m in ok if (ampdus := sum(x[0] for x in m['mcs'].values()))]
    dips = med(100 * sum(x < 0.7 * S.median(m['curve']) for x in m['curve']) / max(1, len(m['curve'])) for m in ok)
    row = [sc, im, n, c, f'{med(mb):.0f}', f'{min(mb):.0f}-{max(mb):.0f}', f"{med(min(m['each'] or [0]) for m in ok):.0f}-{med(max(m['each'] or [0]) for m in ok):.0f}", f'{dips:.0f}',
           *(f'{med(p[i] for p in ping):.{1 if i < 2 else 0}f}' for i in range(3)), f"{med(m['retrans'] for m in ok):.0f}", f"{med(m['rtt_ms'] for m in ok):.1f}", f"{med(m['cwnd_k'] for m in ok):.0f}",
           *(f"{med(m[k] / 1e4 / o['seconds'] for o, m in pairs):.0f}" for k in ('tx_us', 'rx_us')), *(f"{med(o['air'][k] for o, _ in pairs):.0f}" for k in ('busy', 'transmit')),
           f"{med(100 * m['retries'] / max(1, m['packets']) for m in ok):.0f}", f"{med(m['failed'] for m in ok):.0f}", f'{signal:.0f}', f'{ci:.0f}', f'{ri:.0f}', f'{drops:.0f}',
           f"{med(o['aqm_drops'] for o, _ in pairs):.0f}", f"{med(max(r['temp'] or [0]) for r in routers):.0f}", f"{med(groups):.0f}" if groups else '-', mix(ok)]
    up = sc.split(':')[2] == 'up'
    src, dst = ([m['client_radio'] if client_side else m for m in ok] for client_side in (up, not up))        # who sends the data, who receives it
    sender, receiver = ([m['machine'] for m in ok] if client_side else routers for client_side in (up, not up))

    def tcp(k, who):
        return f"{med(x.get('TcpExt:' + k, 0) or x.get('Tcp:' + k, 0) for x in who):.0f}"

    packets = [sc, im, c, f"{med(x['packets'] for x in src):.0f}", f"{med(x['rx_packets'] for x in dst):.0f}", f"{med(x['packets'] / o['seconds'] for (o, _), x in zip(pairs, src)):.0f}",
               f"{med(x['retries'] for x in src):.0f}", f"{med(100 * x['retries'] / max(1, x['packets']) for x in src):.1f}", f"{med(x['failed'] for x in src):.0f}", f"{med(x['rx_drop'] for x in dst):.0f}",
               tcp('OutSegs', sender), row[11], tcp('TCPOFOQueue', receiver), tcp('TCPRcvCoalesce', receiver), tcp('TCPTimeouts', sender),
               *(f"{med(r[k] for r in routers):.0f}" for k in ('softnet_drops', 'softnet_squeeze')), f"{med(m['machine']['softnet_squeeze'] for m in ok):.0f}"]
    gone, thrown = med(p[2] for p in ping), med(100 * m['client_radio']['rx_drop'] / max(1, m['client_radio']['rx_packets']) for m in ok)
    noise = max((m['noise'] for m in ok if m.get('noise') is not None), default=-127)
    told = [t for t, bad in ((f'{n - len(ok)} of {n} runs failed', len(ok) < n), ('the client has a core at its limit: not a figure of the router', ci < 10),
                             ('the router has a core at its limit', ri < 10), ('the client drops packets it has received', drops > 20),
                             ('lines in the kernel log of the router', med(r['kernel_lines'] for r in routers) > 0), (f'{gone:.0f} pings lost', gone > 2), (f'the client hears {noise} dBm of noise: it may be the one that is deaf', noise > NOISE),
                             (f'the client is too near, {signal:.0f} dBm: move it away', signal > NEAR),
                             (f'the radio of the client throws away {thrown:.0f}% of the frames it receives', thrown > 2)) if bad]
    told += [f"ping {ping[0][0]:.1f} ms, of which {m['air_ms']} ms in the air and in the client; the rest is the router" for m in ok if m.get('air_ms') and ping]
    return row, packets, [f'{sc} {im} {c}: {t}' for t in told]


def load(files):
    return [json.loads(l) for f in files for l in open(f)]


def report(runs):
    groups = {}
    for o in runs:
        groups.setdefault((o['scenario'], o['image'] + ('' if o.get('from', 'router') == 'router' else ' routed')), []).append(o)
    asked, rows, packets, notes = list(dict.fromkeys(o['scenario'] for o in runs)), [], [], []
    for (sc, im), v in sorted(groups.items(), key=lambda x: asked.index(x[0][0])):
        for c in v[0]['clients']:
            pairs = [(o, o['clients'][c]) for o in v if 'error' not in o['clients'][c]]
            if not pairs:
                notes.append(f'{sc} {im} {c}: all {len(v)} runs failed')
                continue
            row, pk, told = one(sc, im, c, pairs, len(v))
            rows.append(row)
            packets.append(pk)
            notes += told
    table(HEAD, rows)
    print('\nPackets, of the one that sends the data (sent, retries, failed) and of the one that receives them (received, dropped, out of order, coalesced):')
    table(PACKETS, packets)
    print('\n'.join(['', 'To look at:'] + (notes or ['nothing stands out'])))


# ---- a trial

def variants(text):
    return [tuple(x.strip() for x in l.split(':', 1)) for l in text.splitlines() if ':' in l] or [('', '')]


def order(rounds, scenarios, todo):
    """the runs: every other round starts with the last setting, so that a slow change of the channel does not favour one"""
    return [(r, sc, v) for r in range(rounds) for sc in scenarios if r == 0 or ':0:' not in sc for v in (todo if r % 2 == 0 else todo[::-1])]


def trial(name, scenarios, out):
    """-> the runs made, each one written to the file out at once"""
    made, todo = [], variants(os.environ.get('VARIANTS', ''))
    for _, sc, (label, command) in order(int(os.environ.get('ROUNDS', 2)), scenarios, todo):
        full = f'{name} {label}'.strip()
        if command:
            ssh(CONF['R'], command)
            time.sleep(1)
        try:
            o = run(full, sc, int(os.environ.get('SECS', 8)))
        except Exception as e:      # one bad run does not end the trial
            print(f'{full} {sc} FAILED {type(e).__name__} {e}', flush=True)
            continue
        print(line(o), flush=True)
        made.append(o)
        if out:
            with open(out, 'a') as f:
                f.write(json.dumps(o) + '\n')
    if todo[0][1]:
        ssh(CONF['R'], todo[0][1])
    return made


RUNS = ['A:0:idle', 'A:1:down', 'A:4:down', 'A:1:up', 'A:4:up']


def main(argv):
    import radiobench as rb
    global SSH
    runs = rb.option('-k').split(';') if rb.option('-k') else RUNS
    if '-l' in argv:
        print('\n'.join(runs))
        return 0
    if bad := [r for r in runs if not re.fullmatch(r'(A|B|A\+B):\d+:(down|up|idle)(:\d+[KMG]?)?', r) or ('B' in r and not rb.THIRD)]:
        sys.exit(f'{" ".join(bad)}: a run is CLIENTS:CONNECTIONS:WAY[:UDP RATE], as A:4:down; B needs third_phy in the settings')
    before = load([rb.option('-B')]) if rb.option('-B') else []
    held = rb.ready(argv)
    name = rb.option('-n', rb.versions())
    if name in {o['image'] for o in before}:
        sys.exit(f'{name} is already in {rb.option("-B")}: give this trial another name with -n')
    SSH = rb.SSH
    CONF.update(R=rb.ROUTER, CL=rb.CLIENT, CLIENT2=rb.ROUTER, AP_IF=rb.AP, AP_PHY=rb.PHY, STA_IF=rb.CIF, B_IF='smallc', STA_PID=rb.SM + '/pid', AP_IP=rb.NET + '.1', A_IP=rb.NET + '.2', B_IP=rb.NET + '.5',
                PING=rb.D + '/ping.py', PORT='5201', FROM='', AIR=':'.join(rb.EAR))
    print(f'firmware/module {rb.versions()}, {len(runs)} runs', flush=True)
    try:
        if rb.TAKES:
            rb.take()
        rb.R(f'cat > {CONF["PING"]}', stdin=open(os.path.join(rb.HERE, 'remote', 'ping.py')).read())
        if e := rb.router_ap(rb.WPA2):
            sys.exit(f'no access point: {e}')
        if not rb.client_joins(rb.JOIN):
            sys.exit(f'the client does not join: {rb.HZ.get("why", "")}')
        if any('B' in r for r in runs) and not rb.small_joins(rb.JOIN):
            sys.exit('the small radio does not join')
        rb.C(f'iperf3 -s -D -B {CONF["A_IP"]} -p {CONF["PORT"]} -I {rb.D}/iperf.pid > /dev/null 2>&1')
        made = trial(name, runs, rb.option('-o'))
    finally:
        rb.leave(rb.TAKES)
        held.close()
    print()
    report(before + made)
    return 0 if made else 1


if __name__ == '__main__':
    if sys.argv[1:2] == ['report']:
        report(load(sys.argv[2:]))
    elif sys.argv[1:2] == ['run']:
        if lack := [k for k in NEEDED + ('R', 'CL') if not CONF[k]]:
            sys.exit(f'not set: {" ".join(lack)}')
        trial(os.environ.get('IMG', '?'), os.environ['SCENARIOS'].split(), os.environ['OUT'])
    elif {'-h', '--help'} & set(sys.argv):
        sys.exit(__doc__)
    else:
        signal.signal(signal.SIGTERM, lambda *x: sys.exit(143))        # stopped: both ends are cleaned all the same
        sys.exit(main(sys.argv[1:]))
