# mwlwifi-radiobench

Tries on a real router what the [mwlwifi](https://github.com/kaloz/mwlwifi) driver announces: every cipher, WPA3, protected management frames, client mode, mesh, power
save, key renewal, each channel width, 16 access points, channel switch...  87 rows at 2.4 GHz and 73 at 5 GHz, each GREEN, RED or SKIP.

`measure.py` then measures the radio, with the same settings: throughput, air time, rates, losses and processors, at both ends in one trial (see [below](#the-whole-picture-measurepy)).

It complements the KUnit tests of the driver, which need no card.

## What you need

- A router with an 88W8864 or an 88W8964 and OpenWrt, that you can afford to cut: `opkg`/`apk` packages `hostapd` and `wpa-supplicant` in their full version (`wpad-openssl` or
  `wpad-mbedtls`), `iw-full`, `iperf3`, `tcpdump`, `python3`.  **Its Wi-Fi goes down and up during a run.**
- A Linux machine with a Wi-Fi client, reached by a cable: `hostapd`, `wpasupplicant`, `iw`, `iperf3`, `tcpdump`, `python3`.  NetworkManager must leave the interface alone
  (`nmcli device set wlan0 managed no`).
- `ssh` as root to both, with a key.  They can be the machine you run it on: `root@localhost`.
- The firewall of OpenWrt rejects what comes from the interfaces of the bench, and every row is then RED for its traffic.  Let them in until the next reload of the firewall
  (found by neheb): `nft insert rule inet fw4 input iifname "bench*" accept`

## Run

```sh
cp bench.conf.example bench.conf      # hosts, interfaces, chip
./radiobench.py -b 2 -l               # the rows
./radiobench.py -b 2 -k 'cipher CCMP$;mesh'
./radiobench.py -b 2 -o before.tsv    # all of them; the 5 GHz ones take about 25 minutes
```

A client has faults of its own, so a RED row alone proves nothing.  Compare two drivers with the same client:

```sh
./radiobench.py -b 2 -o before.tsv    # with master
./radiobench.py -b 2 -o after.tsv -B before.tsv     # with your change: fails if a GREEN row became RED
```

`KEEP=logs` keeps the logs of both ends for the RED rows.

## The whole picture: measure.py

A throughput alone does not say what holds it back.  `measure.py` takes at each run what the router, the client and the air say of it, and ends with what stands out:

```sh
./measure.py -b 5 -n master -o before.jsonl
./measure.py -b 5 -n mine -o after.jsonl -B before.jsonl      # the two side by side
./measure.py -b 5 -k 'A:4:down;A:16:down:50M'                 # runs of your choice
```

```
run      name       n cl Mbit/s min-max    each dips% ping  p90 lost ... airTX% airRX% busy% ... dBm idleC% idleR% ... group MCS of the A-MPDUs sent, share, lossy = reports with 12 % lost or more
A:1:down 9.3.2.12   2  A    473 473-474 473-473     0  8.5 11.8    0         46      4    50     -62     36     70        35 3SS MCS8 ht80 85% (lossy 3%), 3SS MCS7 ht80 6% (lossy 2%), ...
A:1:down 9.3.240.15 2  A    646 626-666 646-646     3  8.2 12.9    0         72      5    76     -64     23     65        24 3SS MCS8 ht80 63% (lossy 3%), 3SS MCS7 ht80 20%, ...
A:4:down 9.3.2.12   2  A    614 608-621 149-161     0 16.4 20.2    0         60      4    64     -62     24     60        36 3SS MCS8 ht80 89% (lossy 3%), 3SS MCS7 ht80 7%, ...
A:4:down 9.3.240.15 2  A    713 704-721 177-179     0  8.6 18.6    0         76      6    81     -62     14     49        26 3SS MCS8 ht80 80% (lossy 2%), 3SS MCS8 ht80 lgi 14% (lossy 5%), ...
A:4:up   9.3.240.15 2  A    715 711-720 141-236     0 15.1 20.8    0          4     66    71     -63      4     53         1 3SS MCS8 ht80 57% (lossy 17%), ...

To look at:
A:4:up 9.3.240.15 A: the client has a core at its limit: not a figure of the router
```

(Two firmwares of a WRT3200ACM with the same driver, at 5 GHz and 80 MHz, with a QCA9984 of 3 streams as the client, 1 January 2027; some columns left out.)

| | |
|---|---|
| `run` | clients, connections and way: `A:4:down` is 4 connections from the router to the client |
| `Mbit/s`, `min-max`, `each`, `dips%` | median of the runs, the slowest and the fastest; the slowest and the fastest connection; share of the half seconds under 70 % of the median |
| `ping`, `p90`, `lost` | 50 pings a second during the run: median and 90th percentile in ms, number lost |
| `rtx`, `rtt`, `cwnd` | TCP: segments sent again, round trip in ms, window in KB |
| `airTX%`, `airRX%` | air time of the client, from the router and to it, as the driver counts it |
| `busy%`, `sends%` | the channel: busy for anybody, busy with what the router sends |
| `retry%`, `failed`, `dBm` | frames sent again by the router, given up, signal of the client |
| `idleC%`, `idleR%` | what is left of the busiest core: client, router |
| `dropsC`, `dropsQ`, `temp` | packets dropped by the client and by the queues of the router; its temperature |
| `group`, `MCS...` | frames per A-MPDU, and the rates they went at, with those that lose (from `tx_hist` of the driver) |

A busy core makes the figure one of the processor and not of the radio: the report says so.  It also names a client that is
too near, that hears too much noise, or whose radio throws frames away.  The router itself sends and receives here, which costs it more than to forward for somebody behind it.

## After a change of the bench

`./test_radiobench.py` and `./test_measure.py` try the judgement and the figures on made-up answers, in one second and without any device.

## The ideal bench

What we would set up from the start, each line learned the hard way:

- **The logs go to another machine.**  A router that freezes or restarts loses its own.  OpenWrt sends
  them with syslog, to rsyslog, VictoriaLogs, Loki or any other:

  ```sh
  uci set system.@system[0].log_ip='192.0.2.10'	# the machine that keeps them
  uci set system.@system[0].log_port='514'
  uci set system.@system[0].log_proto='tcp'
  uci commit system && /etc/init.d/log restart
  ```

  The router, the client and the third radio all send theirs, with their clocks set by NTP.  Then search
  weeks of them at once for `timed out, return code` or `firmware stopped responding`, and look at what
  the freezes have in common: the row, the time since the start, the firmware.
- **The serial console is recorded all the time**, not opened after the fact: the last words of a kernel that
  dies go there and nowhere else, the network is already gone.  A small machine beside the router keeps the
  port open and sends each line to the same place as the logs, for example with a service that runs

  ```sh
  stty -F /dev/ttyUSB0 115200 raw -echo
  cat /dev/ttyUSB0 | logger -n 192.0.2.10 -P 514 -T -t serial-router
  ```

  Nothing else may open the port meanwhile: two readers share the characters between them.
- **The router can be cut from the mains** by a smart plug, since a restart does not reset the radios.
- **It is reached by cable**, never through the radio under test.
- **Two clients of different makes** on each band.  When both fail it is the router; when one does it may be
  the client.  A client that runs the driver under test does not count.
- **A third radio that only listens**, with the noise and the use of the channel written down every ten
  seconds.
- **It runs for more than 72 minutes** without a restart: the clock of the chip, 32 bits of microseconds,
  goes back to zero after 71 minutes and 35 seconds.
- **A known good version is tried the same day**, before and after the new one.

## The clock that goes back to zero (88W8964)

`clock/clockwrap.sh` shows in half a minute a freeze that takes 72 minutes to come by itself: the clock of
the chip is put ten seconds before its zero while the radio is on without beacons, then the channel is
changed.  The vendor's firmware and the open one up to 9.3.240.13 have the fault, 9.3.240.14 corrects it.
It needs a driver built with `clock/fwmem.patch`, which reads and writes the memory of the firmware: for a
test router only.

```sh
scp -O clock/clockwrap.sh root@router:/tmp/
ssh root@router sh /tmp/clockwrap.sh phy0 radio0	# RED: restart the router
```

## What it does to your router

Both programs write only in `/tmp`, use addresses of their own (`02:fe:...`, `10.9.12.0/24`, `10.9.15.0/24`), a new key at each run, and remove their interfaces at the end, also when they are
interrupted by Ctrl-C.  They refuse to start when a station is connected to the radio, unless you add `--force`.

They never raise the transmit power: the row that sets it only asks for 20 dBm and 5 dBm.

## License

GPL-2.0, as the driver: see [LICENSE](LICENSE).
