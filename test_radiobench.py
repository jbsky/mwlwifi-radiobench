#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""test_radiobench.py - the judgement of radiobench.py on made-up answers: no router, no client, one second"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
with tempfile.NamedTemporaryFile('w', suffix='.conf') as f:
    f.write('[band 5]\nrouter = none\nphy = phy0\nradio = radio0\nchip = 88W8964\nclient = none\nclient_if = none\near = other phy0\n')
    f.flush()
    sys.argv = ['radiobench.py', '-b', '5', '-c', f.name]
    sys.path.insert(0, HERE)
    import radiobench as rb  # noqa: E402

bad = n = 0


def check(name, got, want):
    global bad, n
    n += 1
    if got != want:
        bad += 1
        print('FAIL', name, 'gives', got, 'instead of', want)


def transfer(rate, secs=28):
    return json.dumps({'intervals': [{'sum': {'bits_per_second': rate, 'bytes': 1}}] * secs, 'end': {'sum_received': {'bits_per_second': rate}}})


rb.time.sleep = lambda s: None
GOOD, ERROR = transfer(30e6), json.dumps({'error': 'unable to receive control message'})
NOTHING = json.dumps({'intervals': [{'sum': {'bytes': 0}}] * 3, 'end': {'sum_received': {'bits_per_second': 0}}})

# an error of iperf3 is measured again and counts; a real zero stays one
rb.R = lambda c, **k: 'signal:  -50 dBm\n'
for name, answers, want, told in (('both good', [GOOD, GOOD], [30, 30], 0), ('an error, then good', [GOOD, ERROR, GOOD], [30, 30], 1), ('errors only', [GOOD, ERROR, ERROR], [30, 0], 1),
                                  ('nothing came', [GOOD, NOTHING, GOOD], [30, 0], 1), ('no answer at all', [GOOD, '', GOOD], [30, 30], 1)):
    left = list(answers)
    rb.C = lambda c, **k: left.pop(0)
    rb.notes.clear()
    check(name, (rb.rates(), len(rb.notes), left), (want, told, []))

# the client must still aggregate after the new keys
for name, last, want in (('aggregates again', 420e6, True), ('no longer aggregates', 43e6, False)):
    left, count = [transfer(430e6), transfer(430e6), transfer(last, 5)], iter((1, 4, 4, 8))
    rb.C = lambda c, **k: left.pop(0) if 'iperf' in c else '0'
    rb.R = lambda c, **k: str(next(count))
    check(name, rb.asked_again()[0], want)

# the long guard interval: an ear that hears next to nothing of the client says nothing, one that hears the short one condemns
rb.R, rb.C = lambda c, **k: '', lambda c, **k: ''
rb.client_joins = lambda *a, **k: True
SEEN = {'1:0-7': '400.0 MBit/s VHT-MCS 7 80MHz short GI VHT-NSS 1', '-5 3 ': '60.0 MBit/s MCS 3 40MHz', 'legacy-5 6 12 24 ht-mcs-5 vht-mcs-5': '24.0 MBit/s'}
for name, ear, router, want in (('the ear hears the long one', (900, 0), '', True), ('the ear hears the short one', (900, 3), '', False),
                                ('the ear is deaf, the router says long', (4, 0), '390.0 MBit/s VHT-MCS 4', True), ('the ear is deaf, the router says short', (4, 0), '433.3 MBit/s VHT-MCS 4 short GI', False)):
    now = ['']

    def asked(c, **k):
        now[0] = c
        return ''

    def received(secs=4, sent=False):
        if sent:
            return 100.0, [router]
        return 100.0, [next((v for k, v in SEEN.items() if k in now[0]), '433.3 MBit/s VHT-MCS 9 short GI')]
    rb.R, rb.received, rb.guards = asked, received, lambda secs=3, ear=ear: ear
    check(name, rb.limits()[0], want)

# an element twice in the frames; the checksum that looks like one in a frame is nothing
ie = lambda *ids: bytes(36) + b''.join(bytes([i, 1, 0]) for i in ids)
for name, frames, want in (('each element once', [ie(0, 1, 3, 42)] * 9, True), ('ERP twice', [ie(0, 1, 42, 42)] * 9, False), ('a checksum like an element', [ie(0, 1, 42)] * 8 + [ie(0, 1, 42, 1)], True),
                           ('vendor elements', [ie(0, 221, 221)] * 9, True), ('nothing heard', [], False)):
    rb.air = lambda *a, f=frames, **k: f
    check(name, rb.once()[0], want)
rb.BAND = '2'
rb.air = lambda *a, **k: [ie(0, 1, 3)] * 9
check('no ERP element at 2.4 GHz', rb.once()[0], False)

# the client while another access point comes and goes
rb.start = rb.stop = lambda *a: None
rb.until = lambda *a: 'AP-ENABLED'
rb.C = lambda c, **k: '0'
for name, heard, want in (('heard all along', [(10, 10)] * 6, True), ('no longer heard once it starts', [(10, 10), (0, 0), (0, 0)] + [(10, 10)] * 3, False)):
    left = list(heard)
    rb.pings = lambda dev=None: left.pop(0)
    check(name, rb.beside()[0], want)

# the rows of a band: each name once, or -B compares the wrong ones
names = [r[0] for r in rb.ROWS]
check('names of the rows', sorted({x for x in names if names.count(x) > 1}), [])

# a client that hears badly is named in a RED row
for name, answer, want in (('a client that hears well', '\tnoise:\t\t-108 dBm\n', ''), ('too much noise', '\tnoise:\t\t-82 dBm\n', '; THE CLIENT hears -82 dBm of noise'), ('a card that does not say', '', '')):
    rb.C = lambda c, **k: answer
    check(name, rb.deaf(), want)

print(f"test_radiobench: {f'{bad} FAIL of {n}' if bad else f'ok ({n} cases)'}")
sys.exit(bool(bad))
