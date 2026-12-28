# mwlwifi-radiobench

Tries on a real router what the [mwlwifi](https://github.com/kaloz/mwlwifi) driver announces: every cipher, WPA3, protected management frames, client mode, mesh, power
save, key renewal, each channel width, 16 access points, channel switch...  85 rows at 2.4 GHz and 71 at 5 GHz, each GREEN, RED or SKIP.

It complements the KUnit tests of the driver, which need no card.

## What you need

- A router with an 88W8864 or an 88W8964 and OpenWrt, that you can afford to cut: `opkg`/`apk` packages `hostapd` and `wpa-supplicant` in their full version (`wpad-openssl` or
  `wpad-mbedtls`), `iw-full`, `iperf3`, `tcpdump`, `python3`.  **Its Wi-Fi goes down and up during a run.**
- A Linux machine with a Wi-Fi client, reached by a cable: `hostapd`, `wpasupplicant`, `iw`, `iperf3`, `tcpdump`, `python3`.  NetworkManager must leave the interface alone
  (`nmcli device set wlan0 managed no`).
- `ssh` as root to both, with a key.  They can be the machine you run it on: `root@localhost`.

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

## What it does to your router

It writes only in `/tmp`, uses addresses of its own (`02:fe:...`, `10.9.12.0/24`, `10.9.15.0/24`), a new key at each run, and removes its interfaces at the end, also when it is
interrupted by Ctrl-C.  It refuses to start when a station is connected to the radio, unless you add `--force`.

It never raises the transmit power: the row that sets it only asks for 20 dBm and 5 dBm.
