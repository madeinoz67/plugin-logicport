# author: Stephen Eaton
"""Shared machinery of the verify-logicport harness (ADR 0011).

The harness is a fixture-only runner: it builds the pinned SDK's scripted
``MockHost`` itself, binds the real plugin adapter to it, and offers no way
to select a transport provider or a device. Every check that cannot prove
what ADR 0011 asks raises :class:`Refusal` and the command fails.

This module imports only the standard library at import time. The SDK and
the plugin are imported inside functions, after the tripwire is armed.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.metadata
import json
import os
import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import verify_tripwire
from verify_tripwire import DeviceOpenTripwire

SKILL_NAME = "verify-logicport"
SKILL_VERSION = "1.0.0"
SCHEMA = 1
ISSUE_URL = "https://github.com/madeinoz67/plugin-logicport/issues"
ENTRY = ".claude/skills/verify-logicport/helpers/verify_logicport.py"

HELPERS = Path(__file__).resolve().parent
SKILL_DIR = HELPERS.parent
DEFAULT_FIXTURE = SKILL_DIR / "fixtures" / "capture-read-samples.json"

#: A ``sockaddr_un`` path is 104 bytes on macOS and 108 on Linux, and its
#: last byte is the terminator. 100 keeps the control socket inside the run
#: directory on both.
SOCKET_PATH_LIMIT = 100
CONTROL_SOCKET = "ctl"

PACKAGE = "logicport-plugin"
SDK_PACKAGE = "benchweave-sdk"
HOST_MODULE = "benchweave_sdk.testing"
HOST_CLASS = "MockHost"
ADAPTER_MODULE = "logicport_plugin.adapter"
ADAPTER_FACTORY = "create_plugin"
LIVE_HOST_PACKAGE = "benchweave_sdk_server"

_TRANSACTION_KINDS = ("ftdi_control", "stream_send", "stream_receive")
_REPLY_KEYS = frozenset({"data", "sent"})
_CAPTURE_INPUT_KEYS = ("column_count", "prescale", "trigger_word")
_HEX = re.compile(r"(?:[0-9a-f]{2})+\Z")
_SLUG = re.compile(r"[a-z0-9][a-z0-9-]{3,63}\Z")
_RUN_ID = re.compile(r"[a-z0-9][a-z0-9-]{7,63}\Z")
_PIN = re.compile(r"benchweave-sdk(?:\[[^\]]*\])?==(\d+\.\d+\.\d+)\Z")


class Refusal(Exception):
    """A fail-closed refusal. ``code`` is a stable snake_case name.

    ``detail`` is an identifier for the stderr message only (a class, a
    version or a file name); it is never written to evidence.
    """

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


#: How an operator runs the entry point.
ENTRY_COMMAND = f"uv run python {ENTRY}"


def _in_clean_process() -> str:
    return (
        "start the command in a clean process: uv sync --extra test, clear PYTHONPATH, "
        f"then run: {ENTRY_COMMAND} doctor"
    )


#: What to do about each refusal: the command or flag that fixes it.
REFUSAL_FIXES: dict[str, str] = {
    "adapter_unverifiable": "install this checkout in its own environment: uv sync --extra test",
    "binding_not_fixture_only": _in_clean_process(),
    "binding_unverifiable": _in_clean_process(),
    "control_socket_path_too_long": (
        "pass a shorter --run-id, or run from a checkout with a shorter path"
    ),
    "descriptor_unverifiable": (
        "restore the file: git checkout -- src/logicport_plugin/descriptor.json"
    ),
    "fixture_invalid": (
        "run without --fixture to use the skill's own fixture, or repair the fixture file"
    ),
    "fixture_missing": (
        "run without --fixture to use the skill's own fixture, or pass --fixture <file>"
    ),
    "internal_error": f"report the refusal code and the skill version at {ISSUE_URL}",
    "live_host_loaded": f"run only the skill's entry point: {ENTRY_COMMAND} <command>",
    "repo_root_unverifiable": "run from a checkout of the plugin-logicport repository",
    "sdk_not_installed": "install the project's test extra: uv sync --extra test",
    "sdk_pin_unverifiable": "pin the SDK exactly: benchweave-sdk[scaffold,server]==<version>",
    "sdk_version_mismatch": "install the pinned SDK: uv sync --extra test",
    "tripwire_state_unknown": _in_clean_process(),
}


@dataclass(frozen=True)
class Fixture:
    """One validated capture fixture: the script, the request and the expected result."""

    name: str
    sha256: str
    request: dict[str, Any]
    exchanges: list[tuple[dict[str, Any], dict[str, Any]]]
    expected: dict[str, Any]


def repo_root() -> Path:
    """The checkout this skill belongs to: the directory that holds ``pyproject.toml``."""
    root = SKILL_DIR.parents[2]
    try:
        with (root / "pyproject.toml").open("rb") as handle:
            project = tomllib.load(handle).get("project", {})
    except (OSError, tomllib.TOMLDecodeError):
        project = {}
    if project.get("name") != PACKAGE:
        raise Refusal("repo_root_unverifiable")
    return root


def pinned_sdk_version(root: Path) -> str:
    """The exact SDK version ``pyproject.toml`` pins for the test extra."""
    try:
        with (root / "pyproject.toml").open("rb") as handle:
            project = tomllib.load(handle)["project"]
        requirements = project["optional-dependencies"]["test"]
    except (OSError, KeyError, TypeError, tomllib.TOMLDecodeError):
        raise Refusal("sdk_pin_unverifiable") from None
    for requirement in requirements:
        pin = _PIN.fullmatch(str(requirement).strip())
        if pin:
            return pin.group(1)
    raise Refusal("sdk_pin_unverifiable")


def installed_sdk_version() -> str:
    try:
        return importlib.metadata.version(SDK_PACKAGE)
    except importlib.metadata.PackageNotFoundError:
        raise Refusal("sdk_not_installed") from None


def _decode_exchange(raw: object) -> tuple[dict[str, Any], dict[str, Any]]:
    """One scripted exchange, with its hex strings turned into bytes."""
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        raise ValueError("an exchange is a [transaction, response] pair")
    transaction, response = raw
    if not isinstance(transaction, dict) or transaction.get("kind") not in _TRANSACTION_KINDS:
        raise ValueError("unknown transaction kind")
    if not isinstance(response, dict) or set(response) - _REPLY_KEYS:
        raise ValueError("a response holds data or sent")
    decoded = []
    for side in (transaction, response):
        side = dict(side)
        if "data" in side:
            if not isinstance(side["data"], str) or not _HEX.fullmatch(side["data"]):
                raise ValueError("data is a lowercase hex string")
            side["data"] = bytes.fromhex(side["data"])
        decoded.append(side)
    return decoded[0], decoded[1]


def _validate_request(raw: object) -> dict[str, Any]:
    """The one request a fixture may carry: the ``read_samples`` capture."""
    if not isinstance(raw, dict) or set(raw) != {"operation_id", "verb", "arguments"}:
        raise ValueError("request needs operation_id, verb and arguments")
    operation_id = raw["operation_id"]
    if raw["verb"] != "invoke" or not isinstance(operation_id, str) or not operation_id:
        raise ValueError("the request is one invoke")
    arguments = raw["arguments"]
    if not isinstance(arguments, dict) or set(arguments) != {"action_id", "input"}:
        raise ValueError("arguments need action_id and input")
    if arguments["action_id"] != "read_samples" or not isinstance(arguments["input"], dict):
        raise ValueError("the fixture action is read_samples")
    capture_input = arguments["input"]
    unknown_keys = set(capture_input) - set(_CAPTURE_INPUT_KEYS)
    if "column_count" not in capture_input or unknown_keys:
        raise ValueError("read_samples takes column_count, prescale and trigger_word")
    for value in capture_input.values():
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("read_samples input values are nonnegative integers")
    return dict(raw)


def _validate_expected(raw: object) -> dict[str, Any]:
    if not isinstance(raw, dict) or set(raw) != {"status", "result"} or raw["status"] != "ok":
        raise ValueError("expected holds status ok and a result")
    result = raw["result"]
    if not isinstance(result, dict) or not result:
        raise ValueError("the expected result is a non-empty object")
    for value in result.values():
        values = value if isinstance(value, list) else [value]
        if any(isinstance(item, bool) or not isinstance(item, int) for item in values):
            raise ValueError("expected result values are integers")
    return dict(raw)


def parse_fixture(data: bytes) -> Fixture:
    """Validate fixture bytes. Anything the harness cannot check refuses."""
    try:
        document = json.loads(data)
    except ValueError:
        raise Refusal("fixture_invalid") from None
    if (
        not isinstance(document, dict)
        or set(document) != {"schema", "name", "author", "note", "request", "exchanges", "expected"}
        or document["schema"] != SCHEMA
        or not isinstance(document["name"], str)
        or not _SLUG.fullmatch(document["name"])
        or not isinstance(document["exchanges"], list)
        or not document["exchanges"]
    ):
        raise Refusal("fixture_invalid")
    try:
        script = [_decode_exchange(exchange) for exchange in document["exchanges"]]
        request = _validate_request(document["request"])
        expected = _validate_expected(document["expected"])
    except (ValueError, TypeError, IndexError, KeyError):
        raise Refusal("fixture_invalid") from None
    return Fixture(
        name=document["name"],
        sha256=hashlib.sha256(data).hexdigest(),
        request=request,
        exchanges=script,
        expected=expected,
    )


def load_fixture(source: str) -> Fixture:
    """Load a fixture from a file, or from stdin when ``source`` is ``-``.

    A fixture is scripted data for the mock host and nothing else: it holds
    the one capture request, its exchanges and the expected result.
    """
    try:
        data = sys.stdin.buffer.read() if source == "-" else Path(source).read_bytes()
    except OSError:
        raise Refusal("fixture_missing", Path(source).name) from None
    return parse_fixture(data)


def fixture_host_class() -> type:
    """The pinned SDK's scripted ``MockHost``, proven to be that class.

    A class offered under the name that declares itself elsewhere is not the
    fixture-only host (``binding_not_fixture_only``). One that claims the
    name but is not defined in the installed pinned distribution's own file
    cannot be verified (``binding_unverifiable``): ``__module__`` is a plain
    attribute an impostor can set; the code object's file is not.
    """
    module = importlib.import_module(HOST_MODULE)
    host_class = getattr(module, HOST_CLASS, None)
    if not isinstance(host_class, type):
        raise Refusal("binding_unverifiable")
    if host_class.__module__ != HOST_MODULE or host_class.__qualname__ != HOST_CLASS:
        raise Refusal(
            "binding_not_fixture_only", f"{host_class.__module__}.{host_class.__qualname__}"
        )
    distribution = importlib.metadata.distribution(SDK_PACKAGE)
    installed_file = Path(str(distribution.locate_file(f"{HOST_MODULE.replace('.', '/')}.py")))
    defined_in = getattr(getattr(host_class, "__init__", None), "__code__", None)
    defined_file = getattr(defined_in, "co_filename", None)
    module_file = getattr(module, "__file__", None)
    if (
        host_class.__mro__ != (host_class, object)
        or not defined_file
        or not module_file
        or Path(defined_file).resolve() != installed_file.resolve()
        or Path(module_file).resolve() != installed_file.resolve()
    ):
        raise Refusal("binding_unverifiable")
    return host_class


def require_no_live_host() -> None:
    """The standalone host package has its own route to devices; it is never loaded here."""
    live = (LIVE_HOST_PACKAGE, f"{LIVE_HOST_PACKAGE}.")
    if any(name.startswith(live) for name in sys.modules):
        raise Refusal("live_host_loaded")


def socket_headroom() -> int:
    """The longest run id whose control socket path still fits beside ``.verify``."""
    prefix = os.fsencode(str(repo_root() / ".verify" / ""))
    return SOCKET_PATH_LIMIT - len(prefix) - len(CONTROL_SOCKET) - len(os.fsencode("/"))


def adapter_entry() -> str:
    """Import the plugin adapter and prove it is this checkout's."""
    module = importlib.import_module(ADAPTER_MODULE)
    expected = repo_root() / "src" / "logicport_plugin" / "adapter.py"
    if (
        not callable(getattr(module, ADAPTER_FACTORY, None))
        or Path(str(getattr(module, "__file__", ""))).resolve() != expected.resolve()
    ):
        raise Refusal("adapter_unverifiable")
    return f"{ADAPTER_MODULE}.{ADAPTER_FACTORY}"


def descriptor() -> dict[str, Any]:
    try:
        document = json.loads(
            (repo_root() / "src" / "logicport_plugin" / "descriptor.json").read_bytes()
        )
        identity = document["identity"]
        manufacturer, model = identity["manufacturer"], identity["model"]
    except (OSError, ValueError, KeyError, TypeError):
        raise Refusal("descriptor_unverifiable") from None
    if not isinstance(manufacturer, str) or not isinstance(model, str):
        raise Refusal("descriptor_unverifiable")
    return document


def tripwire_report(tripwire: DeviceOpenTripwire) -> dict[str, Any]:
    state = tripwire.require_armed()
    return {
        "state": state["state"],
        "attempts": state["attempts"],
        "reason": state["reason"],
        "guarded": list(verify_tripwire.GUARDED_ROOTS),
    }


def preflight(fixture: Fixture, tripwire: DeviceOpenTripwire) -> dict[str, Any]:
    """The checks a launch runs before it starts anything; ``doctor`` is their read-only form.

    The fixture host is built and never driven: no request is dispatched and
    no transfer is made.
    """
    tripwire.require_armed()
    root = repo_root()
    pinned = pinned_sdk_version(root)
    installed = installed_sdk_version()
    if installed != pinned:
        raise Refusal("sdk_version_mismatch", f"installed {installed}, pinned {pinned}")
    require_no_live_host()
    host_class = fixture_host_class()
    try:
        host = host_class(fixture.exchanges)
    except Exception:
        raise Refusal("binding_unverifiable") from None
    pending = getattr(host, "pending", None)
    transfers = getattr(host, "transfers", None)
    if type(host) is not host_class or pending != len(fixture.exchanges) or transfers != []:
        raise Refusal("binding_unverifiable")
    entry = adapter_entry()
    descriptor()
    headroom = socket_headroom()
    if headroom < len("t-000000000000"):
        raise Refusal("control_socket_path_too_long", f"{headroom} bytes left for a run id")
    host_name = f"{HOST_MODULE}.{HOST_CLASS}"
    return {
        "sdk": {"pinned": pinned, "installed": installed},
        "fixture": {
            "name": fixture.name,
            "sha256": fixture.sha256,
            "exchanges": len(fixture.exchanges),
        },
        "binding": {"kind": "fixture", "host": host_name, "real_device_active": False},
        "adapter": {"entry": entry},
        "requests_dispatched": 0,
        "transfers": 0,
        "control_socket": {"headroom_bytes": headroom},
        "tripwire": tripwire_report(tripwire),
    }
