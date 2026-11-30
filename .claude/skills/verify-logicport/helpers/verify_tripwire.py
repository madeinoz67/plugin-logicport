# author: Stephen Eaton
"""The device-open tripwire of the verify-logicport harness (ADR 0011).

The verification path has no route to the real LogicPort. In the pinned
``benchweave-sdk`` one process creates a device handle in two functions and
discovers devices in two more. Each one loads a device driver first, inside
its own body:

- ``open_ftdi`` and ``_pyftdi_enumerate_urls`` in ``benchweave_sdk_server/ftdi.py``
  reach the driver through ``_require_backend()`` or import it directly:
  ``pyftdi`` (which loads ``usb``).
- ``open_serial_port`` and ``_pyserial_enumerate`` in
  ``benchweave_sdk_server/serial.py``: ``serial``.

No handle and no enumeration exists without that load, however the caller
holds the function (the host passes both openers as values). The tripwire is
a meta-path finder at ``sys.meta_path[0]`` that refuses the load. It imports
nothing but the standard library and edits no production code.

A state the tripwire cannot establish is ``unknown``, and every command that
sees it fails: the harness never reads a missing proof as a clean one.
"""

from __future__ import annotations

import importlib.abc
import sys
from typing import Any

#: The device-driver roots the pinned SDK loads. A submodule is refused by its root.
GUARDED_ROOTS: tuple[str, ...] = ("pyftdi", "serial", "usb")


class DeviceOpenRefused(RuntimeError):
    """A device-driver load was refused at the boundary.

    Deliberately not an ``ImportError``: both SDK openers turn an
    ``ImportError`` into a "backend missing" error, and a refused device
    open must not read as a missing package.
    """

    def __init__(self, module: str, origin: str) -> None:
        super().__init__(f"device_open_refused: {module} (from {origin})")
        self.module = module
        self.origin = origin


class TripwireUnknown(RuntimeError):
    """The tripwire state cannot be established; the caller fails closed."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"tripwire_state_unknown: {reason}")
        self.reason = reason


def _root(fullname: str) -> str:
    return fullname.partition(".")[0]


def _loaded_driver_roots() -> list[str]:
    guarded = set(GUARDED_ROOTS)
    return sorted({_root(name) for name in sys.modules if _root(name) in guarded})


def _origin() -> str:
    """The first frame outside the import machinery, as ``module.function``."""
    frame = sys._getframe(1)
    while frame is not None:
        module = frame.f_globals.get("__name__", "")
        outside_import_machinery = not module.startswith(("importlib", "_frozen_importlib"))
        if module and module != __name__ and outside_import_machinery:
            return f"{module}.{frame.f_code.co_name}"
        frame = frame.f_back
    return "unknown"


class DeviceOpenTripwire(importlib.abc.MetaPathFinder):
    """Refuse the guarded driver loads and count every attempt."""

    def __init__(self) -> None:
        self.attempts: list[dict[str, str]] = []

    def find_spec(self, fullname: str, path: Any = None, target: Any = None) -> Any:
        if _root(fullname) in GUARDED_ROOTS:
            origin = _origin()
            self.attempts.append({"module": fullname, "origin": origin})
            raise DeviceOpenRefused(fullname, origin)
        return None

    def state(self) -> dict[str, Any]:
        """``armed``, or ``unknown`` with the reason the state cannot be established."""
        reason: str | None = None
        if not sys.meta_path or sys.meta_path[0] is not self:
            reason = "tripwire_not_installed"
        else:
            loaded = _loaded_driver_roots()
            if loaded:
                reason = "device_driver_loaded"
        return {
            "state": "unknown" if reason else "armed",
            "attempts": len(self.attempts),
            "reason": reason,
        }

    def require_armed(self) -> dict[str, Any]:
        state = self.state()
        if state["state"] != "armed":
            raise TripwireUnknown(str(state["reason"]))
        return state


def install() -> DeviceOpenTripwire:
    """Install at ``sys.meta_path[0]`` and return it armed.

    Call it before any import beyond the standard library. A driver that is
    already loaded makes the state unknown: the tripwire can no longer see
    its use. Installing twice in one process returns the first tripwire.
    """
    loaded = _loaded_driver_roots()
    if loaded:
        raise TripwireUnknown("device_driver_loaded")
    finder = next((entry for entry in sys.meta_path if isinstance(entry, DeviceOpenTripwire)), None)
    if finder is None:
        finder = DeviceOpenTripwire()
        sys.meta_path.insert(0, finder)
    finder.require_armed()
    return finder
