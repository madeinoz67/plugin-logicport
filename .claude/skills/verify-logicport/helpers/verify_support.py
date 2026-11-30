# author: Stephen Eaton
"""Shared machinery of the verify-logicport harness (ADR 0011).

The harness is a fixture-only runner: it builds the pinned SDK's scripted
``MockHost`` itself, binds the real plugin adapter to it, and offers no way
to select a transport provider or a device. Every check that cannot prove
what ADR 0011 asks raises :class:`Refusal` and the command fails.

A run is one directory, ``.verify/<run-id>/``, owner-only from creation. It
holds the manifest (who owns the run and which child serves it), the
evidence records, and the two run-state files: the instance lock and the
control socket. An evidence record carries the fields of
``EVIDENCE_FIELDS`` and nothing else; every value is a number, a flag, an
enumeration, a digest, a time stamp or a slug, so no free text and no
credential can be written.

This module imports only the standard library at import time. The SDK and
the plugin are imported inside functions, after the tripwire is armed.
"""

from __future__ import annotations

import fcntl
import hashlib
import importlib
import importlib.metadata
import json
import os
import re
import secrets
import socket
import stat
import subprocess
import sys
import time
import tomllib
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import verify_tripwire
from verify_tripwire import DeviceOpenTripwire

SKILL_NAME = "verify-logicport"
SKILL_VERSION = "1.0.0"
SCHEMA = 1
ISSUE_URL = "https://github.com/madeinoz67/plugin-logicport/issues"

HELPERS = Path(__file__).resolve().parent
SKILL_DIR = HELPERS.parent
DEFAULT_FIXTURE = SKILL_DIR / "fixtures" / "capture-read-samples.json"
INSTANCE = HELPERS / "verify_instance.py"

#: The harness's own files, as a report names them.
ENTRY = ".claude/skills/verify-logicport/helpers/verify_logicport.py"
INSTANCE_ENTRY = ".claude/skills/verify-logicport/helpers/verify_instance.py"
SUPPORT_ENTRY = ".claude/skills/verify-logicport/helpers/verify_support.py"
TRIPWIRE_ENTRY = ".claude/skills/verify-logicport/helpers/verify_tripwire.py"
#: The project files every command reads.
READ_FILES = (
    "pyproject.toml",
    "src/logicport_plugin/adapter.py",
    "src/logicport_plugin/descriptor.json",
    ENTRY,
    INSTANCE_ENTRY,
    SUPPORT_ENTRY,
    TRIPWIRE_ENTRY,
)

#: A ``sockaddr_un`` path is 104 bytes on macOS and 108 on Linux, and its
#: last byte is the terminator. 100 keeps the control socket inside the run
#: directory on both.
SOCKET_PATH_LIMIT = 100
EVIDENCE_ROOT = ".verify"
CONTROL_SOCKET = "ctl"
INSTANCE_LOCK = "instance.lock"
MANIFEST = "manifest.json"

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
#: What the capture record keeps of a ``read_samples`` result: integers and
#: lists of integers, nothing free-form.
CAPTURE_RESULT_KEYS = (
    "column_count",
    "page_base",
    "trigger_position",
    "columns",
    "runs",
    "total_samples",
)
_HEX = re.compile(r"(?:[0-9a-f]{2})+\Z")
_SLUG = re.compile(r"[a-z0-9][a-z0-9-]{3,63}\Z")
_RUN_ID = re.compile(r"[a-z0-9][a-z0-9-]{7,63}\Z")
_PIN = re.compile(r"benchweave-sdk(?:\[[^\]]*\])?==(\d+\.\d+\.\d+)\Z")
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*\Z")
_VERSION = re.compile(r"\d+\.\d+\.\d+\Z")
_RECORD = re.compile(r"[a-z-]+\.json\Z")
_PATTERNS = {
    "slug": _SLUG,
    "hex64": _HEX64,
    "iso": _ISO,
    "ident": _IDENT,
    "version": _VERSION,
    "record": _RECORD,
}


class Refusal(Exception):
    """A fail-closed refusal. ``code`` is a stable snake_case name.

    ``detail`` is an identifier for the stderr message only (a class, a
    version or a file name); it is never written to evidence. ``extra`` holds
    report fields a command adds to its own failure report.
    """

    def __init__(
        self, code: str, detail: object = None, extra: dict[str, Any] | None = None
    ) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail
        self.extra = extra or {}


#: How an operator runs the entry point.
ENTRY_COMMAND = f"uv run python {ENTRY}"


def _in_clean_process() -> str:
    return (
        "start the command in a clean process: uv sync --extra test, clear PYTHONPATH, "
        f"then run: {ENTRY_COMMAND} doctor"
    )


def _doctor_again() -> str:
    return f"then run: {ENTRY_COMMAND} doctor"


def _cleanup_again() -> str:
    return f"then run: {ENTRY_COMMAND} cleanup --run-id <run-id>"


#: What to do about each refusal: the command or flag that fixes it. A
#: refusal code without an entry cannot be written to evidence.
REFUSAL_FIXES: dict[str, str] = {
    "adapter_unverifiable": "install this checkout in its own environment: uv sync --extra test",
    "binding_not_fixture_only": _in_clean_process(),
    "binding_unverifiable": _in_clean_process(),
    "capture_already_driven": (
        f"read .verify/<run-id>/capture.json, or start a new run: {ENTRY_COMMAND} launch"
    ),
    "capture_failed": (
        f"read .verify/<run-id>/capture.json, then run: {ENTRY_COMMAND} doctor"
    ),
    "capture_mismatch": (
        "the adapter's result differs from the fixture's expected result: read"
        " .verify/<run-id>/capture.json, then check the adapter or the fixture"
    ),
    "control_socket_path_too_long": (
        "pass a shorter --run-id, or run from a checkout with a shorter path"
    ),
    "descriptor_unverifiable": (
        "restore the file: git checkout -- src/logicport_plugin/descriptor.json"
    ),
    "evidence_field_not_allowlisted": (
        f"report the refusal code and the skill version at {ISSUE_URL}"
    ),
    "evidence_invalid": "start a new run; this run's records cannot be read",
    "exchanges_not_consumed": (
        "the adapter did not consume the fixture's script exactly: read"
        " .verify/<run-id>/capture.json, then check the adapter or the fixture"
    ),
    "fixture_invalid": (
        "run without --fixture to use the skill's own fixture, or repair the fixture file"
    ),
    "fixture_missing": (
        "run without --fixture to use the skill's own fixture, or pass --fixture <file>"
    ),
    "instance_failed": (
        f"read .verify/<run-id>/instance-failed.json, fix the cause, {_doctor_again()}"
    ),
    "instance_identity_mismatch": f"do not use this run; {_cleanup_again()}",
    "instance_lock_held": f"launch a new run: {ENTRY_COMMAND} launch",
    "instance_not_running": (
        f"launch the run first: {ENTRY_COMMAND} launch --run-id <run-id>"
    ),
    "instance_request_failed": (
        f"report the refusal code and the skill version at {ISSUE_URL}"
    ),
    "instance_still_present": _cleanup_again(),
    "instance_start_timeout": f"launch a new run: {ENTRY_COMMAND} launch",
    "instance_unresponsive": (
        "the instance named in .verify/<run-id>/manifest.json did not answer: stop it by hand "
        f"with kill <pid>, {_cleanup_again()}"
    ),
    "internal_error": f"report the refusal code and the skill version at {ISSUE_URL}",
    "live_host_loaded": f"run only the skill's entry point: {ENTRY_COMMAND} <command>",
    "ownership_mismatch": (
        f"cleanup acts only on the run it can attribute; restore the run's manifest, "
        f"{_cleanup_again()}"
    ),
    "ownership_unverifiable": (
        f"cleanup acts only on the run it can attribute; restore the run's manifest and its "
        f"mode (chmod 700), {_cleanup_again()}"
    ),
    "repo_root_unverifiable": "run from a checkout of the plugin-logicport repository",
    "run_already_launched": (
        f"clean up the running run first: {ENTRY_COMMAND} cleanup --run-id <run-id>"
    ),
    "run_id_invalid": "pass --run-id with 8 to 64 lowercase letters, digits or dashes",
    "sdk_not_installed": "install the project's test extra: uv sync --extra test",
    "sdk_pin_unverifiable": "pin the SDK exactly: benchweave-sdk[scaffold,server]==<version>",
    "sdk_version_mismatch": "install the pinned SDK: uv sync --extra test",
    "tripwire_control_already_run": f"run cleanup, then start a new run: {ENTRY_COMMAND} launch",
    "tripwire_not_caught": (
        f"report the refusal code and the skill version at {ISSUE_URL}, and do not treat a run"
        " from this checkout as proof until it is fixed"
    ),
    "tripwire_state_unknown": _in_clean_process(),
}


@dataclass(frozen=True)
class Fixture:
    """One validated capture fixture: the script, the request and the expected result.

    ``text`` is the fixture exactly as read, so the instance receives the
    bytes the parent hashed.
    """

    name: str
    sha256: str
    text: str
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


def relative(path: str) -> str:
    """A path as the report names it: relative to the checkout when it is inside it."""
    try:
        return str(Path(path).resolve().relative_to(repo_root()))
    except (ValueError, OSError, Refusal):
        return path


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
    if not isinstance(result, dict) or set(CAPTURE_RESULT_KEYS) - set(result):
        raise ValueError("the expected result holds the capture's integers and runs")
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
        text=data.decode("utf-8", "surrogateescape"),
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
    if any(name.startswith(LIVE_HOST_PACKAGE) for name in sys.modules):
        raise Refusal("live_host_loaded")


def socket_headroom() -> int:
    """The longest run id, in bytes, whose control socket path fits the budget.

    The path is ``<checkout>/.verify/<run-id>/ctl``, measured with the run id
    empty. Both separators around the slot count: an id of exactly this
    length binds a path of ``SOCKET_PATH_LIMIT`` bytes.
    """
    # The separators are spelled out: pathlib drops an empty path segment.
    prefix = os.fsencode(f"{repo_root() / EVIDENCE_ROOT}/")
    return SOCKET_PATH_LIMIT - len(prefix) - len(os.fsencode("/")) - len(CONTROL_SOCKET)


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

    The instance runs them again in its own process. The fixture host is
    built and never driven: no request is dispatched and no transfer is made.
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


def _violation(spec: Any, value: Any) -> str | None:
    """Why ``value`` is outside ``spec``, or ``None`` when it conforms.

    A spec is a dict (an object with exactly those fields), a tuple
    ``(kind, spec)`` for ``null`` or a ``list``, or the name of a scalar
    kind, with ``enum:`` for a closed set of names.
    """
    if isinstance(spec, dict):
        if not isinstance(value, dict):
            return "is not an object"
        if set(value) != set(spec):
            return f"has fields {sorted(value)}, not {sorted(spec)}"
        for key, sub in spec.items():
            problem = _violation(sub, value[key])
            if problem:
                return f"{key} {problem}"
        return None
    if isinstance(spec, tuple):
        kind, sub = spec
        if kind == "null":
            return None if value is None else _violation(sub, value)
        if not isinstance(value, list):
            return "is not a list"
        for item in value:
            problem = _violation(sub, item)
            if problem:
                return f"item {problem}"
        return None
    if spec == "int":
        return None if type(value) is int else "is not an integer"
    if spec == "bool":
        return None if type(value) is bool else "is not a boolean"
    if spec.startswith("enum:"):
        names = spec[5:].split("|")
        return None if value in names else f"is not one of {names}"
    if spec not in _PATTERNS:
        return "has no spec"
    if isinstance(value, str) and _PATTERNS[spec].fullmatch(value):
        return None
    return f"is not a {spec}"


_REFUSAL = ("null", "enum:" + "|".join(sorted(REFUSAL_FIXES)))
_TRIPWIRE = {
    "state": "enum:armed|unknown",
    "attempts": "int",
    "reason": ("null", "enum:tripwire_not_installed|device_driver_loaded"),
    "guarded": ("list", "ident"),
}
_IDENTIFY = {
    "status": "enum:ok",
    "manufacturer": "ident",
    "model": "ident",
    "source": "ident",
}
_CHILD = {
    "pid": "int",
    "ppid": "int",
    "started_at": "iso",
    "state": "enum:starting|ready|failed",
    "instance_sha256": "hex64",
}
_DOCTOR = {
    "sdk": {"pinned": "version", "installed": "version"},
    "fixture": {"name": "slug", "sha256": "hex64", "exchanges": "int"},
    "binding": {"kind": "enum:fixture", "host": "ident", "real_device_active": "bool"},
    "adapter": {"entry": "ident"},
    "requests_dispatched": "int",
    "transfers": "int",
    "control_socket": {"headroom_bytes": "int"},
}

_CONTROL_ATTEMPT = {
    "boundary": "enum:pyftdi|serial",
    "call": "enum:import|open_ftdi|open_serial_port",
    "origin": "ident",
    "refused": "bool",
}
_CAPTURE_RESULT = {
    "column_count": "int",
    "page_base": "int",
    "trigger_position": "int",
    "columns": ("list", "int"),
    "runs": ("list", "int"),
    "total_samples": "int",
}

#: The field allowlist of every evidence record. A record with another field
#: is refused before it is written.
EVIDENCE_FIELDS: dict[str, dict[str, Any]] = {
    MANIFEST: {
        "schema": "int",
        "run_id": "slug",
        "owner": {"uid": "int", "pid": "int", "created_at": "iso"},
        "skill": {"name": "slug", "version": "version"},
        "sdk_pin": "version",
        "binding": {
            "kind": "enum:fixture",
            "host": "ident",
            "fixture": "slug",
            "fixture_sha256": "hex64",
        },
        "child": ("null", _CHILD),
    },
    "launch.json": {
        "schema": "int",
        "run_id": "slug",
        "command": "enum:launch",
        "status": "enum:ready|failed",
        "refusal": _REFUSAL,
        "child_started": "bool",
        "recorded_at": "iso",
        "doctor": ("null", _DOCTOR),
        "identify": ("null", _IDENTIFY),
        "child": ("null", _CHILD),
        "tripwire": _TRIPWIRE,
    },
    "ready.json": {
        "schema": "int",
        "run_id": "slug",
        "pid": "int",
        "adapter_opened": "bool",
        "identify": _IDENTIFY,
        "requests_dispatched": "int",
        "transfers": "int",
        "scripted": "int",
        "pending": "int",
        "tripwire": _TRIPWIRE,
    },
    "close.json": {
        "schema": "int",
        "run_id": "slug",
        "status": "enum:closed|failed",
        "reason": "enum:stop|tripwire_control_failed",
        "adapter_closed": "bool",
        "transport_closed": "bool",
        "recorded_at": "iso",
        "tripwire": _TRIPWIRE,
    },
    "tripwire-control.json": {
        "schema": "int",
        "run_id": "slug",
        "status": "enum:caught|not_caught",
        "attempted": "int",
        "refused": "int",
        "reached_driver": "int",
        "attempts": ("list", _CONTROL_ATTEMPT),
        "recorded_at": "iso",
        "tripwire": _TRIPWIRE,
    },
    "capture.json": {
        "schema": "int",
        "run_id": "slug",
        "feature": "enum:capture",
        "action": "enum:read_samples",
        "status": "enum:captured|failed",
        "refusal": _REFUSAL,
        "fixture": {"name": "slug", "sha256": "hex64"},
        "result": ("null", _CAPTURE_RESULT),
        "matches_expected": "bool",
        "scripted": "int",
        "transfers": "int",
        "pending": "int",
        "evidence": ("list", {"kind": "ident", "count": "int"}),
        "recorded_at": "iso",
        "tripwire": _TRIPWIRE,
    },
    "drive.json": {
        "schema": "int",
        "run_id": "slug",
        "command": "enum:drive",
        "feature": "enum:capture",
        "status": "enum:captured|failed",
        "refusal": _REFUSAL,
        "recorded_at": "iso",
        "tripwire": _TRIPWIRE,
    },
    "instance-failed.json": {
        "schema": "int",
        "run_id": "slug",
        "stage": "enum:lock|socket|binding|open|identify|tripwire|evidence",
        "refusal": _REFUSAL,
        "recorded_at": "iso",
        "tripwire": ("null", _TRIPWIRE),
    },
    "cleanup.json": {
        "schema": "int",
        "run_id": "slug",
        "command": "enum:cleanup",
        "status": "enum:cleaned|failed",
        "refusal": _REFUSAL,
        "recorded_at": "iso",
        "ownership": "enum:verified",
        "child": ("null", {"pid": "int", "exited": "bool", "stop": "enum:request|already_exited"}),
        "evidence": {"survived": "bool", "records": ("list", "record")},
        "run": {"tripwire": "enum:armed|unknown", "attempts": "int"},
        "tripwire": _TRIPWIRE,
    },
}


def _write_private(path: Path, text: str) -> None:
    """Replace ``path`` atomically with a file only the owner can read or write."""
    temporary = path.with_name(f".{path.name}.tmp")
    handle = os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w")
    with handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def write_record(run_dir: Path, name: str, record: dict[str, Any]) -> None:
    """Write one evidence record.

    A field outside the allowlist refuses before anything is written.
    """
    violation = _violation(EVIDENCE_FIELDS[name], record)
    if violation:
        raise Refusal("evidence_field_not_allowlisted", f"{name} {violation}")
    _write_private(run_dir / name, json.dumps(record, indent=2, sort_keys=True) + "\n")


def read_record(run_dir: Path, name: str) -> dict[str, Any]:
    """A conforming evidence record; anything else refuses."""
    try:
        record = json.loads((run_dir / name).read_bytes())
    except (OSError, ValueError):
        raise Refusal("evidence_invalid", name) from None
    violation = _violation(EVIDENCE_FIELDS[name], record)
    if violation:
        raise Refusal("evidence_invalid", f"{name} {violation}")
    return record


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@dataclass
class Run:
    """One verification run: its directory and its manifest."""

    id: str
    dir: Path
    manifest: dict[str, Any]

    def read(self, name: str) -> dict[str, Any]:
        return read_record(self.dir, name)

    def write(self, name: str, record: dict[str, Any]) -> None:
        write_record(self.dir, name, record)

    def evidence(self) -> dict[str, str]:
        """Name and digest of every evidence record present.

        ``cleanup.json`` is left out: a second cleanup replaces it, and the
        question it answers is whether the other records survived.
        """
        return {
            entry.name: file_digest(entry)
            for entry in sorted(self.dir.iterdir())
            if entry.is_file() and _RECORD.fullmatch(entry.name) and entry.name != "cleanup.json"
        }


def mint_run_id() -> str:
    return f"{time.strftime('%Y%m%dt%H%M%Sz', time.gmtime())}-{secrets.token_hex(3)}"


def check_run_id(run_id: str) -> None:
    """A run id is a plain name, short enough for its control socket path."""
    if not _RUN_ID.fullmatch(run_id):
        raise Refusal("run_id_invalid")
    headroom = socket_headroom()
    if len(os.fsencode(run_id)) > headroom:
        raise Refusal("control_socket_path_too_long", f"at most {headroom} bytes fit here")


def _require_private(directory: Path) -> None:
    try:
        info = os.lstat(directory)
    except OSError:
        raise Refusal("ownership_unverifiable") from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise Refusal("ownership_unverifiable")
    if stat.S_IMODE(info.st_mode) != 0o700:
        raise Refusal("ownership_unverifiable")
    if info.st_uid != os.geteuid():
        raise Refusal("ownership_mismatch")


def open_run(run_id: str) -> Run:
    """A run this user owns, with a manifest that names it; anything else refuses."""
    check_run_id(run_id)
    run_dir = repo_root() / EVIDENCE_ROOT / run_id
    for directory in (run_dir.parent, run_dir):
        _require_private(directory)
    try:
        manifest = json.loads((run_dir / MANIFEST).read_bytes())
    except (OSError, ValueError):
        raise Refusal("ownership_unverifiable") from None
    if _violation(EVIDENCE_FIELDS[MANIFEST], manifest):
        raise Refusal("ownership_unverifiable")
    if manifest["run_id"] != run_id or manifest["owner"]["uid"] != os.geteuid():
        raise Refusal("ownership_mismatch")
    return Run(run_id, run_dir, manifest)


def create_run(run_id: str, fixture: Fixture) -> Run:
    """Open ``run_id`` for a launch: create it owner-only, or reuse a run that has no instance.

    Every directory and file is created with its mode stated, so the
    caller's umask can only remove rights, never add one.
    """
    check_run_id(run_id)
    run_dir = repo_root() / EVIDENCE_ROOT / run_id
    host_name = f"{HOST_MODULE}.{HOST_CLASS}"
    manifest = {
        "schema": SCHEMA,
        "run_id": run_id,
        "owner": {"uid": os.getuid(), "pid": os.getpid(), "created_at": now()},
        "skill": {"name": SKILL_NAME, "version": SKILL_VERSION},
        "sdk_pin": pinned_sdk_version(repo_root()),
        "binding": {
            "kind": "fixture",
            "host": host_name,
            "fixture": fixture.name,
            "fixture_sha256": fixture.sha256,
        },
        "child": None,
    }
    try:
        os.mkdir(run_dir.parent, 0o700)
    except FileExistsError:
        pass
    _require_private(run_dir.parent)
    try:
        os.mkdir(run_dir, 0o700)
    except FileExistsError:
        run = open_run(run_id)
        if run.manifest["child"] is not None:
            raise Refusal("run_already_launched")
        run.manifest["binding"]["fixture"] = fixture.name
        run.manifest["binding"]["fixture_sha256"] = fixture.sha256
        run.write(MANIFEST, run.manifest)
        return run
    _require_private(run_dir)
    run = Run(run_id, run_dir, manifest)
    run.write(MANIFEST, manifest)
    return run


def lock_held(run_dir: Path) -> bool:
    """Whether a live process holds the run's instance lock.

    The instance takes the lock first and the kernel releases it when the
    process exits, so "held" is the kernel's word that the instance is alive.
    """
    fd = os.open(run_dir / INSTANCE_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


class Unreachable(Exception):
    """The run's instance is not there, or it did not answer in time."""


def control_request(run: Run, request: dict[str, Any], timeout: float) -> dict[str, Any]:
    """One request to the run's instance over the run directory's control socket."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(timeout)
            client.connect(str(run.dir / CONTROL_SOCKET))
            client.sendall(json.dumps(request).encode() + b"\n")
            with client.makefile("rb") as stream:
                line = stream.readline()
        reply = json.loads(line) if line else None
    except (OSError, ValueError):
        raise Unreachable(request["op"]) from None
    if not isinstance(reply, dict) or reply.get("op") != request["op"]:
        raise Unreachable(request["op"])
    return reply


def process_gone(pid: int, timeout: float) -> bool:
    """Wait for ``pid`` to leave the process table; a zombie counts as gone.

    ``ps`` is the fallback for a container whose init does not reap: there
    the exited instance stays listed as ``Z`` and no proof can remove it.
    """
    deadline = time.monotonic() + timeout
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False
        table = subprocess.run(
            ["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True
        )
        if table.returncode != 0:
            # The pid can leave the table between the two probes, so a ps
            # miss is not evidence of death: re-ask the authority (#19).
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            return False
        if not table.stdout.strip() or table.stdout.strip().startswith("Z"):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)


def identify(run: Run, timeout: float = 5.0) -> dict[str, Any]:
    """The instance's answer to ``identify``: its pid, the run id and its state."""
    return control_request(run, {"op": "identify"}, timeout)


def _reports_armed(record: dict[str, Any], attempts: int) -> bool:
    tripwire = record["tripwire"] or {}
    return tripwire.get("state") == "armed" and tripwire.get("attempts") == attempts


def tripwire_verdict(run: Run) -> int:
    """The device-open attempts the run's records account for; an unknown state refuses.

    Every record must report an armed tripwire, the instance must have
    reached a clean close, and its attempt count must be one the records
    account for: zero, or the refused attempts of a caught tripwire control.
    """
    try:
        launch = run.read("launch.json")
        armed = _reports_armed(launch, 0)
        accounted = 0
        if launch["status"] == "ready":
            control_path = run.dir / "tripwire-control.json"
            if control_path.exists():
                control = run.read("tripwire-control.json")
                if control["status"] != "caught" or control["refused"] != control["attempted"]:
                    raise Refusal("tripwire_state_unknown")
                accounted = control["refused"]
            # Before or after the control, a record counts none or all of the accounted attempts.
            for name in ("ready.json", "capture.json", "drive.json", "tripwire-control.json"):
                if name == "ready.json" or (run.dir / name).exists():
                    record = run.read(name)
                    counts = (0,) if name == "ready.json" else (0, accounted)
                    armed = armed and any(_reports_armed(record, n) for n in counts)
            close = run.read("close.json")
            armed = armed and _reports_armed(close, accounted) and close["status"] == "closed"
        if not armed:
            raise Refusal("tripwire_state_unknown")
    except Refusal as refusal:
        raise Refusal("tripwire_state_unknown", refusal.detail) from None
    return accounted


def capture_summary(result: dict[str, Any]) -> dict[str, Any]:
    """The part of a capture result the evidence keeps."""
    return {key: result[key] for key in CAPTURE_RESULT_KEYS}


def attempts_seen(run: Run) -> int:
    """The most device-open attempts any readable record of the run counted."""
    seen = 0
    for name, fields in EVIDENCE_FIELDS.items():
        if "tripwire" not in fields or not (run.dir / name).is_file():
            continue
        try:
            tripwire = read_record(run.dir, name)["tripwire"]
        except Refusal:
            continue
        if tripwire:
            seen = max(seen, tripwire["attempts"])
    return seen
