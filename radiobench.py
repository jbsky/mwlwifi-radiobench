#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""radiobench.py - what the mwlwifi driver announces for a radio, tried one row at a time with a Wi-Fi client on the other side.

  radiobench.py [-c FILE] [-b 2|5] [-l] [-k WORDS] [-o FILE.tsv] [-B FILE.tsv] [--force]
     -c the settings: hosts, interfaces, channels (default: bench.conf beside this program; see bench.conf.example)
     -b 2 (default): the radio and the client of the section [band 2]; 5: those of [band 5]
     -l lists the rows; -k runs those whose name matches one of the expressions (separated by ;)
     -o adds one line per row to a file; -B compares with such a file: only a row that was GREEN there and is RED now makes the program fail
     --force runs although clients are connected to the radio: they are cut off
     KEEP=directory: the logs of the two ends of a RED row, without the keys

The rows that start with "radio", and all of them with takes_radio = yes, stop the access points of the radio (wifi down) and start them again at the end.  The others add an interface to the
radio as it is, on its channel.  Everything runs from /tmp with a hostapd and a wpa_supplicant of our own: nothing is written in the configuration of the router.
GREEN: joined with the ciphers asked for; 9 answers out of 10 to the router, which has forgotten its neighbour and hears nothing from it (its first request is a group frame, which must go out
encrypted and be understood), then 9 to the client; iperf3 both ways; and what the row says.  The commands newly refused by the firmware are listed when the driver counts them; a complaint of
the kernel makes the row RED.  A row that fails is run a second time.  SKIP: one end cannot do it.
A RED row says that something does not work between these two ends, not which one is wrong: run the same rows with another driver or firmware and compare (-B)."""
import atexit
import configparser
import fcntl
import gzip
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def option(name, default=''):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv[:-1] else default


BAND = option('-b', '2')
CONF = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=('#',))
if {'-h', '--help'} & set(sys.argv):
    sys.exit(__doc__)
if BAND not in ('2', '5') or not CONF.read(option('-c', os.path.join(HERE, 'bench.conf'))) or not CONF.has_section('band ' + BAND):
    sys.exit(f'no section [band {BAND}] in the settings: copy bench.conf.example to bench.conf and fill it in')
SET = CONF['band ' + BAND]
if gone := [k for k in ('router', 'phy', 'radio', 'chip', 'client', 'client_if') if not SET.get(k)]:
    sys.exit(f'[band {BAND}]: {", ".join(gone)} missing in the settings')
ROUTER, PHY, RADIO, CHIP, CLIENT, CIF = (SET[k] for k in ('router', 'phy', 'radio', 'chip', 'client', 'client_if'))
if CHIP not in ('88W8864', '88W8964'):
    sys.exit(f'chip = {CHIP}: 88W8864 or 88W8964')
CPHY = SET.get('client_phy') or None                    # the radio of the client does something else too: an interface is added to it for the bench, and removed
COUNTRY, INJECT, TAKES = SET.get('country', 'US'), SET.getboolean('client_injects', False), SET.getboolean('takes_radio', False)
RESET, MESH_ON, MESH_OFF = SET.get('client_reset', ''), SET.get('client_mesh_on', ''), SET.get('client_mesh_off', '')
THIRD, EAR = SET.get('third_phy', ''), SET.get('ear', '').split()
ALL = '[LDPC][SHORT-GI-20][SHORT-GI-40][MAX-AMSDU-7935]' if CHIP == '88W8964' else '[SHORT-GI-20][SHORT-GI-40]'    # hostapd refuses what the radio does not have
if BAND == '2':
    FREQ, MODE = 2437, 'g'
    USUAL = f'channel=6\nieee80211n=1\nht_capab=[HT40+]{ALL}[DSSS_CCK-40]\nnoscan=1'
    if not SET.getboolean('ht40', True):                # the interfaces already on this radio hold it at 20 MHz
        USUAL = f'channel=6\nieee80211n=1\nht_capab={ALL}'
else:
    FREQ, MODE = 5180, 'a'
    USUAL = (f'channel=36\nnoscan=1\nieee80211n=1\nieee80211ac=1\nht_capab=[HT40+]{ALL}\nvht_oper_chwidth=1\nvht_oper_centr_freq_seg0_idx=42\n'
             + ('vht_capab=[SHORT-GI-80]' if CHIP == '88W8864' else 'vht_capab=[RXLDPC][SHORT-GI-80][MAX-MPDU-11454][SU-BEAMFORMER][SU-BEAMFORMEE][RX-STBC-1]'))
AP, STA, MP, NET, D, PORT = f'bench{BAND}', f'benchr{BAND}', f'benchp{BAND}', '10.9.1' + BAND, '/tmp/radiobench' + BAND, 5300 + int(BAND)      # the two bands can run at the same time
BSSID, OWN = f'02:fe:a7:00:0{BAND}:10', f'02:fe:a7:00:0{BAND}:0c'
PSK = secrets.token_hex(12)                             # a new key at each run, never written on this machine
MON = 'benchm' + BAND
CTL = tempfile.mkdtemp(prefix='radiobench-')
SSH = ['ssh', '-o', 'ControlMaster=auto', '-o', f'ControlPath={CTL}/%C', '-o', 'ControlPersist=60', '-o', 'ConnectTimeout=5', '-o', 'ServerAliveInterval=10', '-o', 'ServerAliveCountMax=3']


@atexit.register
def close():
    """the connections kept open for the run"""
    for h in {ROUTER, CLIENT}:
        subprocess.run(SSH + ['-O', 'exit', h], capture_output=True)
    shutil.rmtree(CTL, ignore_errors=True)


HZ = {}                                                 # the client: None, or its power save while a row runs


def spawn(host, cmd, text=True):
    return subprocess.Popen(SSH + [host, cmd], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=text)


def sh(host, cmd, timeout=60, stdin=None):
    try:
        r = subprocess.run(SSH + [host, cmd], input=stdin, stdin=None if stdin else subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return ''
    return r.stdout


def R(cmd, timeout=60, stdin=None):
    return sh(ROUTER, cmd, timeout, stdin)


def C(cmd, timeout=60, stdin=None):
    return sh(CLIENT, cmd, timeout, stdin)


def lim(secs, cmd):
    """cmd in the shell of any of the machines, killed after secs"""
    return f'{cmd} & p=$!; (sleep {secs}; kill $p) > /dev/null 2>&1 & k=$!; wait $p; kill $k 2> /dev/null; true'


def refused():
    return dict(re.findall(r'^(\S+) \S+ sent \d+ ok \d+ err (\d+)', R(f'cat /sys/kernel/debug/ieee80211/{PHY}/mwlwifi/hostcmd_stats'), re.M))


def complaints():
    """what the kernel of the router complains about"""
    return R(f"dmesg | grep -E 'WARNING:|BUG:|Oops|timed out|field-spanning|{PHY}: .*(fail|error|exceed)' | grep -vE '(authentication|association) with' | sed 's/^\\[[^]]*\\] *//'").splitlines()


# ---- the two ends: hostapd on one, wpa_supplicant on the other, whichever is the router

def start(host, name, prog, conf):
    sh(host, f'umask 077; mkdir -p {D}; cat > {D}/{name}.conf', stdin=conf)
    sh(host, f'{prog} {D}/{name}.conf > {D}/{name}.log 2>&1 &')


def stop(host, name):
    """by the command line and not by a pid file: the one of an interrupted run goes too"""
    here = f'pgrep -f "{D}/{name}[.]conf"'
    sh(host, f'p=$({here}) && kill $p 2>/dev/null; i=0; while [ $i -lt 6 ] && {here} > /dev/null; do sleep 1; i=$((i+1)); done; rm -f {D}/{name}.*')


def until(host, name, words, secs):
    """the log of hostapd or wpa_supplicant once it has one of the words, or after secs"""
    return sh(host, f'i=0; while [ $i -lt {secs} ] && ! grep -qE "{words}" {D}/{name}.log; do sleep 1; i=$((i+1)); done; cat {D}/{name}.log', timeout=secs + 15)


def hostapd(host, dev, bss, radio, ssid='radiobench', mode=MODE, wait=12):
    """-> '' or what hostapd complains about"""
    start(host, 'ap', 'hostapd -t', f'interface={dev}\ndriver=nl80211\nlogger_stdout=-1\nlogger_stdout_level=2\nctrl_interface={D}/ctl\ncountry_code={COUNTRY}\nieee80211d=1\n'
          f'hw_mode={mode}\n{radio}\nssid={ssid}\nwmm_enabled=1\ntx_queue_data2_burst=2.0\n{bss}\n')
    o = until(host, 'ap', 'AP-ENABLED|AP-DISABLED|rror|nvalid|unknown', wait)
    return '' if 'AP-ENABLED' in o else ' | '.join(o.strip().splitlines()[-2:])[:170] or 'hostapd says nothing'


def supplicant(host, dev, net, ssid='radiobench', freq=FREQ, wait=14):
    """-> what was agreed on, {} when nothing was"""
    # freq_list: not the BSS of the row before, on another channel
    start(host, 'sta', f'wpa_supplicant -t -D nl80211 -i {dev} -c', f'network={{\n ssid="{ssid}"\n scan_freq={freq}\n freq_list={freq}\n {net}\n}}\n')
    o = until(host, 'sta', 'CTRL-EVENT-CONNECTED|Failed to|nvalid', wait)
    if 'CTRL-EVENT-CONNECTED' not in o:
        HZ['why'] = ' | '.join(l.split(': ', 1)[-1] for l in o.strip().splitlines() if not re.search('Trying|Associated with|SCAN|REGDOM', l))[-170:]
        return {}
    m = re.findall(r'PTK=(\S+) GTK=(\S+)\]', o)
    return dict(zip(('ptk', 'gtk'), m[-1])) if m else {'ptk': 'none', 'gtk': 'none'}


def router_dev(dev, kind, addr):
    R(f'[ -e /sys/class/net/{dev} ] || iw phy {PHY} interface add {dev} type {kind}; ip link set {dev} down; ip link set {dev} address {addr}')


def client_dev(kind):
    C((f'[ -e /sys/class/net/{CIF} ] || {{ iw phy {CPHY} interface add {CIF} type managed; ip link set {CIF} address 02:fe:a8:50:05:0d; }}; ' if CPHY else '') +
      f'ip link set {CIF} down; ip addr flush dev {CIF}; iw dev {CIF} set type {kind}')


def router_ap(bss, radio=USUAL, wait=12):
    stop(ROUTER, 'ap')
    router_dev(AP, '__ap', BSSID)
    e = hostapd(ROUTER, AP, bss, radio, wait=wait)
    R(f'ip addr flush dev {AP}; ip addr add {NET}.1/24 dev {AP}')
    return e


def reset():
    """a USB stick may go deaf after some hours: the command of the settings that brings it back"""
    if not RESET:
        return
    C(f'ip link set {CIF} down; sleep 2; {RESET}; for i in 1 2 3 4 5 6 7 8 9 10; do [ -e /sys/class/net/{CIF} ] && break; sleep 1; done; sleep 1')


def client_joins(net, **kw):
    stop(CLIENT, 'sta')     # when it joins again: two wpa_supplicant on one interface fight, the first one does the handshake and the second one never sees it
    client_dev('managed')
    C(f'ip link set {CIF} up')
    s = supplicant(CLIENT, CIF, net, **kw)
    C(f'ip addr add {NET}.2/24 dev {CIF}')
    return s


def clean():
    stop(CLIENT, 'sta')
    stop(CLIENT, 'ap')
    C(f'ip addr flush dev {CIF}; ip link set {CIF} down')
    stop(ROUTER, 'sta')
    stop(ROUTER, 'ap')
    R(f'for i in {AP} {STA} {MP}; do iw dev $i del 2>/dev/null; done')


# ---- the third radio of the router (the 88W8887 of a WRT3200ACM, one stream) as a client, in a network namespace of its own: its traffic to the router goes over the air

SM = '/tmp/radiobench3'
SMALL = f'''echo $$ > {SM}/pid; trap 'kill $W $I 2>/dev/null; sleep 1; iw dev smallc del; rm -rf {SM}' EXIT; trap 'exit' TERM INT
ip link set lo up; iw phy#$PHY_INDEX interface add smallc type managed; ip link set smallc address 02:fe:b3:77:21:5a; ip link set smallc up
wpa_supplicant -t -i smallc -c {SM}/conf > {SM}/log 2>&1 & W=$!; ip addr add {NET}.5/24 dev smallc; iperf3 -s > /dev/null 2>&1 & I=$!
for i in $(seq 300); do sleep 1; done'''


def small(cmd, timeout=40):
    """cmd on the side of the small radio"""
    return R(f"""python3 -c "import os, sys; os.setns(os.open('/proc/$(cat {SM}/pid)/ns/net', 0)); os.execvp('sh', ['sh', '-c', sys.argv[1]])" '{cmd}'""", timeout=timeout)


def small_joins(net, freq=FREQ, ssid='radiobench'):
    """the two bands share it: whoever comes second waits -> it answers"""
    if not THIRD:
        return False
    if 'mine' not in R(f'for i in $(seq 150); do mkdir {SM} 2>/dev/null && {{ echo {BAND} > {SM}/owner; echo mine; break; }}; sleep 1; done', timeout=170):
        return False
    R(f'cat > {SM}/ns.py', stdin=open(os.path.join(HERE, 'remote', 'own_ns.py')).read())
    R(f'umask 077; cat > {SM}/conf', stdin=f'country={COUNTRY}\nnetwork={{\n ssid="{ssid}"\n scan_freq={freq}\n {net}\n}}\n')
    R(f'cat > {SM}/in.sh', stdin=SMALL)
    R(f"(trap '' HUP; exec python3 {SM}/ns.py {THIRD} sh {SM}/in.sh) > /dev/null 2>&1 < /dev/null &")
    return 'yes' in R(f'for i in $(seq 25); do ping -c 1 -W 1 {NET}.5 > /dev/null 2>&1 && {{ echo yes; break; }}; sleep 1; done', timeout=60)


def small_off():
    if not THIRD:
        return
    R(f'[ "$(cat {SM}/owner 2>/dev/null)" = {BAND} ] || exit; kill $(cat {SM}/pid); i=0; while [ $i -lt 10 ] && ! [ -d /sys/class/ieee80211/{THIRD} ]; do sleep 1; i=$((i+1)); done; rm -rf {SM}')


# ---- the measurements

def answers(o):
    m = re.search(r'(\d+) (?:packets )?received', o)
    return int(m[1]) if m else 0


def pings(dev=AP):
    """10 echo requests from the router, whose first one is a group frame, then 10 from the client"""
    C(f'ip neigh flush dev {CIF}')
    down = answers(R(f'ip neigh flush dev {dev}; ping -c 10 -A -W 1 {NET}.2'))
    return down, answers(C(f'ping -c 10 -A -W 1 {NET}.1'))


def heard():
    """the client of the bench is the access point and asks everybody 10 times for the address of the router: how many times the router answers, each question being a group frame"""
    C(f'cat > {D}/foreign.py', stdin=open(os.path.join(HERE, 'remote', 'foreign.py')).read())
    m = re.match(r'(\d+)/10', C(f'python3 {D}/foreign.py {CIF} {NET}.1'))
    return int(m[1]) if m else 0


notes = []      # what the last measure of traffic() found odd


def mbps(o):
    try:
        return json.loads(o)['end']['sum_received']['bits_per_second'] / 1e6
    except (ValueError, KeyError):
        return 0.0


def server():
    """the iperf3 of the router, started again: one whose client vanished in the middle of a measure answers nobody for minutes, and does not always end when it is told to: found by its port,
    as the file with its number is lost when a second one starts beside it, then killed for good"""
    ours = f"for p in $(pidof iperf3); do tr '\\0' ' ' < /proc/$p/cmdline | grep -q -- '-p {PORT} ' && kill"
    R(f'mkdir -p {D}; {ours} $p; done; sleep 1; {ours} -9 $p; done; iperf3 -s -D -p {PORT} -I {D}/iperf.pid > /dev/null 2>&1')


def iperf(args, secs=3):
    return lim(secs + 8, f'iperf3 -c {NET}.1 -p {PORT} -t {secs} --connect-timeout 3000 {args}')


def why(o):
    """what iperf3 says of a measure that gave nothing: its error, or what it did for each second"""
    try:
        o = json.loads(o)
    except ValueError:
        return 'no answer from iperf3: ' + (' '.join(o.split())[:120] or 'nothing')
    if o.get('error'):
        return o['error']
    return 'nothing came, KB for each second: ' + ' '.join(f"{i['sum']['bytes'] / 1e3:.0f}" for i in o.get('intervals', []))


def rates(secs=3):
    """Mbit/s to the router and from it.  iperf3 refuses now and then a second measure right after the first ("unable to receive control message"), with any firmware: that one is made again on
    the same link and counts.  When nothing came without an error, it stays a zero.  Both are told in notes"""
    got = []
    for d in ('', '-R'):
        o = C(iperf(d + ' -J', secs), timeout=secs + 15)
        rate = mbps(o)
        if not rate:
            link = ' '.join(re.findall(r'(?:tx retries|tx failed|signal|tx bitrate|inactive time):\s*([^\n]+)', R(f'for i in {AP} {STA} {MP}; do iw dev $i station dump 2>/dev/null; done')))
            cause = why(o)
            time.sleep(1)
            again = mbps(C(iperf(d + ' -J', secs), timeout=secs + 15))
            if not cause.startswith('nothing came'):
                rate = again
            notes.append(f"{'from' if d else 'to'} the router, again on the same link {again:.1f}, first 0: {cause}; link {link}")
        got.append(rate)
    return got


def traffic(floor=1.0, dev=AP):
    down, up = pings(dev)
    notes.clear()
    u, d = rates()
    return down >= 9 and up >= 9 and u >= floor and d >= floor, f'ping {down}/10 {up}/10, {u:.1f} to the router {d:.1f} from it, Mbit/s' + ''.join(f' [{n}]' for n in notes)


def air(flt, secs, during=None, show=False, alone=False, raw=False):
    """how many frames that match flt the radio of the client hears in secs, while during() runs (show: what tcpdump says of them, addresses included; alone: this radio is no client;
    raw: the start of each, in bytes: that many, 120 for True)"""
    tune = f'; iw dev {MON} set freq {FREQ} HT40+' if alone and not CPHY else ''              # a radio that does something else stays on its channel, which is the right one
    C(f'phy=$(cat /sys/class/net/{CIF}/phy80211/name); iw phy $phy interface add {MON} type monitor flags control otherbss; ip link set {MON} up{tune}')
    out = 'gzip -1 -c' if raw or show else 'wc -l <'          # tens of MB otherwise
    p = spawn(CLIENT, f"tcpdump -i {MON} -s {f'{max(raw, 120)} -w -' if raw else '200 -n -e -l'} '{flt}' > {D}/air 2>/dev/null & p=$!; sleep {secs}; kill $p; wait $p; {out} {D}/air", text=not (raw or show))
    if during:
        time.sleep(0.7)
        during()
    o = p.communicate()[0]
    C(f'iw dev {MON} del; rm -f {D}/air')
    if raw or show:
        o = gzip.decompress(o)
    if show:
        o = o.decode(errors='replace')
    if raw:
        d, i, o = o, 24, []
        while i + 16 <= len(d):
            n = int.from_bytes(d[i + 8:i + 12], 'little')
            f = d[i + 16:i + 16 + n]
            o.append(f[int.from_bytes(f[2:4], 'little'):])          # without its radiotap header
            i += 16 + n
        return o
    return o if show else int(o or 0)


def level():
    """what the client receives from the router, dBm: its average over 40 answers"""
    C(f'ping -c 40 -A -W 1 {NET}.1')
    m = re.search(r'signal avg:\s*(-\d+)', C(f'iw dev {CIF} station dump'))
    return int(m[1]) if m else 0


# ---- the rows

WPA2 = 'wpa=2\nwpa_key_mgmt=WPA-PSK\nrsn_pairwise=CCMP\nwpa_passphrase=' + PSK


NOISE = -90     # dBm: above it, a radio hears badly.  One with a weak power supply went from -108 to -80 after an hour of work, and back once restarted


def deaf():
    """what to add to a RED row when the client hears too much noise: its radio, and not the router, may be the one that fails"""
    m = re.search(r'noise:\s*(-\d+)', C(f"iw dev {CIF} survey dump | grep -A3 'in use'"))
    return f'; THE CLIENT hears {m[1]} dBm of noise' if m and int(m[1]) > NOISE else ''


def psk(proto, pairwise, group='', mgmt='WPA-PSK', more=''):
    return f'key_mgmt={mgmt}\n proto={proto}\n pairwise={pairwise}\n ' + (f'group={group}\n ' if group else '') + f'psk="{PSK}"\n {more}'


def wpa(n, pairwise, mgmt='WPA-PSK', more=''):
    return f'wpa={n}\nwpa_key_mgmt={mgmt}\n{"wpa" if n == 1 else "rsn"}_pairwise={pairwise}\nwpa_passphrase={PSK}\n{more}'


JOIN = psk('RSN', 'CCMP', 'CCMP')


def cipher(bss, net, want, group_mgmt=False):
    """the router is the access point"""
    def run():
        e = router_ap(bss)
        if e:
            return None, 'hostapd: ' + e
        s = client_joins(net)
        if not s:
            return False, 'no association: ' + HZ['why']
        ok, t = traffic()
        if group_mgmt and ok:           # a protected broadcast deauthentication: the client believes it only if its integrity code is right
            for n in range(1, 4):       # it goes out once, without an acknowledgement: a client may miss one, above all right after a transfer
                time.sleep(1)
                R(f'hostapd_cli -p {D}/ctl -i {AP} deauthenticate ff:ff:ff:ff:ff:ff')
                time.sleep(1.5)
                ok = C(f'grep -c CTRL-EVENT-DISCONNECTED {D}/sta.log').strip() != '0'
                if ok:
                    break
            t += ', group deauthentication ' + (f'believed (sent {n} times)' if ok else 'IGNORED three times')
        got = (s['ptk'], s['gtk'])
        return ok and got == want, f'{got[0]}/{got[1]}, {t}' + ('' if got == want else f', NOT AS ASKED {want}')
    return run


SUITES = {'GCMP': '000fac08', 'GCMP-256': '000fac09', 'CCMP-256': '000fac0a', 'BIP-GMAC-128': '000fac0b', 'BIP-GMAC-256': '000fac0c', 'BIP-CMAC-256': '000fac0d'}
ANNOUNCED = r'''import * as nl from "nl80211";
let n = +ARGV[0], r = nl.request(nl.const.NL80211_CMD_GET_WIPHY, nl.const.NLM_F_DUMP, { wiphy: n, split_wiphy_dump: true });
for (let p in (type(r) == "array" ? r : [r])) if (p?.wiphy == n) for (let c in p.cipher_suites) printf("%08x\n", c);
'''


def missing(net):
    """the first cipher of a network block that the radio of the router does not announce; hostapd looks by itself and refuses to start, wpa_supplicant tries and fails"""
    if 'suites' not in HZ:
        HZ['suites'] = R(f'umask 077; mkdir -p {D}; cat > {D}/suites.uc; ucode {D}/suites.uc {PHY[3:]}; rm -f {D}/suites.uc', stdin=ANNOUNCED).split()
        if '000fac04' not in HZ['suites']:  # every radio announces CCMP: without it the list was misread, and rows would be skipped for nothing
            sys.exit(f'ciphers of {PHY} not readable: {HZ["suites"][:3]}')
    return next((c for c, n in SUITES.items() if HZ['suites'] and n not in HZ['suites'] and re.search(rf'=(.* )?{c}( |$)', net, re.M)), '')


def as_client(bss, net, want, wait=0):
    """the router is the client: the same tests, with the client of the bench as an access point; wait: seconds between the association and the traffic"""
    def run():
        if c := missing(net):
            return None, f'the radio does not announce {c}'
        client_dev('__ap')
        e = hostapd(CLIENT, CIF, bss, 'channel=6\nieee80211n=1\nht_capab=[HT40+][SHORT-GI-20][SHORT-GI-40]' if BAND == '2' else
                    'channel=36\nieee80211n=1\nieee80211ac=1\nht_capab=[HT40+]\nvht_oper_chwidth=1\nvht_oper_centr_freq_seg0_idx=42')
        if e:
            return None, 'hostapd of the client: ' + e
        C(f'ip addr add {NET}.2/24 dev {CIF}')
        router_dev(STA, 'managed', OWN)
        R(f'ip link set {STA} up')
        s = supplicant(ROUTER, STA, net)
        if not s:
            built = not re.search('failed to parse|unsupported WEP', HZ['why'])
            return (False, 'no association: ' + HZ['why']) if built else (None, 'the wpa_supplicant of the router is built without it')
        R(f'ip addr add {NET}.1/24 dev {STA}')
        time.sleep(wait)
        ok, t = traffic(dev=STA)
        got, n = (s['ptk'], s['gtk']), heard()
        return ok and got == want and n >= 7, f'{got[0]}/{got[1]}, {t}, group frames {n}/10' + ('' if got == want else f', NOT AS ASKED {want}')
    return run


def family(kind):
    rows = [('none', kind('', 'key_mgmt=NONE', ('none', 'none'))),
            ('TKIP, WPA', kind(wpa(1, 'TKIP'), psk('WPA', 'TKIP', 'TKIP'), ('TKIP', 'TKIP'))),
            ('TKIP, WPA2', kind(wpa(2, 'TKIP'), psk('RSN', 'TKIP', 'TKIP'), ('TKIP', 'TKIP'))),
            ('WPA and WPA2 mixed', kind(wpa(3, 'TKIP CCMP', more='wpa_pairwise=TKIP CCMP'), psk('RSN', 'CCMP', 'TKIP'), ('CCMP', 'TKIP'))),
            ('WPA and WPA2 mixed, joined with WPA', kind(wpa(3, 'TKIP CCMP', more='wpa_pairwise=TKIP CCMP'), psk('WPA', 'TKIP', 'TKIP'), ('TKIP', 'TKIP'))),
            ('CCMP with a TKIP group key', kind(wpa(2, 'TKIP CCMP'), psk('RSN', 'CCMP', 'TKIP'), ('CCMP', 'TKIP')))]
    rows += [(c, kind(wpa(2, c), psk('RSN', c, c), (c, c))) for c in ('CCMP', 'CCMP-256', 'GCMP', 'GCMP-256')]
    more = {'group_mgmt': True} if kind is cipher else {}
    for c in ('AES-128-CMAC', 'BIP-GMAC-128', 'BIP-GMAC-256', 'BIP-CMAC-256'):
        rows.append((f'802.11w {c}', kind(wpa(2, 'CCMP', 'WPA-PSK-SHA256', f'ieee80211w=2\ngroup_mgmt_cipher={c}'),
                                          psk('RSN', 'CCMP', 'CCMP', 'WPA-PSK-SHA256', f'ieee80211w=2\n group_mgmt={c}'), ('CCMP', 'CCMP'), **more)))
    for c in ('CCMP', 'GCMP-256'):
        rows.append((f'WPA3 SAE, {c}', kind(f'wpa=2\nwpa_key_mgmt=SAE\nieee80211w=2\nsae_password={PSK}\nsae_pwe=2\nrsn_pairwise={c}',
                                            f'key_mgmt=SAE\n sae_password="{PSK}"\n ieee80211w=2\n pairwise={c}\n group={c}', (c, c))))
    rows += [('OWE', kind('wpa=2\nwpa_key_mgmt=OWE\nieee80211w=2\nrsn_pairwise=CCMP', 'key_mgmt=OWE\n ieee80211w=2\n pairwise=CCMP', ('CCMP', 'CCMP'))),
             ('WEP104', kind('wep_default_key=0\nwep_key0="radiobench123"', 'key_mgmt=NONE\n wep_key0="radiobench123"\n wep_tx_keyidx=0', ('none', 'none')))]
    return rows


def linked(check, bss=WPA2, radio=USUAL, net=JOIN):
    """the router is the access point, the client has joined: check() -> (green, what it saw), then the traffic must still pass"""
    def run():
        e = router_ap(bss, radio)
        if e:
            return None, 'hostapd: ' + e
        if not client_joins(net):
            return False, 'no association: ' + HZ['why']
        ok, t = check()
        ok2, t2 = traffic()
        return ok and ok2, f'{t}; {t2}'
    return run


def rts():
    n = {}
    for v in ('500', 'off'):
        R(f'iw phy {PHY} set rts {v}')
        if v != 'off' and 'RTS threshold: ' + v not in R(f'iw phy {PHY} info'):
            return None, 'cfg80211 of Linux 6.18 before 6.18.67 forgets the setting, for every card with one radio'
        n[v] = air(f'type ctl subtype rts and wlan addr2 {BSSID}', 4, lambda: C(iperf('-u -b 2M -l 1300 -R', 3), timeout=15))
    return n['500'] > 100 and n['off'] * 5 < n['500'], f"RTS heard in 3 s: {n['500']} with a threshold of 500 bytes, {n['off']} without"


def power():
    seen = {}
    for p in ('2000', '500'):
        R(f'iw phy {PHY} set txpower fixed {p}')
        seen[p] = level()
    R(f'iw phy {PHY} set txpower auto')
    return seen['2000'] - seen['500'] >= 5, f"at 20 dBm the client receives {seen['2000']} dBm, at 5 dBm {seen['500']}"


def survey():
    def one():
        b = [x for x in re.split(r'^Survey data', R(f'iw dev {AP} survey dump'), flags=re.M) if '[in use]' in x]
        return {k: int(m[1]) for k in ('noise', 'channel active time', 'channel busy time') for m in [re.search(k + r':\s*(-?\d+)', b[0] if b else '')] if m}
    a = one()
    time.sleep(2)
    b = one()
    if len(b) < 3:
        return False, f'survey: {b}'
    t, busy = (b[k] - a.get(k, 0) for k in ('channel active time', 'channel busy time'))
    return 1500 < t < 4000 and 0 < busy <= t and -110 < b['noise'] < -60, f'survey: noise {b["noise"]} dBm, {busy} ms busy out of {t}'


def scan():
    n = R(f'iw dev {AP} scan ap-force | grep -c "^BSS "', timeout=40).strip()
    lost = C(f'grep -c CTRL-EVENT-DISCONNECTED {D}/sta.log').strip()
    time.sleep(6)                                       # the router is away for all the channels in a row: a client may leave, and must come back by itself
    return int(n or 0) > 0, f'scan with the BSS up: {n} networks, the client left {lost} times'


def monitor():
    R(f'iw phy {PHY} interface add {MON} type monitor; ip link set {MON} up; tcpdump -i {MON} -s 300 -w {D}/mon.pcap 2>/dev/null & p=$!; sleep 4; kill $p')
    o = R(f'tcpdump -r {D}/mon.pcap -e -n 2>/dev/null; iw dev {MON} del; rm -f {D}/mon.pcap')
    net = set(re.findall(r'(?:BSSID|TA):(\S+)', o)) - {BSSID}
    return len(o.splitlines()) > 20 and len(net) > 1, f'monitor: {len(o.splitlines())} frames in 4 s, from {len(net)} other transmitters'


def asleep():
    C(f'iw dev {CIF} set power_save on')
    n = answers(R(f'ip neigh flush dev {AP}; ping -c 15 -W 2 {NET}.2'))
    b = air(f'type data subtype null and wlan addr1 {BSSID} or (type ctl subtype ps-poll and wlan addr1 {BSSID})', 4, lambda: C(f'ping -c 2 -i 1 {NET}.1'))
    C(f'iw dev {CIF} set power_save off')
    return n >= 14 and b > 0, f'client in power save: {n}/15 requests answered, one a second, {b} frames that say it sleeps or wakes'


def uapsd():
    """a client that asks for U-APSD, with 2 frames at most in a service period, made of injected frames (uapsd_sta.py): 4 frames of the router wait while it sleeps, 2 come at each of its
    triggers, the last one of each period says that it ends, and the very last one that nothing is left"""
    if not INJECT:
        return None, 'the client of this band does not inject frames (client_injects)'
    e = router_ap('uapsd_advertisement_enabled=1')
    if e:
        return None, 'hostapd: ' + e
    client_dev('managed')
    C(f'phy=$(cat /sys/class/net/{CIF}/phy80211/name); iw phy $phy interface add {MON} type monitor flags control otherbss; ip link set {MON} up; iw dev {MON} set freq {FREQ}; ip link set {CIF} up')
    me = C(f'cat /sys/class/net/{CIF}/address').strip()
    C(f'cat > {D}/uapsd.py', stdin=open(os.path.join(HERE, 'remote', 'uapsd_sta.py')).read())
    p = spawn(CLIENT, f'python3 {D}/uapsd.py {MON} {BSSID} {me} radiobench 2 2>&1')
    first = p.stdout.readline().strip()
    if first == 'asleep':
        time.sleep(0.3)
        R(f'cat > {D}/held.py', stdin=open(os.path.join(HERE, 'remote', 'held.py')).read())
        R(f'python3 {D}/held.py {AP} {NET}.9 {me} 4')
    o = p.communicate()[0]
    C(f'iw dev {MON} del; rm -f {D}/uapsd.py')
    if first != 'asleep':
        return False, f'no association: {first} {o.strip()[-100:]}'
    got = {k: [] for k in ('held', 'sp1', 'sp2', 'awake')}
    for l in o.splitlines():
        w = l.split()
        if len(w) == 5:
            got[w[1]].append((int(w[3]), int(w[4])))
    show = ', '.join(f'{k}: {" ".join(("more" if m else "last") + ("+end" if e else "") for m, e in v) or "nothing"}' for k, v in got.items())
    return got == {'held': [], 'sp1': [(1, 0), (1, 1)], 'sp2': [(1, 0), (0, 1)], 'awake': []}, f'4 frames for a sleeping client; {show}'


def polled():
    """a client made of injected frames (uapsd_sta.py) falls asleep while the router floods it, so that frames wait in the queues of mac80211, and asks for them one by one: one frame for
    each PS-Poll, which says that more wait, and the others when it wakes"""
    if not INJECT:
        return None, 'the client of this band does not inject frames (client_injects)'
    e = router_ap('')
    if e:
        return None, 'hostapd: ' + e
    client_dev('managed')
    C(f'phy=$(cat /sys/class/net/{CIF}/phy80211/name); iw phy $phy interface add {MON} type monitor flags control otherbss; ip link set {MON} up; iw dev {MON} set freq {FREQ}; ip link set {CIF} up')
    me = C(f'cat /sys/class/net/{CIF}/address').strip()
    C(f'cat > {D}/uapsd.py', stdin=open(os.path.join(HERE, 'remote', 'uapsd_sta.py')).read())
    R(f'cat > {D}/held.py', stdin=open(os.path.join(HERE, 'remote', 'held.py')).read())
    p = spawn(CLIENT, f'python3 {D}/uapsd.py {MON} {BSSID} {me} radiobench 0 2>&1')
    first = p.stdout.readline().strip()
    if first == 'joined':
        R(f'python3 {D}/held.py {AP} {NET}.9 {me} 1; ' + """python3 -c 'import socket, time
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.setsockopt(1, 32, 4 << 20); end = time.time() + 2
while time.time() < end:
    s.sendto(bytes(1400), ("%s.9", 9))'""" % NET)
    o = p.communicate()[0]
    C(f'iw dev {MON} del; rm -f {D}/uapsd.py')
    if first != 'joined':
        return False, f'no association: {first} {o.strip()[-100:]}'
    got = {k: [] for k in ('held', 'poll1', 'poll2', 'poll3', 'awake')}
    for l in o.splitlines():
        w = l.split()
        if len(w) == 5:
            got[w[1]].append(int(w[3]))
    show = ', '.join(f'{k}: {len(v)}' + (' that say more wait' if v and all(v) else '') for k, v in got.items())
    return all(got[f'poll{k}'] == [1] for k in (1, 2, 3)) and len(got['awake']) > 3, show


def renewed():
    """the group key changes every second under a flood of group frames (remote/flood.py): none may leave in the clear"""
    R(f'cat > {D}/flood.py', stdin=open(os.path.join(HERE, 'remote', 'flood.py')).read())
    log = lambda: int(C(f"grep -c 'Group rekeying completed' {D}/sta.log").strip() or 0)
    before = log()
    o = [l for l in air(f'type data and wlan addr2 {BSSID} and wlan addr1 ff:ff:ff:ff:ff:ff', 26, lambda: R(f'python3 {D}/flood.py {NET}.255 25', timeout=40), show=True).splitlines() if l.strip()]
    clear = [l for l in o if 'Data IV' not in l]
    ids = re.findall(r'KeyID (\d)', '\n'.join(o))         # a client that decrypts in its hardware shows 0 for all: its log says then how many times the key changed
    n = max(log() - before, sum(a != b for a, b in zip(ids, ids[1:])))
    return len(o) > 1000 and n > 10 and not clear, f'group key renewed {n} times, {len(o)} group frames heard, {len(clear)} in the clear' + (': ' + clear[0][-90:] if clear else '')


def reused(lines):
    """the frames to a group: how many times the key changes, and the packet numbers that come again while it stays"""
    key, last, changes, out = None, 0, 0, []
    for l in lines:
        m = re.search(r'IV:\s*([0-9a-f]+) Pad \w+ KeyID (\d)', l)
        if m:
            n = int(m[1], 16) & 0xFFFF
            if m[2] != key:
                changes += key is not None
            elif n <= last < n + 0xF000:                # tcpdump shows the 16 low bits
                out.append(f'{last} then {n} with the key {key}')
            key, last = m[2], n
    return changes, out


def outside(more, secs, during):
    """the client is the small radio of the router; the usual one has no key, so it hears the frames as they are on the air.  While during() runs under traffic to a group and to the
    client, none may leave in the clear, and no packet number may come twice under one key"""
    def run():
        R(f'cat > {D}/flood.py', stdin=open(os.path.join(HERE, 'remote', 'flood.py')).read())
        e = router_ap(WPA2 + more, USUAL if BAND == '5' else GONLY)       # 802.11g: the usual client may not decode all that the third radio is sent
        if e:
            return None, 'hostapd: ' + e
        client_dev('managed')
        try:
            if not small_joins(JOIN):
                return None, 'the third radio did not join' if THIRD else 'no third radio (third_phy)'
            load = f'python3 {D}/flood.py {NET}.255 {secs} & python3 {D}/flood.py {NET}.5 {secs} & {during}; wait'
            o = air(f'wlan addr2 {BSSID} and (type data subtype data or type data subtype qos-data)', secs + 2, lambda: R(load, timeout=secs + 25), show=True, alone=True).splitlines()
            log = R(f'cat {D}/ap.log')
        finally:
            small_off()
        group, one = ([l for l in o if ('ff:ff:ff:ff:ff:ff' in l) is k and l.strip()] for k in (True, False))
        clear = [[l for l in x if 'Data IV' not in l and 'EAPOL' not in l] for x in (group, one)]
        changes, twice = reused(group)
        t = (f'{log.count("pairwise key handshake completed") - 1} pairwise keys more, {changes} changes of the group key heard; to a group {len(group)} frames, {len(clear[0])} in the clear, '
             f'{len(twice)} with a number used before; to the client {len(one)}, {len(clear[1])} in the clear')
        return len(group) > 1000 and len(one) > 1000 and not (twice or clear[0] or clear[1]), t + ''.join(': ' + x[0][-130:] for x in (twice, *clear) if x)
    return run


def number(m):
    """the protected frame m -> is it a management frame, to a group, its key index, its packet number"""
    data = m[0] >> 2 & 3 == 2
    h = m[24 + (6 if data and m[1] & 3 == 3 else 0) + (2 if data and m[0] & 0x80 else 0):][:8]
    return not data, bool(m[4] & 1), h[3] >> 6, int.from_bytes(h[:2] + h[4:], 'little')


def light():
    """a little traffic both ways: thousands of numbers to compare, and a small capture"""
    pings(AP)
    for way in ('', ' -R'):
        C(iperf('-b 20M' + way), timeout=18)


def nonces(c):
    """the packet number of a data frame comes from the firmware, the one of a management frame from mac80211.  GCMP makes its nonce of the sender and of this number alone: the same one
    for two frames under one key gives the key away"""
    def run():
        e = router_ap(wpa(2, c, 'WPA-PSK-SHA256', 'ieee80211w=2'))
        if e:
            return None, 'hostapd: ' + e
        client_dev('managed')
        seen = {}
        for m in air(f'wlan addr2 {BSSID} and (type data or type mgt)', 24, lambda: client_joins(psk('RSN', c, c, 'WPA-PSK-SHA256', 'ieee80211w=2')) and light(), raw=True):
            if len(m) > 40 and m[1] & 0x40:
                mgmt, group, key, n = number(m)
                seen.setdefault((group, key, n), set()).add((mgmt, m[22:24]))
        data, mgmt = (sum(any(k is x for k, _ in v) for v in seen.values()) for x in (False, True))
        twice = [n for (_, _, n), v in seen.items() if len(v) > 1]
        return data > 100 and mgmt > 1 and not twice, f'{data} numbers in data frames, {mgmt} in management frames, {len(twice)} for two frames' + (f', the first ones {sorted(twice)[:4]}' if twice else '')
    return run


def rekeyed():
    """the pairwise key changed several times since the association"""
    time.sleep(14)
    n = int(C(f"grep -c 'Key negotiation completed' {D}/sta.log").strip() or 0) - 1
    return n >= 2, f'pairwise key renewed {n} times'


def hidden():
    o = air(f'type mgt subtype beacon and wlan addr2 {BSSID}', 3, show=True)
    return 'radiobench' not in o and len(o.splitlines()) > 10, f'{len(o.splitlines())} beacons heard in 3 s, the name is in {o.count("radiobench")}'


def beacons():
    """by the clock of the router, which each beacon carries: the client misses some of them, so those it hears must be a whole number of intervals apart"""
    at = [int.from_bytes(m[24:32], 'little') for m in air(f'type mgt subtype beacon and wlan addr2 {BSSID}', 5, raw=200)]
    gaps = [(b - a) / 204800 for a, b in zip(at, at[1:])]
    whole = [round(g) for g in gaps if g > .5 and abs(g - round(g)) < .02]
    return 12 <= len(at) <= 26 and len(whole) == len(gaps) and min(whole) == 1, f'{len(at)} beacons in 5 s for an interval of 200 (24 sent), {len(whole)} of {len(gaps)} times a whole number of intervals apart'


def told(kind, what, during=None):
    """of the beacons, or of the probe responses, that the client hears in 3 s, how many have these bytes, and out of how many"""
    o = air(f'type mgt subtype {kind} and wlan addr2 {BSSID}', 3, during, raw=2000)
    return sum(what in m for m in o), len(o)


def elements():
    """hostapd changes its beacon while the BSS runs: a vendor element appears in the beacons and in the probe responses, then goes away; many changes under a download cost neither
    the link nor the rate"""
    cli, mark = f'hostapd_cli -p {D}/ctl -i {AP}', bytes.fromhex('dd0602fea7004201')
    ask = lambda: C(f'for i in 1 2 3; do iw dev {CIF} scan freq {FREQ} ssid radiobench > /dev/null 2>&1; done')
    seen = []
    for v in (mark.hex(), ''):
        R(f'{cli} set vendor_elements "{v}"; {cli} update_beacon')
        time.sleep(1)
        seen += [told('beacon', mark), told('probe-resp', mark, ask)]
    ok = all(n and (k == n if i < 2 else k == 0) for i, (k, n) in enumerate(seen))
    down = [mbps(C(iperf('-R -J', 10), timeout=25))]
    p = spawn(CLIENT, iperf('-R -J', 12))
    n = R(f'n=0; for i in $(seq 10 39); do {cli} set vendor_elements dd0602fea70042$i > /dev/null; {cli} update_beacon | grep -q OK && n=$((n+1)); sleep 0.3; done; echo $n', timeout=60).strip()
    down.append(mbps(p.communicate()[0]))
    left = C(f'grep -c CTRL-EVENT-DISCONNECTED {D}/sta.log').strip()
    return ok and n == '30' and left == '0' and down[1] > down[0] * .8, (
        'the element is in {}/{} beacons and {}/{} probe responses, once removed in {}/{} and {}/{}'.format(*(x for y in seen for x in y)) +
        f'; {down[0]:.1f} Mbit/s from the router, {down[1]:.1f} while its beacon changes {n} times, the client left {left} times')


ONCE = {0, 1, 3, 5, 7, 11, 42, 45, 48, 50, 54, 59, 61, 70, 74, 127, 191, 192, 244}         # the elements of which a beacon or a probe response has one at most


def inside(frame):
    """the numbers of the elements of a beacon or of a probe response"""
    k, ids = 36, []
    while k + 2 <= len(frame) and k + 2 + frame[k + 1] <= len(frame):
        ids.append(frame[k])
        k += 2 + frame[k + 1]
    return ids


def once():
    """the host, the driver and the firmware all write in the beacons and in the probe responses: no element may be there twice, and at 2.4 GHz the ERP element is in each"""
    ok, said = True, []
    for kind, during in ('beacon', None), ('probe-resp', lambda: C(f'for i in 1 2 3; do iw dev {CIF} scan freq {FREQ} ssid radiobench > /dev/null 2>&1; done')):
        got = [inside(f) for f in air(f'type mgt subtype {kind} and wlan addr2 {BSSID}', 4, during, raw=2000)]
        half = len(got) / 2                     # the last bytes, the checksum, may look like an element now and then
        twice = [i for i in sorted(ONCE) if sum(ids.count(i) > 1 for ids in got) > half]
        erp = BAND == '5' or sum(42 in ids for ids in got) > half
        ok = ok and bool(got) and not twice and erp
        said.append(f'{len(got)} {"beacons" if kind == "beacon" else "probe responses"}, ' + (f'element {" ".join(map(str, twice))} twice' if twice else 'nothing twice') + ('' if erp else ', no ERP element'))
    return ok, '; '.join(said)


def beside():
    """another access point starts on the same radio, then stops, then a client interface comes and goes, each with an address of its own: the client that was there before must still be
    heard at each step"""
    two, lost, e = AP + '_b', [], ''
    conf = f'interface={two}\ndriver=nl80211\nhw_mode={MODE}\ncountry_code={COUNTRY}\n{USUAL}\nssid=radiobench-b\nwmm_enabled=1\n{WPA2}\n'
    add = lambda dev, kind, addr: R(f'iw phy {PHY} interface add {dev} type {kind}; ip link set {dev} address {addr}; ip link set {dev} up')
    steps = {'interface added': lambda: add(two, '__ap', BSSID[:-2] + '1b'),
             'access point started': lambda: start(ROUTER, 'two', 'hostapd -t', conf),
             'access point stopped': lambda: stop(ROUTER, 'two'),
             'interface removed': lambda: R(f'iw dev {two} del'),
             'client interface added': lambda: add(STA, 'managed', OWN),
             'client interface removed': lambda: R(f'iw dev {STA} del')}
    try:
        for name, step in steps.items():
            step()
            if name == 'access point started' and 'AP-ENABLED' not in (o := until(ROUTER, 'two', 'AP-ENABLED|AP-DISABLED|rror', 12)):
                e = 'the second access point does not start: ' + ' | '.join(o.strip().splitlines()[-2:])[:170]
                break
            down, up = pings()
            if down < 9 or up < 9:
                lost.append(f'{name}: ping {down}/10 {up}/10')
    finally:
        stop(ROUTER, 'two')
        R(f'for i in {two} {STA}; do iw dev $i del 2>/dev/null; done')
    left = C(f'grep -c CTRL-EVENT-DISCONNECTED {D}/sta.log').strip()
    return not lost and not e and left == '0', (e or '; '.join(lost) or f'heard at each of the {len(steps)} steps') + f', the client left {left} times'


def asked_again():
    """hostapd asks the client who it is again every 8 s, which ends with new pairwise keys: at each second of a transfer, in one direction then in the other, something must still pass.  And the client must
    aggregate again after them: when it does not, the rate stays at a tenth of what it was until the client joins again"""
    said, mean, ok = [], [], True
    for way, arg in (('to the router', ''), ('from it', '-R')):
        n0 = int(R(f'grep -c "pairwise key handshake completed" {D}/ap.log') or 0)
        o = C(iperf(f'-J {arg}', 28), timeout=60)
        n = int(R(f'grep -c "pairwise key handshake completed" {D}/ap.log') or 0) - n0
        try:
            each = [i['sum']['bits_per_second'] / 1e6 for i in json.loads(o)['intervals']]
        except (ValueError, KeyError):
            each = []
        idle = sum(x < 0.1 for x in each)
        mean.append(sum(each) / max(len(each), 1))
        ok = ok and n >= 2 and len(each) >= 25 and idle <= 2
        said.append(f'{way} {mean[-1]:.1f} Mbit/s, {idle} s of {len(each)} without anything, {n} new keys')
    after = mbps(C(iperf('-J', 5), timeout=30))
    ok = ok and after > .5 * mean[0]
    said.append(f'to the router again {after:.1f} Mbit/s')
    left = C(f'grep -c CTRL-EVENT-DISCONNECTED {D}/sta.log').strip()
    return ok and left == '0', '; '.join(said) + f'; the client left {left} times'


def enterprise():
    """WPA2-Enterprise with PEAP, the authentication server being the one inside hostapd (the usual period of the questions is an hour: https://github.com/kaloz/mwlwifi/issues/372)"""
    with tempfile.TemporaryDirectory() as d:
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '3650', '-subj', '/CN=bench', '-keyout', d + '/key', '-out', d + '/crt'], capture_output=True, check=True)
        for n in ('key', 'crt'):
            R(f'umask 077; mkdir -p {D}; cat > {D}/eap.{n}', stdin=open(f'{d}/{n}').read())
    word = secrets.token_hex(8)
    R(f'umask 077; cat > {D}/eap.users', stdin=f'"bench" PEAP\n"bench" MSCHAPV2 "{word}" [2]\n')
    return linked(asked_again, f'wpa=2\nwpa_key_mgmt=WPA-EAP\nrsn_pairwise=CCMP\nieee8021x=1\neap_server=1\neap_user_file={D}/eap.users\nserver_cert={D}/eap.crt\nprivate_key={D}/eap.key\neap_reauth_period=8',
                  net=f'key_mgmt=WPA-EAP\n proto=RSN\n pairwise=CCMP\n group=CCMP\n eap=PEAP\n identity="bench"\n password="{word}"\n phase2="auth=MSCHAPV2"')()


def classes():
    """a download in each of five classes of traffic, one after the other.  Each has its own aggregation session, and the 88W8864 has four queues for those of all its stations: the last one must not wait until one is given back"""
    got = []
    for tos in (0x00, 0x20, 0x48, 0x80, 0xa0):    # TID 0, 1, 3, 4, 5 (RFC 8325: 0x40 is TID 0 again, 0x60 is TID 4)
        time.sleep(3)
        got.append(mbps(C(iperf(f'-R -S {tos} -J', 4), timeout=30)))
    return got[-1] > .6 * got[0], 'TID 0, 1, 3, 4, 5: ' + ', '.join(f'{x:.1f}' for x in got) + ' Mbit/s'


def received(secs=4, sent=False):
    """a download, and the rates that the client reads from its data frames meanwhile: (Mbit/s, {rate: how many times seen}).  sent: those that the router's firmware says it sent them at"""
    p = spawn(CLIENT, iperf('-R -J', secs))
    end, dev, way = (R, AP, 'tx') if sent else (C, CIF, 'rx')
    o = end(f"sleep 1; for i in $(seq {5 * (secs - 1)}); do iw dev {dev} station dump | sed -n 's/.*{way} bitrate:[ \t]*//p'; usleep 200000 2>/dev/null || sleep 0.2; done", timeout=secs + 25)
    seen = {}
    for l in o.splitlines():
        seen[l.strip()] = seen.get(l.strip(), 0) + 1
    return mbps(p.communicate()[0]), seen


def guards(secs=3):
    """how many frames of a download the third machine (ear) from the router with the long guard interval, and with the short one: some clients say "short GI" of any frame"""
    if len(EAR) != 2:
        return 0, 0
    host, phy = EAR
    p = spawn(CLIENT, iperf('-R', secs + 1))
    o = sh(host, f'iw dev {MON} del 2>/dev/null; iw phy {phy} interface add {MON} type monitor flags control otherbss; ip link set {MON} up; '
           + lim(secs, f"tcpdump -i {MON} -s 120 -n -e 'wlan addr2 {BSSID} and type data' 2>/dev/null > /tmp/{MON}")
           + f'; grep -c "long GI" /tmp/{MON}; grep -c "short GI" /tmp/{MON}; rm -f /tmp/{MON}; iw dev {MON} del').split()
    p.communicate()
    return tuple(map(int, o)) if len(o) == 2 else (0, 0)


def limits():
    """iw set bitrates: the client then only receives the rates that are left, at any moment of a download, also when it joins again, and all of them come back at the end"""
    b = '2.4' if BAND == '2' else '5'
    leg, vht = f'legacy-{b} ' + ('1 2 5.5 11' if BAND == '2' else '6 12 24'), 'vht-mcs-5' if BAND == '5' else ''
    old = lambda r: re.fullmatch(r'(1|2|5\.5|11|6|12|24)(\.0)? MBit/s', r)
    CASES = [('HT MCS 3 only', f'{leg} ht-mcs-{b} 3 {vht}', lambda r: re.search(r' MCS 3\b', r) or old(r)),
             ('no HT nor VHT', f'{leg} ht-mcs-{b} {vht}', old),
             ('long guard interval', f'lgi-{b}', lambda r: 'short GI' not in r)]
    if BAND == '5':
        CASES[:0] = [('VHT, one stream up to MCS 7', f'{leg} ht-mcs-5 vht-mcs-5 1:0-7', lambda r: re.search(r'VHT-MCS [0-7] .*VHT-NSS 1\b', r) or old(r))]
    first = received()[0]
    said, ok = [f'without a limit {first:.1f} Mbit/s'], True
    for name, args, good in CASES:
        e = R(f'iw dev {AP} set bitrates {args} 2>&1').strip()
        if e:
            return False, f'{name}: iw says "{e}"'
        for again in (0, 1) if name == CASES[0][0] else (0,):
            if again and not client_joins(JOIN):
                return False, f'{name}: the client cannot join again: {HZ["why"]}'
            time.sleep(1)
            rate, seen = received()
            if args == 'lgi-5':
                long, short = guards()
                if long + short > 100 or short:         # fewer: the listener hears this client badly, it says nothing
                    ok = ok and rate > 0.5 and not short
                    said.append(f'{name} {rate:.1f} (the ear hears {long} frames with it, {short} with the short one)')
                    continue
                rate, seen = received(sent=True)                            # nobody else listens, or hears it
                name += ', says the router'
            bad = [r for r in seen if not good(r)]
            ok = ok and rate > 0.5 and bool(seen) and not bad
            said.append(f'{name}{", client back" if again else ""} {rate:.1f} ({"also " + ", ".join(bad) if bad else ", ".join(sorted(seen)) or "nothing seen"})')
    R(f'iw dev {AP} set bitrates')
    time.sleep(1)
    last = received()[0]
    said.append(f'limit gone {last:.1f}')
    if last <= first * .8:                              # the rate control climbs again for some seconds, longer at 2.4 GHz
        last = received()[0]
        said.append(f'then {last:.1f}')
    return ok and last > first * .8, '; '.join(said)


def radio_row(radio, freq):
    def run():
        e = router_ap(WPA2, radio)
        if e:
            return None, 'hostapd: ' + e
        if not client_joins(JOIN, freq=freq):
            return False, 'no association: ' + HZ['why']
        ok, t = traffic()
        i = R(f"iw dev {AP} info | sed -n 's/.*channel /channel /p'").strip()
        x = re.sub(r'\s+', ' ', C(f"iw dev {CIF} station dump | grep -E 'tx bitrate|rx bitrate'")).strip()
        mode = 'VHT-MCS' if 'ieee80211ac=1' in radio else 'MCS' if 'ieee80211n=1' in radio else 'MBit/s'      # the link must be in the mode that was asked
        return ok and mode in x, f'{t}; {i}; {x}'
    return run


def csa(radio, to, freq, args):
    """the channel changes under traffic: the client follows, and the keys are still good for the group frames"""
    def run():
        e = router_ap(WPA2, radio)
        if e:
            return None, 'hostapd: ' + e
        if not client_joins(JOIN):
            return False, 'no association: ' + HZ['why']
        p = spawn(CLIENT, iperf('-R -J', 7))
        time.sleep(2)
        a = R(f'hostapd_cli -p {D}/ctl -i {AP} chan_switch 5 {freq} {args}').strip().splitlines()[-1:]
        rate = mbps(p.communicate()[0])
        ours, his = (re.search(r'channel (\d+)', f(f'iw dev {d} info')) for f, d in ((R, AP), (C, CIF)))
        lost = C(f'grep -c CTRL-EVENT-DISCONNECTED {D}/sta.log').strip()
        ok, t = traffic()
        both = [m[1] if m else '-' for m in (ours, his)]
        return ok and lost == '0' and both == [to, to], f'{a}: router on {both[0]}, client on {both[1]}, which left {lost} times, {rate:.1f} Mbit/s across it; {t}'
    return run


def edca():
    """the requests of the router wait for up to 1023 slots of 9 us before they go out"""
    ms = []
    for q in ('', '\ntx_queue_data2_aifs=3\ntx_queue_data2_cwmin=1023\ntx_queue_data2_cwmax=1023\ntx_queue_data2_burst=0'):
        e = router_ap(WPA2 + q)
        if e:
            return None, 'hostapd: ' + e
        if not client_joins(JOIN):
            return False, 'no association: ' + HZ['why']
        m = re.search(r'= [\d.]+/([\d.]+)/', R(f'ping -c 100 -A -q {NET}.2'))
        ms.append(float(m[1]) if m else 0.0)
        clean()
    return ms[0] > 0 and ms[1] - ms[0] > 2.5, f'the round trip goes from {ms[0]:.1f} to {ms[1]:.1f} ms when the best effort queue of the router waits for 0 to 1023 slots'


def antennas():
    out, ok = [], True
    for m in ('0x1', '0x3', '0x7', '0xf'):
        R(f'iw phy {PHY} set antenna {m} {m}')
        have = re.search(r'Configured Antennas: (.*)', R(f'iw phy {PHY} info'))
        if router_ap(WPA2, USUAL.replace('[SU-BEAMFORMER]', '') if m == '0x1' else USUAL) or not client_joins(JOIN):      # one antenna aims at nobody: the driver takes this capability back
            ok, t = False, 'no link'
        else:
            k, t = traffic()
            ok = ok and k and bool(have) and have[1] == f'TX {m} RX {m}'
            t = f'{level()} dBm, ' + t.split(', ', 1)[1]
        out.append(f'{m}: {t}')
        clean()
    return ok, '; '.join(out)


def many():
    """16 BSS, the most the driver announces, each with its beacons; the client joins the last one"""
    more = ''.join(f'\nbss={AP}_{i}\nbssid={BSSID[:-2]}{0x10 + i:02x}\nssid=radiobench{i}\n{WPA2}' for i in range(1, 16))
    e = router_ap(WPA2 + more, wait=20)
    if e:
        return None, 'hostapd: ' + e
    client_dev('managed')
    C(f'ip link set {CIF} up')
    seen = set()
    for _ in range(5):
        seen |= set(re.findall(r'SSID: (radiobench\d*)$', C(f'iw dev {CIF} scan freq {FREQ}', timeout=20), re.M))
        if len(seen) == 16:
            break
    last = f'{AP}_15'
    R(f'ip addr flush dev {AP}; ip addr add {NET}.1/24 dev {last}')
    if not client_joins(JOIN, ssid='radiobench15'):
        return False, f'{len(seen)}/16 names heard, no association with the last: ' + HZ['why']
    ok, t = traffic(dev=last)
    return ok and len(seen) == 16, f'{len(seen)}/16 names heard; on the last one {t}'


def slot():
    """two BSS with WPA2, then an open one that takes the slot of the first in the firmware: its group frames must leave in the clear"""
    e = router_ap(WPA2 + f'\nbss={AP}_1\nbssid={BSSID[:-2]}11\nssid=radiobench1\n{WPA2}')
    if e:
        return None, 'hostapd: ' + e
    clean()
    return linked(lambda: (True, 'an open BSS after two with WPA2'), '', net='key_mgmt=NONE')()


def mesh():
    """a secured mesh (SAE) between the router and the client: the pair, the group frames of the router, which must go out encrypted, and the traffic both ways"""
    def run():
        if MESH_ON:
            C(f'ip link set {CIF} down; {MESH_ON}; sleep 2')
        try:
            stop(ROUTER, 'sta')
            router_dev(MP, 'mp', OWN)
            client_dev('mp')
            conf = f'user_mpm=1\nnetwork={{\n ssid="radiobench-mesh"\n mode=5\n frequency={FREQ}\n key_mgmt=SAE\n psk="{PSK}"\n proto=RSN\n pairwise=CCMP\n group=CCMP\n beacon_int=100\n {'disable_ht40=1' if BAND == '2' else ''}\n}}\n'    # the beacon interval and the channel of the access points, or EBUSY
            for host, dev, n in (ROUTER, MP, 1), (CLIENT, CIF, 2):
                start(host, 'sta', f'wpa_supplicant -t -D nl80211 -i {dev} -c', conf)
                sh(host, f'sleep 1; ip addr add {NET}.{n}/24 dev {dev}')
            o = R(f'for i in $(seq 25); do iw dev {MP} station dump | grep -q ESTAB && {{ echo there; break; }}; sleep 1; done; cat {D}/sta.log', timeout=45)
            if not o.startswith('there'):
                for host in (ROUTER, CLIENT):
                    if re.search('mode=5|failed to parse|nvalid|not support|Failed to', e := sh(host, f'cat {D}/sta.log; true')):
                        return None, ('the router: ' if host == ROUTER else 'the client: ') + ' | '.join(e.strip().splitlines()[-2:])[-170:]
                return False, 'no pair: ' + ' | '.join(o.strip().splitlines()[-2:])[-170:]
            group = f'type data and wlan addr2 {OWN} and wlan addr1 ff:ff:ff:ff:ff:ff'
            heard_ = [l for l in air(group, 6, lambda: R(f'ip neigh flush dev {MP}; ping -c 4 -W 1 {NET}.9'), show=True).splitlines() if l.strip()]
            clear = [l for l in heard_ if 'Data IV' not in l]
            ok, t = traffic(dev=MP)
            return ok and bool(heard_) and not clear, f'{len(heard_)} group frames of the router heard, {len(clear)} in the clear; {t}'
        finally:
            if MESH_OFF:
                stop(CLIENT, 'sta')
                C(f'ip link set {CIF} down; {MESH_OFF}; sleep 2')
    return run


ROWS = [('cipher ' + n if '802.11w' not in n else n, f) for n, f in family(cipher)]
ROWS += [('client, ' + n, f) for n, f in family(as_client)]
ROWS += [('mesh, SAE', mesh())]
ROWS += [('group key renewed', linked(renewed, WPA2 + '\nwpa_group_rekey=1')), ('client, group key renewed', as_client(WPA2 + '\nwpa_group_rekey=2', JOIN, ('CCMP', 'CCMP'), 12)),
         ('pairwise key renewed', linked(rekeyed, WPA2 + '\nwpa_ptk_rekey=4')), ('client, pairwise key renewed', as_client(WPA2 + '\nwpa_ptk_rekey=4', JOIN, ('CCMP', 'CCMP'), 12))]
ROWS += [('keys heard from outside, both renewed', outside('\nwpa_group_rekey=1\nwpa_ptk_rekey=3', 20, 'true')),
         ('keys heard from outside, client sent away', outside('', 20, f'for i in 1 2 3 4 5; do sleep 3; hostapd_cli -p {D}/ctl -i {AP} deauthenticate 02:fe:b3:77:21:5a > /dev/null; done'))]
ROWS += [(f'packet numbers, {c}', nonces(c)) for c in ('GCMP', 'GCMP-256')]
ROWS += [('setting RTS threshold', linked(rts)), ('setting transmit power', linked(power)), ('setting hidden name', linked(hidden, WPA2 + '\nignore_broadcast_ssid=1', net='scan_ssid=1\n ' + JOIN)),
         ('beacon changed while the BSS runs', linked(elements)), ('each element once in the beacon', linked(once)), ('another interface starts and stops', linked(beside)), ('rates chosen by the host', linked(limits)),
         ('WPA2-Enterprise, asked again every 8 s', enterprise),
         ('five classes of traffic in a row', linked(classes)),
         ('survey', linked(survey)), ('scan', linked(scan)), ('monitor', linked(monitor)), ('power save of a client', linked(asleep)), ('U-APSD of a client', uapsd), ('PS-Poll of a client', polled)]
if BAND == '2':
    G = '60 90 120 180 240 360 480 540'
    GONLY = f'channel=6\nieee80211n=0\nsupported_rates={G}\nbasic_rates=60 120 240'
    HT20 = f'channel=6\nieee80211n=1\nht_capab={ALL}'
    RADIO_ROWS = [('802.11b only', 'channel=6\nieee80211n=0\nsupported_rates=10 20 55 110\nbasic_rates=10 20', 2437),
                  ('802.11b and g', f'channel=6\nieee80211n=0\nsupported_rates=10 20 55 110 {G}\nbasic_rates=10 20 55 110', 2437),
                  ('802.11g only', GONLY, 2437),
                  ('HT20, long guard interval', 'channel=6\nieee80211n=1\nht_capab=', 2437)]
    RADIO_ROWS += [(f'HT20, channel {c}', f'channel={c}\nieee80211n=1\nht_capab={ALL}', 2407 + 5 * c) for c in range(1, 14)]
    RADIO_ROWS += [(f'HT40{s}, channel {c}', f'channel={c}\nieee80211n=1\nnoscan=1\nht_capab=[HT40{s}]{ALL}', 2407 + 5 * c) for s, c in (('+', 1), ('+', 9), ('-', 5), ('-', 13))]
    CSA = csa(HT20, '11', 2462, 'ht')
else:
    HT, VHT = 'channel=36\nnoscan=1\nieee80211n=1\nht_capab=', 'ieee80211ac=1\nvht_capab=' + ('[SHORT-GI-80]' if CHIP == '88W8864' else '[RXLDPC][SHORT-GI-80][MAX-MPDU-11454]')
    HT20 = f'{HT}{ALL}'
    RADIO_ROWS = [('802.11a only', 'channel=36\nieee80211n=0', 5180), ('HT20', HT20, 5180), ('HT40+', f'{HT}[HT40+]{ALL}', 5180), ('HT40-, channel 40', f'{HT20.replace("=36", "=40")}[HT40-]', 5200),
                  ('VHT20', f'{HT20}\n{VHT}\nvht_oper_chwidth=0', 5180), ('VHT40', f'{HT}[HT40+]{ALL}\n{VHT}\nvht_oper_chwidth=0', 5180), ('VHT80', USUAL, 5180)]
    CSA = csa(HT20, '44', 5220, 'ht')
ROWS += [('radio ' + n, radio_row(r, f)) for n, r, f in RADIO_ROWS]
ROWS += [('radio channel switch announced to the client', CSA), ('radio EDCA parameters', edca), ('radio antennas', antennas), ('radio 16 BSS', many), ('slot of another BSS', slot),
         ('radio beacon interval', linked(beacons, radio=USUAL + '\nbeacon_int=200\ndtim_period=3'))]


def kept(name):
    """KEEP=directory: the logs of the two ends when a row is RED, for the reason to be found (no key in them)"""
    if os.environ.get('KEEP'):
        os.makedirs(os.environ['KEEP'], exist_ok=True)
        with open(os.path.join(os.environ['KEEP'], f'{BAND}_{re.sub(r"[^A-Za-z0-9]+", "-", name)}_{time.strftime("%H%M%S")}.log'), 'w') as f:
            for host in (ROUTER, CLIENT):
                f.write(f'== {host}\n' + sh(host, f'cat {D}/ap.log {D}/sta.log 2>/dev/null | grep -v -i -E "pass|psk=|hexdump|key data"') + '\n')


def other_address():
    """each row under addresses the firmware has not had before: with the same ones all along, a command that never left went unseen (the driver did not describe a BSS with WPA of two ciphers
    to the firmware, which kept the address of the row before)"""
    global BSSID, OWN
    BSSID, OWN = (a[:9] + f'{int(a[9:11], 16) % 255 + 1:02x}' + a[11:] for a in (BSSID, OWN))


def tried(run):
    """a row that the bench itself breaks (the client gone in the middle of a capture) is RED, and the ones after it still run"""
    try:
        return run()
    except (EOFError, OSError, ValueError, subprocess.TimeoutExpired) as e:
        return False, f'the bench: {e!r}'[:160]


def ready(argv):
    """both ends answer, have the programs and serve nobody else -> the lock on the client, held until the program ends"""
    if not R('echo there') or not C('echo there'):
        sys.exit(f'{ROUTER} or {CLIENT} does not answer to ssh without a password')
    for host, tools in (ROUTER, 'hostapd wpa_supplicant iperf3 tcpdump python3 iw'), (CLIENT, 'hostapd wpa_supplicant iperf3 tcpdump python3 iw'):
        if lack := sh(host, f'for i in {tools}; do command -v $i > /dev/null || echo $i; done').split():
            sys.exit(f'{host}: {", ".join(lack)} not installed')
    held = open(os.path.join(tempfile.gettempdir(), f'radiobench-{re.sub("[^A-Za-z0-9]", "-", CLIENT + CIF)}.lock'), 'w')
    try:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit('this client is in use by another run')
    n = R(f'for i in $(ls /sys/class/ieee80211/{PHY}/device/net); do iw dev $i station dump; done | grep -c ^Station').strip()
    if n != '0' and '--force' not in argv:
        sys.exit(f'{n or "?"} station(s) on {PHY} of the router: nothing done (--force to run all the same)')
    R(f'mkdir -p {D}')
    C(f'mkdir -p {D}')
    return held


def versions():
    """the first digits of the md5 of the firmware and of the module"""
    return '/'.join((R(f'md5sum < {f}').split() + ['?'])[0][:8] for f in (f'/lib/firmware/mwlwifi/{CHIP}.bin', '/lib/modules/$(uname -r)/mwlwifi.ko'))


def take():
    """the radio for the bench alone"""
    R(f'wifi down {RADIO}', timeout=60)
    time.sleep(3)


def leave(taken):
    """both ends as they were"""
    small_off()
    clean()
    R(f'kill $(cat {D}/iperf.pid) 2>/dev/null; iw phy {PHY} set rts off; rm -rf {D}')
    C(f'kill $(cat {D}/iperf.pid) 2>/dev/null; rm -rf {D}; ' + (f'iw dev {CIF} del' if CPHY else f'iw dev {CIF} set type managed'))
    if taken:
        R(f'(wifi up {RADIO} < /dev/null > /dev/null 2>&1 &)')


def main(argv):
    words = option('-k').split(';')
    rows = [(n, f) for n, f in ROWS if any(re.search(w, n) for w in words)]
    if '-l' in argv:
        print('\n'.join(n for n, _ in rows))
        return 0
    held = ready(argv)
    before = {}
    if option('-B'):
        for l in open(option('-B')):
            f = l.split('\t')
            if len(f) > 3 and f[1] == BAND:
                before[f[3]] = f[2]
    worse = []
    out = open(option('-o'), 'a') if option('-o') else None
    fw = versions()
    print(f'firmware/module {fw}, {len(rows)} rows', flush=True)
    server()
    down, bad = False, 0
    try:
        for name, run in rows:
            if (name.startswith('radio') or TAKES) and not down:
                take()
                down = True
            other_address()
            e0, k0, t0 = refused(), len(complaints()), time.time()
            ok, text = tried(run)
            if ok is False:
                text += deaf()
                kept(name)
            clean()
            if ok is False and not C('echo there'):
                print(f'RED   {name}: {text}: the client no longer answers, stopped here', flush=True)
                bad += 1
                break
            if ok is False:             # once more, with a client that was reset: a row is RED when it is twice
                reset()
                server()
                other_address()
                first = text
                ok, text = tried(run)
                if ok is False:
                    text += deaf()
                    kept(name)
                clean()
                text += f' (second try; first: {first[:300]})'
            k = complaints()[k0:]
            if k:
                ok, text = False, f'{text}; KERNEL: {len(k)} lines, {k[0][:110]}'
            new = [c for c, n in refused().items() if int(n) > int(e0.get(c, 0))]
            v = 'SKIP ' if ok is None else 'GREEN' if ok else 'RED  '
            bad += ok is False
            print(f'{v} {name}: {text}' + (f'; refused by the firmware: {" ".join(new)}' if new else '') + f'  ({time.time() - t0:.0f} s)', flush=True)
            if ok is False and before.get(name) == 'GREEN':
                worse.append(name)
            if out:
                out.write(f'{fw}\t{BAND}\t{v.strip()}\t{name}\t{text}\t{" ".join(new)}\n')
                out.flush()
    finally:
        leave(down)
        held.close()
    print(f'{bad} RED')
    if before:
        print('GREEN before, RED now: ' + ('; '.join(worse) or 'nothing'))
        return 1 if worse else 0
    return 1 if bad else 0


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, lambda *x: sys.exit(143))        # stopped: both ends are cleaned all the same
    sys.exit(main(sys.argv[1:]))
