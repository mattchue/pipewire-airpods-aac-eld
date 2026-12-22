"""Put AirPods into Apple's low-latency (Game Mode) buffer on Linux.

Apple's devices tell AirPods how much to buffer over AACP, Apple's private
L2CAP control channel (PSM 0x1001): control command 0x0B with a target in
milliseconds. iPhone Game Mode sends 30; the AirPods then report a ~26-38 ms
playback delay instead of ~150 ms. Pair with PipeWire's Apple AAC-ELD codec
(pipewire-airpods-aac-eld.patch), which sends 10 ms packets.

For each address given, this waits until the AirPods are connected (it never
pages them, so it won't pull them away from an iPhone). Game Mode is then on
for ADDRESS and off for --on-demand ADDRESS until switched:

    airpods-game-mode set ADDRESS on|off

Switching copies iPhone: the request goes out at the moment the audio stream
pauses, 60 then 30 on the way in, 150 on the way out. The AirPods only report
their buffer when a request arrives, and report the old value, so each switch
asks again to check and retries. Going back to 150 matters: AirPods Max 2 keep
a low buffer for every codec, across reconnects, until they are told 150.

The command needs a full AACP session. By default this opens its own, which on
AirPods Max 2 silences the microphone of an app that already holds one (Pods).
With --command, that app sends it instead, e.g.
--command "pods set audio_latency {ms}".

It also writes $XDG_RUNTIME_DIR/airpods-game-mode.json for the desktop bar:
{"devices": [{"address", "connected", "game_mode", "requested_ms",
"switching", "streaming", "codec", "delay_ms"}]}, where delay_ms is the playback delay the
AirPods report (null when unknown).

Usage: airpods-game-mode [--latency 30|60] [--command CMD]
                         [--on-demand ADDRESS]... [ADDRESS...]
"""

import argparse
import json
import os
import shlex
import socket
import subprocess
import sys
import time

AACP_PSM = 0x1001
NORMAL_MS = 150
HANDSHAKE = (
    ("00 00 04 00 01 00 02 00 00 00 00 00 00 00 00 00", 0.5),
    ("04 00 04 00 4d 00 ff 00 00 00 00 00 00 00", 0.2),
    ("04 00 04 00 0f 00 ff ff ff ff", 1.0),
)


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


def runtime_file(name):
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    return os.path.join(runtime, name) if runtime else None


def read_requests():
    """Game Mode choices made with `set`, as {address: bool}."""
    try:
        with open(runtime_file("airpods-game-mode.request") or "") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


class Session:
    """Sends latency requests, over its own AACP session or a command."""

    def __init__(self, addr, command):
        self.addr = addr
        self.command = command
        self.sock = None

    def __enter__(self):
        if self.command is None:
            self.sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET,
                                      socket.BTPROTO_L2CAP)
            try:
                self.sock.settimeout(5)
                self.sock.connect((self.addr, AACP_PSM))
                for packet, wait in HANDSHAKE:
                    self.sock.send(bytes.fromhex(packet))
                    time.sleep(wait)
            except OSError:
                self.sock.close()
                raise
        return self

    def __exit__(self, *exc):
        if self.sock is not None:
            self.sock.close()

    def send(self, ms):
        if self.sock is not None:
            self.sock.send(bytes.fromhex("04 00 04 00 09 00 0b %02x 00 00 00" % ms))
            return
        argv = [a.replace("{ms}", str(ms)) for a in self.command]
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=5)
        except subprocess.TimeoutExpired as e:
            raise OSError("%s timed out" % argv[0]) from e
        if r.returncode != 0:
            raise OSError((r.stderr or r.stdout).strip() or "%s failed" % argv[0])


class AirPods:
    def __init__(self, addr, latency, default_on, command):
        self.addr = addr
        self.latency = latency
        self.default_on = default_on
        self.command = command
        self.sink = "bluez_output.%s.1" % addr.replace(":", "_")
        self.connected = self.streaming = self.switching = False
        self.game_mode = None  # unknown until checked on this connection
        self.failures = 0
        self.wanted = None
        self.codec = None
        self.delay_ms = None

    def status(self):
        return {
            "address": self.addr,
            "connected": self.connected,
            "game_mode": bool(self.game_mode),
            "requested_ms": self.latency if self.game_mode else NORMAL_MS,
            "switching": self.switching,
            "streaming": self.streaming,
            "codec": self.codec,
            "delay_ms": self.delay_ms,
        }

    def suspend(self, on):
        try:
            return subprocess.Popen(
                ["pactl", "suspend-sink", self.sink, "1" if on else "0"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            return None

    def paused_send(self, session, ms):
        """Request `ms` as the stream pauses, then let it play on."""
        pause = self.suspend(True)
        try:
            session.send(ms)
        finally:
            if pause is not None:
                pause.wait()
            time.sleep(0.3)
            resume = self.suspend(False)
            if resume is not None:
                resume.wait()

    def measure(self, session, ms):
        """Ask for `ms` again so the AirPods report their current buffer."""
        session.send(ms)
        time.sleep(0.4)
        self.streaming, self.codec, self.delay_ms = transport(self.addr)
        return self.delay_ms

    def switch(self, on):
        """Turn Game Mode on or off; True once the AirPods report the change."""
        try:
            with Session(self.addr, self.command) as session:
                self.paused_send(session, 60 if on else NORMAL_MS)
                time.sleep(3)
                if on:
                    delay = self.measure(session, self.latency)
                    ok = delay is not None and delay < 110
                else:
                    self.paused_send(session, NORMAL_MS)
                    time.sleep(0.4)
                    self.streaming, self.codec, self.delay_ms = transport(self.addr)
                    ok = self.delay_ms is not None and self.delay_ms >= 120
        except OSError as e:
            log("%s: latency request failed: %s" % (self.addr, e))
            return False
        log("%s: game mode %s, %s, buffer %s ms" % (
            self.addr, "on" if on else "off", "done" if ok else "no change yet",
            self.delay_ms))
        return ok

    def tick(self, requests, publish):
        if not is_connected(self.addr):
            self.connected = self.streaming = False
            self.game_mode = self.codec = self.delay_ms = None
            self.failures = 0
            return
        if not self.connected:
            # Requests sent while other apps open their session are ignored.
            self.connected = True
            publish()
            time.sleep(4)
        self.streaming, self.codec, self.delay_ms = transport(self.addr)
        if self.delay_ms is None:
            return
        wanted = bool(requests.get(self.addr, self.default_on))
        if wanted != self.wanted:
            self.wanted, self.failures = wanted, 0
        if self.game_mode is None and not wanted and self.delay_ms >= 120:
            self.game_mode = False
        # Both directions need a playing stream to take hold.
        if wanted == self.game_mode or not self.streaming or self.failures >= 5:
            return
        self.switching = True
        publish()
        if self.switch(wanted):
            self.game_mode, self.failures = wanted, 0
        else:
            self.failures += 1
        self.switching = False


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


def set_mode(addr, mode):
    path = runtime_file("airpods-game-mode.request")
    if path is None:
        sys.exit("XDG_RUNTIME_DIR is not set")
    requests = read_requests()
    requests[addr.upper()] = mode == "on"
    with open(path + ".tmp", "w") as f:
        json.dump(requests, f)
    os.replace(path + ".tmp", path)


def main():
    if sys.argv[1:2] == ["set"]:
        if len(sys.argv) != 4 or sys.argv[3] not in ("on", "off"):
            sys.exit("usage: airpods-game-mode set ADDRESS on|off")
        set_mode(sys.argv[2], sys.argv[3])
        return
    p = argparse.ArgumentParser()
    p.add_argument("--latency", type=int, choices=(30, 60), default=30)
    p.add_argument("--command", type=shlex.split)
    p.add_argument("--on-demand", action="append", default=[], metavar="ADDRESS")
    p.add_argument("addresses", nargs="*")
    a = p.parse_args()
    chosen = [(x, True) for x in a.addresses] + [(x, False) for x in a.on_demand]
    if not chosen:
        p.error("no addresses given")
    devices = [AirPods(x.upper(), a.latency, on, a.command) for x, on in chosen]
    path = runtime_file("airpods-game-mode.json")
    last = None

    def publish():
        nonlocal last
        last = write_status(path, devices, last)

    while True:
        requests = read_requests()
        for d in devices:
            d.tick(requests, publish)
        publish()
        time.sleep(1)


if __name__ == "__main__":
    main()
