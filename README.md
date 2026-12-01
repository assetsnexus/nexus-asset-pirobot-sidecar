# ANX RaspTank robot sidecar

OEM control + camera UI that **joins** [`asset-node-ipc-docker`](../asset-node-ipc-docker/) — same Docker network (`anx-assets-ipc-network`), same Mosquitto (`oem` profile), same env names (`MQTT_BROKER`, `MQTT_USER`, `MQTT_PASSWORD`, `MQTT_CA_FILE`). This tree is not a second asset-node stack and does **not** run its own broker.

Controller topic contract: [MQTT_CONTROLLER_CONTRACT.md](./MQTT_CONTROLLER_CONTRACT.md).

Vendor sources are the git submodule `robot_control/adeept_rasptank2`, pinned to public commit `f5fe667` (`Add files via upload` on [adeept/adeept_rasptank2](https://github.com/adeept/adeept_rasptank2)). `origin` stays that GitHub repo. Do not record unpublished local commits as the pin (Pi hosts cannot fetch them), do not move the pin to local commit `50860d1`, and do not push ANX commits to Adeept. ANX behaviour is the overlay under `robot_control/anx-robot/`:

- `anx_web_entry.py` — `/health` + starts the MQTT bridge
- `anx_bridge/` — MQTT subscribe/publish + USB/MQTT controller mapping

## Standalone

Run the overlay on its own. Leave the vendor submodule `robot_control/adeept_rasptank2` at the public Adeept pin. `robot_control/anx-robot/` extends that tree with MQTT and a USB game controller; it loads vendor `app.py` and does not patch vendor files.

```bash
# Vendor pin. Skip when robot_control/adeept_rasptank2 is already checked out.
git clone https://github.com/adeept/adeept_rasptank2.git robot_control/adeept_rasptank2
git -C robot_control/adeept_rasptank2 checkout f5fe667

cp .env.example .env
# ANX_BRIDGE_ENABLED=true
# ANX_CONTROL_SOURCE=auto   # USB gamepad when plugged in, otherwise MQTT
# MQTT_BROKER=mqtt://127.0.0.1:1883
# ANX_MQTT_INSECURE=true    # local plaintext broker only

pip install -r robot_control/anx-robot/requirements-bridge.txt
python robot_control/anx-robot/anx_web_entry.py
```

A USB gamepad uses the Xbox map in `robot_control/anx-robot/anx_bridge/controller_map.xbox.json` (`evdev`, `/dev/input`). MQTT clients publish on `{ANX_TOPIC_PREFIX}/controller/+` — see [MQTT_CONTROLLER_CONTRACT.md](./MQTT_CONTROLLER_CONTRACT.md). Check `https://127.0.0.1:5000/health` (`curl -sk`).

Joining the ANX IPC Mosquitto stack is below.

## Ship (after the edge node)

The edge node must already be up (`./up.sh` in the sibling checkout `nexus-asset-example-docker-dev`). This sidecar finds that tree by `data/mqtt/certs/ca.crt`, joins its Docker network, and uses Mosquitto user `anx`. No env edits. This command builds the image on the Pi. No Docker registry.

```bash
git clone --recurse-submodules https://github.com/assetsnexus/nexus-asset-pirobot-sidecar.git
cd nexus-asset-pirobot-sidecar
./up.sh
curl -sk https://127.0.0.1:5000/health
```

`./up.sh` copies the MQTT password from the edge node, turns the bridge on, and runs `docker compose up -d --build`. Then pair the edge node with any one of the four methods in the IPC README (manual ZIP, USB, Bluetooth, pairing link).

Web UI: `https://<pi>:5000` (self-signed cert from `./up.sh` → `data/certs/`). Control uses `wss://<pi>:8888`. Stock Adeept WS login is `admin` / `123456`. Set `ANX_ROBOT_TLS=false` to fall back to plain HTTP/WS.

Until the browser trusts the cert (click through the warning once, or import `data/certs/robot.crt`), clients abort the handshake with `CERTIFICATE_UNKNOWN` — gunicorn rate-limits that noise. Always use `curl -sk` for probes.

Control WSS uses **port 8888**, which Chrome treats separately from the UI on **:5000**. If `wss://<pi>:8888` is denied, the UI shows a closable dialog with **Open cert page** → `https://<pi>:8888/` (accept the warning there, then reload the UI).

## How the MQTT bridge starts

1. Process entry is `robot_control/anx-robot/anx_web_entry.py` (Docker `CMD` / systemd `ExecStart`).
2. It loads vendor `app.py` without modifying it, then calls `anx_bridge.start_bridge()` when `ANX_BRIDGE_ENABLED` is true/1/yes.
3. Config reads **ipc** names first: `MQTT_BROKER`, `MQTT_USER`, `MQTT_PASSWORD`, `MQTT_CA_FILE` (aliases `ANX_MQTT_*` still work).
4. Subscribes to `{ANX_TOPIC_PREFIX}/cmd`, `{ANX_TOPIC_PREFIX}/controller/+`, and `{prefix}/node_heartbeat`; publishes `{prefix}/telemetry` (~1 Hz), `{prefix}/telemetry_fast` (range ~20 Hz), and `{prefix}/availability`.
5. Hardware commands go through an overlay executor that imports vendor `move` / `switch` / `RPIservo` / `robotLight` when present; without GPIO the bridge still MQTT-connects and logs actions. Timed motions (`drive_cm`, `turn_*_90`, `drive_sequence`) and open-loop odometry live only in `anx-robot/` (vendor tree untouched).

## Image

`docker compose up` builds `anx-robot-sidecar:local` from the `Dockerfile` in this directory (vendor web + `anx-robot/` overlay). Nothing is pulled from a registry. The image includes Adafruit Blinka (`board`), the PCA9685 motor driver, gpiozero, and `liblgpio1`. `./up.sh` passes the host `/dev/gpiochip*` and `/dev/i2c-*` nodes into the container. Privileged mode alone does not create those nodes.

Optional Edge AI on the same IPC host uses the ipc example only (`./prepare.sh --with-inference` there).

## Env alignment with ipc-docker

| Variable | Role |
|----------|------|
| `MQTT_BROKER` | Default `mqtts://127.0.0.1:28883` (host network → ipc-published Mosquitto TLS port) |
| `MQTT_TLS_PORT` | Host port ipc publishes for Mosquitto TLS (default `28883`) |
| `MQTT_USER` / `MQTT_PASSWORD` | Same as ipc `prepare.sh` Mosquitto user `anx` |
| `MQTT_CA_FILE` | `/certs/ca.crt` (bind from ipc `data/mqtt/certs/ca.crt`) |
| `ANX_BRIDGE_ENABLED` | `true` to start the overlay MQTT bridge |
| `ANX_CONTROL_SOURCE` | `auto` \| `usb` \| `mqtt` |
| `ANX_TOPIC_PREFIX` | Default `rasptank` (blueprint topic prefix) |
| `ANX_DEADMAN_MS` | Quiet-MQTT failsafe (default 500); gated during timed motion; suppressed while node heartbeats are fresh |
| `ANX_ARM_REST_DEG` | Shoulder rest angle (default `90` = Adeept stock mid). The overlay does **not** offset the vendor range/init. |
| `ANX_BOOT_INIT` | `false` (default): boot choreography is **opt-in**. Adeept's import-time `moveInit` is skipped (no boot drive) so servos stay limp until a control session arms them. Set `true` to run wait → blink → move to rest → limp. |
| `ANX_BOOT_INIT_DELAY_S` | Seconds to wait before boot move (default `3`) so a reconnecting UI can claim the socket and cancel init |
| `ANX_BOOT_INIT_SETTLE_S` | Seconds to hold rest pose before limp (default `1.2`) |
| `ANX_CONTROL_INIT_POSE` | `true` (default): when a control session arms, drive servos to the OEM init pose before streaming live values. `false` = arm in place. |
| `ANX_SERVO_SLEW` | `true` (default): rate-limit servo goals (sliders + hold buttons). `false` = snap. |
| `ANX_SERVO_MAX_DEG_S` / `ANX_SERVO_MAX_DEG_S2` | Max angular rate / accel (default `90` °/s, `360` °/s²). Accel `0` = instant velocity toward goal. |
| `ANX_BATT_V_EMPTY` / `ANX_BATT_V_FULL` | Pack voltage span for SoC % (default `6.0` / `8.4`, 2S). Hard Ware chip + 7s sparkline. |
| `ANX_BATT_WARN_PCT` / `ANX_BATT_CRIT_PCT` | Sparkline color thresholds (default `30` / `15`). |
| `ANX_IDLE_POLICE` | `true` (default): status LEDs — **red blink** when the UI control socket has no clients, **blue blink** when connected. Explicit light commands override until idle; disconnected+idle always returns to red. |
| `ANX_IDLE_POLICE_MS` | Quiet time before restoring auto status color (default 3000). |
| `ANX_NODE_HEARTBEAT_MS` | Node-heartbeat freshness window (default 2000); node owns session timers while fresh |
| `ANX_OBSTACLE_STOP_MM` | Local ultrasonic stop threshold during timed motion (default 100) |
| `ANX_WHEEL_DIAMETER_M` / `ANX_TRACK_WIDTH_M` / `ANX_SPEED_AT_FULL_PWM_MPS` | Open-loop odometry defaults `0.045` / `0.12` / `0.35` |
| `IPC_DOCKER_NETWORK` | Unused with host networking (kept for older checkouts) |

### Physical control state (arm / release)

Servos are **limp at process boot** (no import-time drive). A **control session** arms them:

- **Python UI** — every streaming/live session on the control WebSocket is a remote-control session. On connect the sidecar arms the servos and drives them to the OEM init pose, then streams live slider values; on disconnect it releases (limp) and stops drive.
- **Nexus** — a remote-control session reaches the sidecar as MQTT actions; the first real (non-stop) action arms the same way. `control_powered` in telemetry reflects this state (true = physical control, false = live-only metrics/camera).
- **Safety** — a latched servo-stall error releases the servos and blocks re-arming until reset.

Endpoints: `GET /anx/control` → `{powered, error}`; `POST /anx/control {armed: true|false}` to arm/release. The **Actions** panel in the UI exposes the same toggle plus the latched error and a Reset.

The sidecar uses Docker **`network_mode: host`** so `https://<pi-lan-ip>:5000` works over LAN/VPN. Docker’s published-port proxy accepts TCP to the LAN IP but often never answers the TLS ClientHello (hang until timeout). Self-signed cert: always `curl -sk https://…`.

## TLS / self-signed certificates

The UI (`:5000`) and control WebSocket (`:8888`) use a **self-signed** certificate
generated by `./up.sh` into `data/certs/robot.{crt,key}`. This is the default and
is fine for a lab/intranet deployment:

- Browsers reject the cert until you accept the warning **once** (the UI's
  `wss_cert_dialog.js` guides the WS port; `curl -sk` for scripts).
- The node's `region-registration.yaml` ships `ignoreSslErrors: true` so the
  edge accepts the region's self-signed cert out of the box.

**Production:** replace the self-signed cert with one signed by a trusted CA —
set `ANX_ROBOT_TLS_CERT` / `ANX_ROBOT_TLS_KEY` to that cert/key, or terminate
TLS at a proxy and set `ANX_ROBOT_TLS=false` (plain HTTP/WS on the loopback).
Do not ship the self-signed cert to real users.

`./up.sh` keeps the existing cert across deploys (it only regenerates when the
cert is missing, expired, or no longer covers the current host/IPs). Force a
fresh cert with `ROBOT_TLS_FORCE=1 ./up.sh`.

## Healthcheck

TLS is on by default. Probe with:

```bash
curl -sk https://127.0.0.1:5000/health
```

(`-k` skips the self-signed cert warning.) Compose uses the same HTTPS URL. Response is unauthenticated JSON `{ ok: true, tls, control_ws, ... }` from `robot_control/anx-robot/anx_web_entry.py` — not vendor `app.py`. The image installs Raspberry Pi `python3-opencv` / `python3-picamera2` / `python3-libcamera` so Adeept `app.py` can import; if that still fails, the overlay serves `web/dist` static UI so `/` is not a blank 404. `./up.sh` maps `/dev/video*` `/dev/media*` `/dev/dma_heap*` and mounts `/run/udev` so Picamera2 can see the CSI camera; without those, libcamera's camera list is empty and the overlay serves a placeholder `/video_feed` instead of crashing the camera thread.

## Native (non-Docker) on the Pi

1. Complete the IPC oem steps above (or point MQTT_* at a reachable broker + CA).
2. `./prepare.sh`
3. `pip install -r robot_control/anx-robot/requirements-bridge.txt` (upstream `f5fe667` has no `requirements.txt`)
4. On the Pi, also install the vendor camera/GPIO stack (picamera2, OpenCV, adafruit-circuitpython-pca9685, gpiozero). The overlay still serves `/health` and MQTT if those imports fail.
5. Set `ANX_BRIDGE_ENABLED=true` in `.env` / `web/.env`, then:
   `python robot_control/anx-robot/anx_web_entry.py` or install `robot_control/anx-robot/anx-robot.service`.

## Files

| Path | Role |
|------|------|
| `up.sh` | One command: prepare, build locally, start |
| `docker-compose.yml` | Sidecar service + external ipc network (`pull_policy: build`) |
| `Dockerfile` | Image recipe (vendor web + overlay entry + `anx_bridge`) |
| `prepare.sh` | `.env` + gitignored `web/.env`; never dirties the submodule |
| `.env.example` | Documented defaults (no secrets) |
| `MQTT_CONTROLLER_CONTRACT.md` | Topic / payload contract |
| `robot_control/anx-robot/anx_web_entry.py` | `/health` + bridge start overlay |
| `robot_control/anx-robot/anx_bridge/` | MQTT/USB bridge package |
| `robot_control/anx-robot/requirements-bridge.txt` | `paho-mqtt` (+ optional `evdev`) |
| `robot_control/anx-robot/web.env.example` | Seed for gitignored vendor `web/.env` |
| `robot_control/anx-robot/anx-robot.service` | Optional systemd unit |
| `robot_control/adeept_rasptank2/` | Upstream pin `f5fe667` (public Adeept; leave clean) |
