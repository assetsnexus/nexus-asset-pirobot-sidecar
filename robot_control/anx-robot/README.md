# ANX RaspTank sidecar

The Python sidecar for the Adeept RaspTank demo asset. It runs the vendor Flask
UI, the MQTT bridge, the hardware overlay (motors, servos, sensors, WS2812
status lights) and — in the planned voice module — the wake/VAD/STT/TTS
pipeline.

The sidecar is the **privileged** part of the demo: it owns `/dev/spidev*`,
GPIO and the camera. The unprivileged asset node owns metrics, camera/mic
access accounting and the edge-AI live runtime. The sidecar consumes state
metrics and renders them locally; it never writes RGB into the blueprint.

## Layout

```
anx-robot/
  anx_web_entry.py        Flask overlay + vendor UI + bridge start
  anx_bridge/
    bridge.py             start/stop, control-socket count, telemetry loop
    hardware.py           motors, servos, sensors, WS2812 executor
    idle_police.py        StatusLightsController (red=disconnected, blue=connected)
    command_router.py     one command path for WebSocket / MQTT / USB
    config.py             env configuration
    metric_slots.py       generic metric slots + vendor action bindings
    telemetry.py          telemetry payload shape
    mqtt_bridge.py        MQTT subscribe/publish
    ...                   motion, odometry, sensors, servos, power
  tests/                  pytest suite
  anx-robot.service       systemd unit (runs as root)
  requirements-bridge.txt
```

Planned (see the LED plan): `anx_bridge/led/` (palette, patterns, state
machine, mapping, renderer), `anx_bridge/metrics_consumer.py`, and
`anx_bridge/voice/` (wake, VAD, STT, TTS, pipeline).

## Running

```sh
# bridge only (no vendor UI)
ANX_BRIDGE_ENABLED=true \
ANX_ASSET_ID=local \
MQTT_BROKER=mqtts://127.0.0.1:8883 \
python3 anx_web_entry.py
```

Key env vars:

| Var | Default | Meaning |
|---|---|---|
| `ANX_BRIDGE_ENABLED` | `false` | start the MQTT bridge |
| `ANX_ASSET_ID` | `local` | asset id used in the topic prefix |
| `ANX_TOPIC_PREFIX` | `anx/asset/<id>` | MQTT topic prefix |
| `ANX_CONTROL_SOURCE` | `auto` | `auto` / `usb` / `mqtt` |
| `ANX_DEADMAN_MS` | `500` | command silence before stop |
| `ANX_IDLE_POLICE` | `true` | enable the status-light controller |
| `ANX_IDLE_POLICE_MS` | `3000` | manual light override decay |
| `MQTT_BROKER` / `MQTT_CA_FILE` | — | broker URL and CA |

## Security / login

The vendor UI (f5fe667) has no login gate and its control WebSocket sends a
hardcoded `admin:123456`, so anyone on the intranet could drive the robot. The
overlay fixes that:

- The Flask UI is behind a session login at `/login` (username `admin`, password
  `ROBOT_CONTROL_PASSWORD`). Every path except `/health`, `/login` and `/logout`
  requires the signed session cookie; `/anx/*` and `/video_feed` return `401`
  instead of redirecting.
- The control WebSocket (`:8888`) authenticates with the same session cookie
  (browsers) or `admin:<ROBOT_CONTROL_PASSWORD>` (CLI clients). The UI's
  hardcoded first message is ignored.
- `prepare.sh` / `up.sh` generate a random `ROBOT_CONTROL_PASSWORD` when it is
  empty or still the legacy default (`123456` / `change-me`).

`FLASK_SECRET_KEY` optionally pins the session signing key; otherwise it is
DERIVED from `ROBOT_CONTROL_PASSWORD` (changing the password invalidates old
sessions).

## Calibration action

The UI's **Actions** panel has a **Calibration position** button. It drives all
five servos to the OEM calibration pose (90°, `ANX_SERVO_CALIB_DEG` overrides)
and holds torque. Use it only **before the arm is assembled** — the shoulder
calibration angle is past its mechanical stop. Normal operation keeps the
overlay's safe shoulder window (0–35°).

## LED status mapping

The WS2812 modules are driven through the vendor `Adeept_SPI_LedPixel` class
(SPI0, 16-pixel frame buffer, GRB order). The sidecar owns the colour/pattern
table; the blueprint only declares the state metrics.

### Hardware facts (verify on the bench)

- **16 addressable** pixels in the frame buffer; **12 visible** on the kit
  (2 modules per side × 3 visible LEDs × 2 sides). The vendor's own test uses
  `set_led_count(12)`, which supports the 12-visible reading.
- The two module strings are addressed as **one SPI chain of 16** by the
  current code. Confirm with a pixel-0 + pixel-8 test.
- `set_ledpixel(i, r, g, b)` buffers; `show()` flushes the whole frame.
  `(0, 255, 0)` is green. GRB is handled by `set_led_type`.
- Do **not** call `set_led_brightness()` at runtime: it repaints every pixel
  with pixel 0's colour. Scale RGB per pixel instead.
- `setSomeColor()` calls `show()` per pixel; for a frame, set all pixels then
  call `show()` once.
- LED port 3 (`switch.py`, GPIO 11) is SPI0 SCLK; do not drive it while the
  strip is active unless the bench test proves they are independent.

### Pixel zones

Default hypothesis (fill in from the bench probe):

```
left_inner  = [0, 1, 2]      left_outer  = [4, 5, 6]
right_inner = [8, 9, 10]     right_outer = [12, 13, 14]
hidden      = [3, 7, 11, 15]
```

### State → (colour, pattern)

Two palettes share the same state keys. `ANX_LED_PALETTE=restrained` (default)
is the "not a disco" variant; `wide` is the expressive one.

| State | Restrained | Wide |
|---|---|---|
| `boot` | dim white, 1 s fade | white → blue fade |
| `offline` | dim red, 2 s on / 2 s off | red 2-pixel chase |
| `online_idle` | off / very dim blue | deep blue breathe 4 s |
| `control_connected` | dim blue solid 25 % | cyan solid + breathe |
| `agent_driving` | dim teal breathe 3 s | violet comet chase |
| `agent_thinking` | dim violet breathe 3 s | violet breathe 2 s |
| `agent_tool_call` | dim white single 150 ms | white/violet double flash |
| `stt_listening` | dim green solid 20 % | green chase 1 s |
| `stt_transcribing` | dim green 1 s on / 1 s off | green/white alternate |
| `agent_input` | dim violet breathe 3 s | violet breathe 2 s |
| `response_ready` | dim white single 300 ms | white single pulse |
| `speaking` | dim green gentle breathe | green/cyan audio pulse |
| `camera_access` | one outer pixel 15 % | one outer pixel solid |
| `mic_access` | one inner pixel 15 % | one inner pixel solid |
| `alert_warn` | amber slow pulse 2 s | amber pulse 1 s |
| `alert_critical` | red pulse 1 s | red fast pulse 300 ms |
| `fault` | red solid 40 % | red solid + double blink |
| `estop` | red solid 60 % | red solid |
| `manual_override` | as commanded | vendor police/breath |

`camera_access` and `mic_access` are **overlays** on dedicated pixels, not
priority states, so a camera or mic in use is visible without fighting the
main pattern.

### Priority

`estop` → `fault` → `alert_critical` → `alert_warn` → `manual_override` →
`offline` → `agent_driving` → `control_connected` → `speaking` →
`response_ready` → `agent_tool_call` → `agent_thinking` / `agent_input` →
`stt_transcribing` → `stt_listening` → `online_idle` → `boot`.

## Colour / indicator standards

The palette can be aligned with published indicator conventions. None of these
mandate a specific LED on a hobby robot, but they give a defensible colour
vocabulary and flash limits.

| Standard | What it gives us |
|---|---|
| IEC 60073 | Colour meanings (red = danger/fault, yellow = warning, green = normal, blue = mandatory, white = neutral), steady vs flashing |
| IEC 61310-1 | Machinery visual/acoustic/tactile signals |
| IEC 60204-1 / NFPA 79 | Machinery indicator-light colours and flashing |
| ISO 3864-1 / ISO 7010 | Safety colours and signs |
| ISA-18.2 / IEC 62682 | Alarm priority colours, no colour-only, grey/white = unknown |
| ISO 2575 | Automotive telltales (red/amber/green/blue) |
| MIL-STD-1472 | Human engineering status colours |
| WCAG 2.1 (1.4.1, 2.3.1, 1.4.11) | Not colour alone; ≤ 3 flashes/s; 3:1 contrast |
| IEEE 1789 | LED flicker (avoid 3–70 Hz) |
| IEC 62471 | Photobiological safety (blue-light hazard) |

Robotics-specific standards (ISO 10218-1/-2, ISO/TS 15066, ISO 3691-4,
ISO 22737, ISO 13850) set the safety context but do not mandate LED colours.
ISO 3691-4 requires a visual/audible warning on AGVs/AMRs; the blue floor
light is industry practice, not a standard. ISO 13850's red-on-yellow applies
to the e-stop actuator, not the lamp.

### Constraints

- Steady = state, flashing = attention/change.
- Restrained patterns ≤ 2 Hz; never 3–70 Hz; never > 3 flashes/s.
- Never colour alone: pair with position (inner/outer), pattern
  (steady/blink/pulse) and brightness.
- Red/green is the most common colour-vision deficiency; use position/pattern
  redundancy.
- ≥ 3:1 contrast against the chassis; dim colours on a dark hull may fail.
- Cap brightness for IEC 62471; full-strip white is the worst case.
- Keep the vendor "police" red/blue strobe as an explicit manual override
  only; it is not a standard status indication.

## Metrics the sidecar consumes

The sidecar polls the asset node's local metrics snapshot
(`GET /metrics/pull?asset_id=…`) and reads:

| Metric | Use |
|---|---|
| `health.fault_bool` / `health.estop_bool` | `fault` / `estop` |
| `health.alert_count{level}` | `alert_warn` / `alert_critical` |
| `host.camera.access{camera}` | `camera_access` overlay |
| `host.microphone.access{mic}` | `mic_access` overlay |
| `edge_ai.live.awake` / `mic_enabled` / `speaker_enabled` / `camera_enabled` | voice/live state |
| `robot.control.agent_active` (optional) | `agent_driving` |

Local inputs (control socket, camera clients, mic/STT pipeline, MQTT command
activity) are read directly and do not need a metric.

## OEM mapping principle

Not every robot has position, multiple pixels or even a colour LED. The
sidecar provides the **state vocabulary and a reference mapping**; the OEM (or
the blueprint author) maps each state to whatever the machine supports:

- a colour LED → colour + pattern;
- a single LED → pattern only (steady / slow blink / fast blink);
- a text display → text + colour;
- no indicator → the state is still available as a metric and in the UI.

The blueprint declares the **state metrics**, never RGB. The mapping table is
documented here and in the portal blueprint editor; the physical
implementation is the OEM's.

## Safety notes

- The LED is informational, not a safety function. The e-stop actuator and
  the safety-rated control chain are separate.
- Do not use the strip as the only indication of a hazardous state.
- Avoid strobing; it is a photosensitive trigger and is not a standard status
  indication.
- Cap brightness; full white on 16 pixels can brown out the 2S pack.

## Tests

```sh
python3 -m pytest tests/ -q
```

The status-light tests (`test_status_lights_red_disconnected_blue_connected`,
`test_idle_police_turns_on_after_quiet`) must keep passing through the
refactor: `red` maps to `offline`, `blue` to `control_connected`.
