"""Put AirPods into Apple's low-latency (Game Mode) buffer on Linux.

Apple's devices tell AirPods how much to buffer over AACP, Apple's private
L2CAP control channel (PSM 0x1001): control command 0x0B with a target in
milliseconds. iPhone Game Mode sends 30; the AirPods then report a ~26-38 ms
playback delay instead of ~150 ms. Pair with PipeWire's Apple AAC-ELD codec
(pipewire-airpods-aac-eld.patch), which sends 10 ms packets.

For each address given, this waits until the AirPods are connected (it never
pages them, so it won't pull them away from an iPhone), opens AACP, and sends
the command on connect and again whenever an audio stream starts.

It also writes $XDG_RUNTIME_DIR/airpods-game-mode.json for the desktop bar:
{"devices": [{"address", "connected", "game_mode", "requested_ms",
"streaming", "codec", "delay_ms"}]}, where delay_ms is the playback delay the
AirPods report (null when unknown).

Usage: airpods-game-mode [--latency MS] ADDRESS...
"""

import argparse
import json
import os
import select
import socket
import subprocess
import sys
import time

AACP_PSM = 0x1001
HANDSHAKE = "00 00 04 00 01 00 02 00 00 00 00 00 00 00 00 00"
SET_FEATURES = "04 00 04 00 4d 00 ff 00 00 00 00 00 00 00"
NOTIFICATIONS = "04 00 04 00 0f 00 ff ff ff ff"


def log(msg):
    print(msg, flush=True)


def busctl(*args):
    try:
        r = subprocess.run(["busctl", "--system", *args],
                           capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout if r.returncode == 0 else ""


def dev_path(addr):
    return "/org/bluez/hci0/dev_" + addr.replace(":", "_")


def is_connected(addr):
    out = busctl("get-property", "org.bluez", dev_path(addr),
                 "org.bluez.Device1", "Connected")
    return out.strip() == "b true"


# A2DP codec ids, and vendor codecs as (vendor id, codec id).
CODECS = {0x00: "SBC", 0x01: "MP3", 0x02: "AAC"}
VENDOR_CODECS = {
    (0x004C, 0x8001): "AAC-ELD (Apple)",
    (0x012D, 0x00AA): "LDAC",
    (0x004F, 0x0001): "aptX",
    (0x00D7, 0x0024): "aptX HD",
}


def transport_prop(path, name):
    out = busctl("get-property", "org.bluez", path,
                 "org.bluez.MediaTransport1", name).split()
    return out[1:] if out else []


def codec_name(path):
    codec = transport_prop(path, "Codec")
    if not codec:
        return None
    cid = int(codec[0])
    if cid != 0xFF:
        return CODECS.get(cid, "Codec %d" % cid)
    conf = [int(b) for b in transport_prop(path, "Configuration")[1:]]
    if len(conf) < 6:
        return "Vendor codec"
    vendor = conf[0] | conf[1] << 8 | conf[2] << 16 | conf[3] << 24
    vcodec = conf[4] | conf[5] << 8
    return VENDOR_CODECS.get((vendor, vcodec), "Vendor codec")


def transport(addr):
    """The AirPods' A2DP transport: (streaming, codec name, delay in ms)."""
    prefix = dev_path(addr) + "/"
    for path in busctl("tree", "--list", "org.bluez").split():
        if not (path.startswith(prefix) and "/fd" in path):
            continue
        state = transport_prop(path, "State")
        delay = transport_prop(path, "Delay")
        delay_ms = int(delay[0]) / 10 if delay else None
        return (state == ['"active"'], codec_name(path), delay_ms)
    return (False, None, None)


class Aacp:
    def __init__(self, addr, latency):
        self.addr = addr
        self.latency = latency
        self.sock = None
        self.was_streaming = False
        self.codec = None
        self.delay_ms = None

    def status(self):
        return {
            "address": self.addr,
            "connected": self.sock is not None,
            "game_mode": self.sock is not None,
            "requested_ms": self.latency,
            "streaming": self.was_streaming,
            "codec": self.codec,
            "delay_ms": self.delay_ms,
        }

    def send(self, hexstr):
        self.sock.send(bytes.fromhex(hexstr))

    def send_latency(self):
        # Step down like iPhone does (150, 60, 30): jumping straight to 30
        # once left the AirPods reporting a 0 ms delay instead of ~32 ms.
        for ms in (60, self.latency) if self.latency < 60 else (self.latency,):
            self.send("04 00 04 00 09 00 0b %02x 00 00 00" % ms)
            time.sleep(1)
        log("%s: requested %d ms buffer" % (self.addr, self.latency))

    def open(self):
        s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET,
                          socket.BTPROTO_L2CAP)
        s.settimeout(5)
        try:
            s.connect((self.addr, AACP_PSM))
        except OSError as e:
            s.close()
            log("%s: AACP connect failed: %s" % (self.addr, e))
            return False
        s.setblocking(False)
        self.sock = s
        self.send(HANDSHAKE)
        time.sleep(0.3)
        self.send(SET_FEATURES)
        self.send(NOTIFICATIONS)
        time.sleep(0.3)
        self.send_latency()
        self.was_streaming = False
        log("%s: AACP open" % self.addr)
        return True

    def close(self):
        if self.sock:
            self.sock.close()
            self.sock = None
            log("%s: AACP closed" % self.addr)

    def drain(self):
        """Read and discard incoming packets; False once the link is gone."""
        try:
            while True:
                if not self.sock.recv(1024):
                    return False
        except BlockingIOError:
            return True
        except OSError:
            return False

    def tick(self):
        if self.sock is None:
            self.codec = self.delay_ms = None
            self.was_streaming = False
            if is_connected(self.addr):
                self.open()
            return
        if not self.drain() or not is_connected(self.addr):
            self.close()
            return
        now, self.codec, self.delay_ms = transport(self.addr)
        if now and not self.was_streaming:
            try:
                self.send_latency()
            except OSError:
                self.close()
                return
        self.was_streaming = now


def status_path():
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    return os.path.join(runtime, "airpods-game-mode.json") if runtime else None


def write_status(path, devices, last):
    """Atomically replace the status file when it changed; returns its text."""
    text = json.dumps({"devices": [d.status() for d in devices]}, sort_keys=True)
    if path is None or text == last:
        return last
    tmp = path + ".tmp"
    try:
        with open(tmp, "w") as f:
            f.write(text + "\n")
        os.replace(tmp, path)
    except OSError as e:
        log("status file not written: %s" % e)
        return last
    return text


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--latency", type=int, default=30)
    p.add_argument("addresses", nargs="+")
    a = p.parse_args()
    if not 1 <= a.latency <= 255:
        sys.exit("--latency must be 1-255 ms")
    devices = [Aacp(addr.upper(), a.latency) for addr in a.addresses]
    path = status_path()
    last = None
    while True:
        for d in devices:
            d.tick()
        last = write_status(path, devices, last)
        socks = [d.sock for d in devices if d.sock]
        if socks:
            select.select(socks, [], [], 2)
        else:
            time.sleep(3)


if __name__ == "__main__":
    main()
