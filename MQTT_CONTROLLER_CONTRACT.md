# RaspTank / robot MQTT controller topic contract

Virtual controllers with `transport: mqtt` publish state and accept actions over MQTT.
The ANX sidecar overlay (`robot_control/anx-robot/`) also accepts drive commands on `{prefix}/cmd`.

Default topic prefix: `rasptank` (`ANX_TOPIC_PREFIX`).

## Topics

| Direction | Topic | Payload |
|-----------|--------|---------|
| Clients → sidecar | `{prefix}/cmd` | JSON `{ "action": "<name>", "value"?: any, "steps"?: [...] }` |
| Clients → sidecar | `{prefix}/controller/{vcId}` | `ControllerStateMessage` JSON (axes, buttons, timestamp). Deduplicated / rate-limited ~30 Hz. |
| Asset-node → sidecar | `{prefix}/node_heartbeat` | Any payload; refreshes node-liveness for the overlay deadman. |
| Sidecar → bus | `{prefix}/telemetry` | Full robot telemetry ~1 Hz (battery, range mm, speed, distance, lines, host). |
| Sidecar → bus | `{prefix}/telemetry_fast` | Range-only JSON `{"ultrasonic_mm","distance_mm"}` ~20 Hz (for node guards). |
| Sidecar → bus | `{prefix}/availability` | `online` / `offline` (retained). |
| Clients → asset (optional) | mapped action `mqtt.topic` | action `mqtt.payload` (string or JSON) on button press |

## Command actions (`{prefix}/cmd`)

| action | value / steps | Notes |
|--------|----------------|-------|
| `forward` / `backward` / `left` / `right` | — | Continuous RC drive (vendor `move`). |
| `DS` / `TS` | — | Stop drive / stop turn. |
| `wsB` | PWM 0–100 | Speed setting for subsequent drive. |
| `turn_left_90` / `turn_right_90` | — | Timed counter-rotate; cancels any active timed motion. |
| `drive_cm` | centimetres (number) | Timed open-loop straight drive; negative = backward. |
| `drive_sequence` | `steps`: ordered `{action,value?}[]` | Default: 100 cm → right 90° → 200 cm → left 90°. |
| `stop` / `allStop` | — | Idempotent full stop (cancels timed motion). |
| `police` / `police_off` | — | Vendor WS2812 police / breath via overlay (no vendor server copy). |
| Arm / camera / switch | as before | `armUp`, `grab`, `Switch_1_on`, … |

While a timed motion runs, the overlay polls ultrasonic ~20 Hz. If range `<` obstacle threshold (default **100 mm**, `ANX_OBSTACLE_STOP_MM`), motors stop and local `speed_mps` is set to 0.

## Telemetry fields (selected)

| Field | Meaning |
|-------|---------|
| `battery_voltage_v` / `battery_percent` | ADS7830 ch0 (`raw/65535*8.4`, 6.0–8.4 V → %). |
| `ultrasonic_mm` / `distance_mm` | Front ultrasonic (GPIO 23/24), millimetres. |
| `ultrasonic_distance_cm` | Same range in cm (legacy). |
| `speed_mps` / `distance_m` | Open-loop PWM odometry. |
| `odometry_source` | Always `open_loop_pwm`. |
| `line_left` / `line_middle` / `line_right` | IR line sensors (GPIO 22 / 27 / 17). |

Overlay odometry defaults (not vendor): `wheelDiameterM=0.045`, `trackWidthM=0.12`, `speedAtFullPwmMps=0.35`. Env: `ANX_WHEEL_DIAMETER_M`, `ANX_TRACK_WIDTH_M`, `ANX_SPEED_AT_FULL_PWM_MPS`.

## Deadman / node heartbeat

- Legacy quiet-MQTT deadman (`ANX_DEADMAN_MS`, default 500) does **not** cut an active timed `drive_cm` / turn / sequence.
- Prefer asset-node heartbeats on `{prefix}/node_heartbeat` (or `anx_bridge.poke_node_heartbeat()`). While heartbeats are fresh (`ANX_NODE_HEARTBEAT_MS`, default 2000), the overlay deadman does not stop motion — the **node owns session timers**.
- If heartbeats were seen and then stop, the overlay failsafe stops motion.
- If the sidecar never sees node heartbeats, only the gated quiet-MQTT deadman applies.

## ControllerStateMessage (shape)

```json
{
  "virtualControllerId": "xbox-mqtt",
  "seq": 7,
  "axes": { "0": -0.4, "1": -0.9 },
  "buttons": { "0": true, "5": false }
}
```

Axis and button keys are the **numeric ids from the asset node's
`controller_mappings.virtualControllers`** (what the portal emits as
`controller.axis.N` / `controller.btn.N`). The overlay also accepts the legacy
`lx`/`ly`/`rx`/`ry`/`rt`/`lt` names and raw `ABS_*`/`BTN_*` ids.

Numeric ids map onto the Xbox layout:

| Axis id | evdev | Meaning (rasptank-mqtt blueprint) |
|---|---|---|
| `0` | `ABS_X` | turn (left stick X) |
| `1` | `ABS_Y` | forward/backward (left stick Y) |
| `2` | `ABS_RX` | camera pan (right stick X) |
| `3` | `ABS_RY` | camera tilt (right stick Y) |

| Button id | evdev | Meaning (rasptank-mqtt blueprint) |
|---|---|---|
| `0` | `BTN_SOUTH` | arm down |
| `3` | `BTN_NORTH` | arm up |
| `4` | `BTN_TL` | release |
| `5` | `BTN_TR` | grab |

The default controller map is `controller_map.anx.json` (matches the blueprint).
Set `ANX_CONTROLLER_MAP` to use `controller_map.xbox.json` (stock Adeept layout)
or a custom map.

**Axis release stops the motion.** The node publishes the whole axis map on
every change, so an axis returning to zero must issue the matching stop
(`DS` for drive, `TS` for turn, `UDstop`/`LRstop`/`armStop`/`handStop`/`GLstop`
for the rest). Without it the vendor `move()` keeps the last command.

## Action aliases

The overlay accepts the Nexus blueprint action ids directly and normalises them:

| Blueprint id | Sidecar action |
|---|---|
| `arm_up` / `arm_down` | `armUp` / `armDown` |
| `release` | `loose` |
| `camera_up` / `camera_down` | `up` / `down` |
| `look_left` / `look_right` | `lookleft` / `lookright` |
| `turn_left` / `turn_right` | `left` / `right` |
| `stop` | `allStop` |

## Presets

- **PIR-01:** default `xbox_uinput` (local uinput); optional `xbox_mqtt`.
- **rasptank-mqtt:** default `xbox_mqtt`; keyboard WASD fallback.

Firmware should subscribe to `{prefix}/controller/{vcId}` and map axes/buttons to motors/servos. Do not require region round-trips on the control path.
