# mwlwifi-radiobench

Tries on a real router what the [mwlwifi](https://github.com/kaloz/mwlwifi) driver announces: every cipher, WPA3, protected management frames, client mode, mesh, power
save, key renewal, each channel width, 16 access points, channel switch...  87 rows at 2.4 GHz and 73 at 5 GHz, each GREEN, RED or SKIP.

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

`./test_radiobench.py` tries the judgement of the bench itself on made-up answers, in one second and without any device: run it after a change.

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

It writes only in `/tmp`, uses addresses of its own (`02:fe:...`, `10.9.12.0/24`, `10.9.15.0/24`), a new key at each run, and removes its interfaces at the end, also when it is
interrupted by Ctrl-C.  It refuses to start when a station is connected to the radio, unless you add `--force`.

It never raises the transmit power: the row that sets it only asks for 20 dBm and 5 dBm.

## License

GPL-2.0, as the driver: see [LICENSE](LICENSE).
