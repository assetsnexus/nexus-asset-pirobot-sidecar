"""Tests for the sidecar UI auth gate, WS session check and servo calibration."""
from __future__ import annotations

import os
import sys

import pytest

_OVERLAY = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, _OVERLAY)


@pytest.fixture(scope="module")
def web_entry():
    """Import anx_web_entry, restoring the CWD it changes at import time."""
    cwd = os.getcwd()
    try:
        import anx_web_entry as we
    finally:
        os.chdir(cwd)
    return we


def _fresh_app():
    from flask import Flask

    return Flask("anx-test")


def test_auth_gate_blocks_ui_and_api(web_entry, monkeypatch):
    monkeypatch.setenv("ROBOT_CONTROL_PASSWORD", "s3cret")
    app = _fresh_app()
    web_entry._install_health(flask_app=app)
    client = app.test_client()

    # Health stays open for the Docker healthcheck.
    assert client.get("/health").status_code == 200

    # UI is redirected to the login page.
    r = client.get("/")
    assert r.status_code == 302
    assert "/login" in r.headers["Location"]

    # API surfaces return 401 instead of redirecting.
    r = client.get("/anx/servos")
    assert r.status_code == 401
    assert r.get_json()["error"] == "auth required"


def test_login_unlocks_the_ui(web_entry, monkeypatch):
    monkeypatch.setenv("ROBOT_CONTROL_PASSWORD", "s3cret")
    app = _fresh_app()
    web_entry._install_health(flask_app=app)
    client = app.test_client()

    assert client.post("/login", data={"username": "admin", "password": "nope"}).status_code == 401
    assert client.get("/anx/servos").status_code == 401

    r = client.post("/login", data={"username": "admin", "password": "s3cret"})
    assert r.status_code == 302
    assert client.get("/anx/servos").status_code == 200


def test_overlay_scripts_are_open_but_apis_are_gated(web_entry, monkeypatch):
    monkeypatch.setenv("ROBOT_CONTROL_PASSWORD", "s3cret")
    app = _fresh_app()
    web_entry._install_health(flask_app=app)
    client = app.test_client()
    # Static overlay scripts are code, not data: they load without a session so
    # the UI keeps its customizations even if the session is stale.
    assert client.get("/anx/arm_sliders.js").status_code == 200
    assert client.get("/anx/actions.js").status_code == 200
    assert client.get("/anx/power_badge.js").status_code == 200
    # Sensitive APIs stay gated.
    assert client.get("/anx/servos").status_code == 401
    assert client.post("/anx/servos/calibrate", json={}).status_code == 401


def test_login_fails_closed_without_password(web_entry, monkeypatch):
    monkeypatch.delenv("ROBOT_CONTROL_PASSWORD", raising=False)
    app = _fresh_app()
    web_entry._install_health(flask_app=app)
    client = app.test_client()
    assert client.post("/login", data={"username": "admin", "password": ""}).status_code == 503


def test_overlay_injection_adds_scripts_to_html(web_entry, monkeypatch):
    monkeypatch.setenv("ROBOT_CONTROL_PASSWORD", "s3cret")
    from flask import Flask

    app = Flask("anx-test")
    web_entry._install_health(flask_app=app)
    web_entry._install_overlay_injection(app)

    @app.route("/")
    def index():
        return "<html><body><div id=app></div></body></html>"

    client = app.test_client()
    client.post("/login", data={"username": "admin", "password": "s3cret"})
    r = client.get("/")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    # The arm sliders, calibration actions and power/latency panels must load
    # even when the on-disk index.html patch did not run.
    assert "/anx/arm_sliders.js" in html
    assert "/anx/actions.js" in html
    assert "/anx/power_badge.js" in html


def test_release_endpoint_is_gated_and_works(web_entry, monkeypatch):
    monkeypatch.setenv("ROBOT_CONTROL_PASSWORD", "s3cret")
    app = _fresh_app()
    web_entry._install_health(flask_app=app)
    client = app.test_client()
    assert client.post("/anx/servos/release", json={}).status_code == 401
    client.post("/login", data={"username": "admin", "password": "s3cret"})
    r = client.post("/anx/servos/release", json={})
    assert r.status_code == 200
    assert r.get_json()["ok"] is True


def test_servo_stall_guard_latches_and_resets():
    from anx_bridge.servo_stall import ServoStallGuard

    g = ServoStallGuard(threshold_a=2.0, hold_s=0.0, cooldown_s=0.0)
    assert not g.observe(1.0, True)
    assert g.observe(3.0, True)  # hold_s=0 -> immediate trip
    assert g.is_latched()
    assert g.error()["code"] == "servo_stall"
    g.reset()
    assert not g.is_latched()


def test_servo_stall_requires_armed():
    from anx_bridge.servo_stall import ServoStallGuard

    g = ServoStallGuard(threshold_a=2.0, hold_s=0.0, cooldown_s=0.0)
    assert not g.observe(3.0, False)  # not armed -> no stall
    assert not g.is_latched()


def test_servos_api_blocks_control_while_stalled(web_entry, monkeypatch):
    monkeypatch.setenv("ROBOT_CONTROL_PASSWORD", "s3cret")
    from anx_bridge.servo_stall import get_stall_guard

    guard = get_stall_guard()
    guard.reset()
    guard.hold_s = 0.0
    guard.cooldown_s = 0.0
    try:
        guard.observe(99.0, True)
        assert guard.is_latched()

        app = _fresh_app()
        web_entry._install_health(flask_app=app)
        client = app.test_client()
        client.post("/login", data={"username": "admin", "password": "s3cret"})

        body = client.get("/anx/servos").get_json()
        assert body["error"]["code"] == "servo_stall"
        # Physical control is blocked until reset.
        assert client.post("/anx/servos", json={"channel": 0, "deg": 10}).status_code == 409
        assert client.post("/anx/servos/reset", json={}).status_code == 200
        assert client.get("/anx/servos").get_json()["error"] is None
    finally:
        guard.reset()


def test_session_cookie_ok(web_entry, monkeypatch):
    monkeypatch.setenv("ROBOT_CONTROL_PASSWORD", "s3cret")
    from flask.sessions import SecureCookieSessionInterface

    app = _fresh_app()
    app.secret_key = web_entry._flask_secret()
    ser = SecureCookieSessionInterface().get_signing_serializer(app)

    good = ser.dumps({"anx_auth": True})
    bad = ser.dumps({"anx_auth": False})
    assert web_entry._session_cookie_ok("session=" + good, ser)
    assert not web_entry._session_cookie_ok("session=" + bad, ser)
    assert not web_entry._session_cookie_ok("", ser)
    assert not web_entry._session_cookie_ok("session=garbage", ser)
    assert not web_entry._session_cookie_ok("other=1", ser)


def test_ws_handshake_ok(web_entry, monkeypatch):
    monkeypatch.setenv("ROBOT_CONTROL_PASSWORD", "s3cret")
    from flask.sessions import SecureCookieSessionInterface

    app = _fresh_app()
    app.secret_key = web_entry._flask_secret()
    ser = SecureCookieSessionInterface().get_signing_serializer(app)
    good = ser.dumps({"anx_auth": True})

    # Browser: session cookie.
    assert web_entry._ws_handshake_ok("/", {"Cookie": "session=" + good}, ser, "s3cret")
    # CLI: bearer token or query parameter.
    assert web_entry._ws_handshake_ok("/", {"Authorization": "Bearer s3cret"}, ser, "s3cret")
    assert web_entry._ws_handshake_ok("/?password=s3cret", {}, ser, "s3cret")
    # No / wrong credentials.
    assert not web_entry._ws_handshake_ok("/", {}, ser, "s3cret")
    assert not web_entry._ws_handshake_ok("/", {"Authorization": "Bearer nope"}, ser, "s3cret")
    assert not web_entry._ws_handshake_ok("/", {"Cookie": "session=garbage"}, ser, "s3cret")
    assert not web_entry._ws_handshake_ok("/?password=nope", {}, ser, "s3cret")


def test_telemetry_includes_battery_current_and_power():
    from anx_bridge.telemetry import build_telemetry

    body = build_telemetry(
        control_source="mqtt",
        deadman_trips=0,
        sensors={
            "battery_voltage_v": 7.4,
            "battery_percent": 50,
            "battery_current_a": 1.2,
            "battery_power_w": 8.9,
        },
        state={
            "speed_mps": 0.3,
            "distance_m": 1.5,
            "speed_setting": 60,
            "drive_direction": "forward",
        },
    )
    assert body["battery_current_a"] == 1.2
    assert body["battery_power_w"] == 8.9
    assert body["speed_mps"] == 0.3
    assert body["distance_m"] == 1.5
    assert body["speed_setting"] == 60
    assert body["drive_direction"] == "forward"


def test_calibration_degrees_default_and_override(monkeypatch):
    from anx_bridge import servo_positions as sp

    monkeypatch.delenv("ANX_SERVO_CALIB_DEG", raising=False)
    assert sp.calibration_degrees() == {0: 90, 1: 90, 2: 90, 3: 90, 4: 90}

    monkeypatch.setenv("ANX_SERVO_CALIB_DEG", "0,90,45,90,120")
    assert sp.calibration_degrees() == {0: 0, 1: 90, 2: 45, 3: 90, 4: 120}


def test_calibrate_servos_drives_oem_mid(monkeypatch):
    from anx_bridge import servo_positions as sp
    from anx_bridge import servos as sv

    monkeypatch.delenv("ANX_SERVO_CALIB_DEG", raising=False)

    class _Fake:
        def __init__(self):
            self.nowPos = [0, 90, 90, 90, 90]
            # OEM assembly/calibration pose (vendor initPos).
            self.initPos = [90, 90, 90, 90, 90]
            self.minPos = [0] * 8
            self.maxPos = [180] * 8
            self.goalPos = list(self.nowPos)
            self.lastPos = list(self.nowPos)
            self.bufferPos = [float(x) for x in self.nowPos]
            self.writes = []
            self.scMode = "auto"
            self.wiggleDirection = 0
            self.paused = 0

        def setPWM(self, channel, deg):
            self.nowPos[channel] = int(deg)
            self.writes.append((channel, int(deg)))

        def stopWiggle(self):
            self.paused += 1
            self.scMode = "certain"

        def pause(self):
            self.paused += 1

    sv._all_ctrls.clear()
    sv._primary_ctrl = None
    sv._armed = False
    sp._ctrl = None
    sp._goals_ui.clear()
    sp._actual_ui.clear()
    sp._apply_wired = False

    fake = _Fake()
    sp.bind_servo_ctrl(fake)
    applied = sp.calibrate_servos()

    assert applied == {0: 90, 1: 90, 2: 90, 3: 90, 4: 90}
    assert fake.writes == [(0, 90), (1, 90), (2, 90), (3, 90), (4, 90)]
    # Adeept original range: 90° is a valid position (no overlay clamp).
    assert fake.nowPos[0] == 90
    assert sp._goals_ui[0] == 90
