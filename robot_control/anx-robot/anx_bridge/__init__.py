"""ANX bridge: USB gamepad or MQTT control, MQTT telemetry."""

# Build version reported on GET /health so the asset node can track this
# sidecar for the compliance audit (vulnerability matching).
__version__ = "1.0.0"

from .bridge import (
    adopt_vendor_line_sensors,
    control_socket_connected,
    note_ui_control,
    poke_node_heartbeat,
    release_line_sensors_for_vendor,
    set_control_socket_clients,
    start_bridge,
    stop_bridge,
)
from .control_state import (
    arm_control,
    control_state_payload,
    is_control_powered,
    release_control,
)

__all__ = [
    "__version__",
    "start_bridge",
    "stop_bridge",
    "poke_node_heartbeat",
    "note_ui_control",
    "set_control_socket_clients",
    "control_socket_connected",
    "release_line_sensors_for_vendor",
    "adopt_vendor_line_sensors",
    "arm_control",
    "release_control",
    "is_control_powered",
    "control_state_payload",
]
