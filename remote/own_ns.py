#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""own_ns.py PHY CMD... - on the router: runs CMD in a network namespace of its own that holds the radio PHY, so that its traffic to the router goes over the air
instead of the loopback.  In there sysfs no longer shows the radio, so iw does not know its name: PHY_INDEX has its number.  The radio comes back by itself when CMD ends."""
import os
import subprocess
import sys

p = os.getpid()
os.environ['PHY_INDEX'] = open(f'/sys/class/ieee80211/{sys.argv[1]}/index').read().strip()
r, w = os.pipe()
if os.fork() == 0:                                      # still in the namespace of the router: gives the radio away
    os.read(r, 1)
    sys.exit(subprocess.run(['iw', 'phy', sys.argv[1], 'set', 'netns', str(p)], check=False).returncode)
os.unshare(os.CLONE_NEWNET)
os.write(w, b'x')
if os.wait()[1]:
    sys.exit(f'{sys.argv[1]} did not move')
os.execvp(sys.argv[2], sys.argv[2:])
