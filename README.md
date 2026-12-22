# pipewire-airpods-aac-eld

A PipeWire patch that gives AirPods Apple's own Bluetooth music codec on
Linux: AAC-ELD at 48 kHz stereo, sent in 10 ms packets like iOS Game Mode.
A small companion service sends the AirPods Apple's Game Mode command, which
shrinks their playback buffer from about 150 ms to about 30 ms.

Experimental. Tested only with AirPods Max 2 (A3454) and AirPods Pro 2
(A2698, Lightning case) on
PipeWire 1.6.12, NixOS unstable.

## What you get

| | Stock PipeWire (AAC) | With this patch and the service |
|---|---|---|
| Codec | AAC | Apple AAC-ELD, 48 kHz stereo, up to 256 kbps |
| Audio per packet | ~21 ms | 10 ms (1 frame, as iOS Game Mode) |
| Buffer the AirPods report | ~150 ms | 28-35 ms on AirPods Pro 2, 34-57 ms on AirPods Max 2 |

The buffer is the playback delay the AirPods themselves report over
Bluetooth. Total latency to your ears also includes PipeWire's own buffering,
which isn't measured here.

The codec is chosen automatically when the AirPods offer it, ahead of
regular AAC. It shows up as "AAC-ELD (Apple)" (`aac_eld_a`) in pwvucontrol,
and regular AAC stays available as a separate profile.

Only playback. The AirPods' mic still needs either the headset profile
(mono call quality) or [Pods](https://github.com/superultrainc/pods), whose
64 kHz AACP mic works alongside this codec.

## Install

### NixOS (flake)

```nix
# flake.nix
inputs.airpods-aac-eld.url = "github:mattchue/pipewire-airpods-aac-eld";

# in your NixOS modules
imports = [ inputs.airpods-aac-eld.nixosModules.default ];
services.airpods-aac-eld = {
  enable = true;
  gameMode.addresses = [ "AA:BB:CC:DD:EE:FF" ];  # your AirPods
};
```

This sets `services.pipewire.package` to a patched PipeWire and points
WirePlumber at it. Only PipeWire itself is rebuilt, not everything that links
against it. If you already patch PipeWire, pass yours as
`services.airpods-aac-eld.basePackage` and the codec is added on top.

### Other distributions

Apply `pipewire-airpods-aac-eld.patch` to PipeWire 1.6.x (`patch -p1`) and
build it with fdk-aac support (the same library regular AAC needs). Then run
the service as your user:

```bash
python3 airpods-game-mode.py AA:BB:CC:DD:EE:FF
```

It needs only Python 3, `busctl` and `pactl`. It never connects to the AirPods
itself, so it won't pull them away from an iPhone: it waits until they're
connected and playing, then switches them and checks that the buffer moved.
It also writes `$XDG_RUNTIME_DIR/airpods-game-mode.json` with the codec and
the reported buffer, for status bars.

## Settings

Frames per packet, 1 (default, lowest latency) to 3 (as iOS sends music,
fewer packets, more robust at a distance), as a WirePlumber device rule:

```
monitor.bluez.rules = [
  {
    matches = [ { device.name = "bluez_card.AA_BB_CC_DD_EE_FF" } ]
    actions = { update-props = { bluez5.a2dp.aac_eld_a.frames = 3 } }
  }
]
```

## Game Mode on and off

AirPods in `gameMode.addresses` go into Game Mode whenever they connect. Ones
in `gameMode.onDemand` stay normal until you switch them, while audio plays:

```bash
airpods-game-mode set AA:BB:CC:DD:EE:FF on
```

**Always switch back rather than just stopping the service.** AirPods Max 2
keep a low buffer for every codec, across reconnects and re-pairing, until they
are told 150 again. Earlier versions of this service never did that. If yours
are stuck (warbling, a low reported buffer), run this version with them in
`onDemand` and play something, or factory reset them.

**If another app holds the AirPods' control session,** a second one can silence
its microphone (seen with Pods on AirPods Max 2). Set `gameMode.command` so that
app sends the request instead. Pods needs a small patch for this, which isn't
upstream.

## How it works

- **The codec** is Apple's vendor A2DP codec (vendor `0x004C`, codec
  `0x8001`): AAC-ELD with 480-sample (10 ms) frames, SBR off, constant
  bitrate. Each frame travels behind a 4-byte header holding a 12-bit
  sequence number and the frame length.
- **Timestamps count samples.** iOS's RTP timestamps count milliseconds, but
  AirPods Pro 2 stop playing after about 3 seconds when Linux does the same.
  Counting samples (+480 per frame) plays steadily.
- **No fragmentation.** The bitrate is capped so a full packet fits the
  Bluetooth link's MTU, and a packet is sent early if the next frame might
  not fit.
- **Game Mode** is not a separate codec. Captures from an iPhone show the
  same codec sent one frame per packet, plus an AACP control command
  (`0x0B`) with a buffer target in milliseconds, stepped 150, 60, 30. The
  service sends 60, then 30.

## Credits

- [wasdwasd0105](https://github.com/wasdwasd0105) documented the codec
  format and first streamed it to AirPods from non-Apple devices
  ([aac-eld-apple.md](https://github.com/wasdwasd0105/PicoW-usb2bt-audio/blob/main/aac-eld-apple.md)).
- [LibrePods](https://github.com/librepods-org/librepods) for the AACP
  protocol, and [issue #545](https://github.com/librepods-org/librepods/issues/545)
  for the discussion.
- Pauli Virtanen's draft PipeWire merge request
  [!2808](https://gitlab.freedesktop.org/pipewire/pipewire/-/merge_requests/2808)
  implements the same codec independently, including a decoder. This patch
  takes its name, `aac_eld_a`, from that draft so the two stay compatible,
  but shares no code with it. If !2808 is merged, use that instead; the
  Game Mode service works with either.

AirPods and iPhone are trademarks of Apple Inc. This project is not
affiliated with or endorsed by Apple.

## License

MIT, like PipeWire. See [LICENSE](LICENSE).
