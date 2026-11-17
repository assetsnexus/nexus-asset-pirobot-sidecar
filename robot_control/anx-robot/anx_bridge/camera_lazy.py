"""Lazy CSI camera for the vendor ``BaseCamera``.

The vendor ``BaseCamera`` starts its frame thread in ``__init__`` and its
idle-stop is commented out, so the sidecar would hold Picamera2 forever and
block ``anx-assets-node``'s native capture. This patch starts the thread on the
first ``get_frame()`` and stops it after ``idle_s`` seconds without a client,
so the camera is free whenever the sidecar UI is not streaming.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable, Optional


def install_lazy_camera(
    base_camera: Any,
    idle_s: float = 10.0,
    log: Optional[Callable[..., None]] = None,
) -> None:
    """Patch ``base_camera.BaseCamera`` in place.

    ``base_camera`` is the vendor module (injectable for tests).
    """
    def info(msg: str, *args: Any) -> None:
        if log is not None:
            log(msg, *args)

    real_get_frame = base_camera.BaseCamera.get_frame

    def __init__(self):
        # Do not start the thread here; get_frame() starts it on demand.
        base_camera.BaseCamera.last_access = time.time()

    def get_frame(self):
        if base_camera.BaseCamera.thread is None:
            base_camera.BaseCamera.last_access = time.time()
            thread = threading.Thread(target=base_camera.BaseCamera._thread, daemon=True)
            base_camera.BaseCamera.thread = thread
            thread.start()
        return real_get_frame(self)

    @classmethod
    def _thread(cls):
        frames_iterator = cls.frames()
        try:
            for frame in frames_iterator:
                base_camera.BaseCamera.frame = frame
                base_camera.BaseCamera.event.set()
                time.sleep(0)
                if time.time() - base_camera.BaseCamera.last_access > idle_s:
                    info("camera idle %.0fs; releasing for the asset node", idle_s)
                    break
        finally:
            try:
                frames_iterator.close()
            except Exception:
                pass
            base_camera.BaseCamera.thread = None
            base_camera.BaseCamera.frame = None

    base_camera.BaseCamera.__init__ = __init__
    base_camera.BaseCamera.get_frame = get_frame
    base_camera.BaseCamera._thread = _thread
