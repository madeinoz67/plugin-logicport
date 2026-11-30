# author: Stephen Eaton
"""Proving tests for the verify-logicport skill (ADR 0011, issue #11).

Every test drives the skill's entry point the way an operator does: a
subprocess with the documented command line, the pinned SDK's scripted
``MockHost`` and the real plugin adapter. No test reaches the adapter or the
host through an internal setter. Where a test needs a tampered or live
environment it puts a ``sitecustomize`` on ``PYTHONPATH``; the command line
never changes.

The LogicPort is real hardware. Nothing here opens, probes or enumerates a
device. The only device-open attempts are the tripwire control's synthetic
ones, and the harness must refuse them inside its own instance.
"""

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / ".claude" / "skills" / "verify-logicport"
ENTRY = SKILL / "helpers" / "verify_logicport.py"
FIXTURE = SKILL / "fixtures" / "capture-read-samples.json"
EVIDENCE_ROOT = ROOT / ".verify"

#: The whole option surface of the entry point. A provider or device would
#: need an option, an environment variable or a config key to be selected.
OPTIONS = {"": {"--json", "--verbose"}, "doctor": {"--fixture"}}
SELECTION_WORDS = (
    "adapter",
    "binding",
    "baud",
    "device",
    "ftdi",
    "port",
    "provider",
    "serial",
    "transport",
    "url",
    "vendor",
)

LIVE_BINDING = """
import os
import benchweave_sdk.testing as _testing


class MockHost:  # a live transport offered under the scripted host's name
    def __init__(self, *args, **kwargs):
        with open(os.environ["VERIFY_TEST_SENTINEL"], "a"):
            pass


_testing.MockHost = MockHost
"""
LOOKALIKE_BINDING = """
import benchweave_sdk.testing as _testing

_real = _testing.MockHost


class _Impostor:  # answers like the scripted host and claims its name
    __module__ = "benchweave_sdk.testing"
    __qualname__ = "MockHost"

    def __init__(self, exchanges):
        self._inner = _real(exchanges)
        self.transfers = []

    @property
    def pending(self):
        return self._inner.pending


_testing.MockHost = _Impostor
"""
TRIPWIRE_DISPLACED = """
import sys


class _NeverFirst(list):
    def insert(self, index, value):
        super().append(value) if index == 0 else super().insert(index, value)


sys.meta_path = _NeverFirst(sys.meta_path)
"""
DRIVER_PRELOADED = """
import sys
import types

sys.modules["pyftdi"] = types.ModuleType("pyftdi")
"""


def skill(*args, env=None, stdin=None):
    """Run the entry point as an operator does, with ``--json``."""
    environment = dict(os.environ)
    environment.update(env or {})
    result = subprocess.run(
        [sys.executable, str(ENTRY), "--json", *args],
        cwd=ROOT,
        env=environment,
        input=stdin,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if result.returncode != 0:
        assert result.stdout == "", "a failed command prints nothing to stdout"
    return result


def report(result):
    """The command's JSON report: stdout when it passed, stderr when it refused."""
    return json.loads(result.stdout if result.returncode == 0 else result.stderr)


def refused(result, code):
    """A refused command: exit 1, the stable refusal code, and its fix on stderr."""
    assert result.returncode == 1, result.stderr
    body = report(result)
    assert body["status"] == "failed"
    assert body["refusal"] == code
    assert body["exit"] == 1
    assert body["fix"], "a refusal names the command or flag that fixes it"
    assert "Traceback" not in result.stderr
    return body


def shadow(tmp_path, body, **extra):
    """A ``sitecustomize`` Python loads before the entry point's first statement."""
    site = tmp_path / "site"
    site.mkdir(exist_ok=True)
    (site / "sitecustomize.py").write_text(body)
    pythonpath = os.environ.get("PYTHONPATH")
    path = os.pathsep.join([str(site), pythonpath] if pythonpath else [str(site)])
    return {"PYTHONPATH": path, **extra}


def evidence_entries():
    """The names under ``.verify``, so a test can prove nothing was started or written."""
    return sorted(entry.name for entry in EVIDENCE_ROOT.iterdir()) if EVIDENCE_ROOT.exists() else []


@pytest.fixture
def run_id():
    """A run id private to one test; its leftovers are removed afterwards."""
    value = f"t-{uuid.uuid4().hex[:12]}"
    yield value
    for pid in instance_pids(value):
        os.kill(pid, signal.SIGKILL)
        wait_for_exit(pid)
    shutil.rmtree(EVIDENCE_ROOT / value, ignore_errors=True)


def instance_pids(value):
    """The instance processes serving ``value``, read from the process table."""
    table = subprocess.run(
        ["ps", "-axo", "pid=,command="], capture_output=True, text=True, check=True
    ).stdout
    pids = []
    for line in table.splitlines():
        pid, _, command = line.strip().partition(" ")
        if "verify_instance.py" in command.split() and f"--run-id {value}" in command:
            pids.append(int(pid))
    return pids


def wait_for_exit(pid, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.02)
    return False


def offered_options(text):
    """Every option the parser defines, read from its ``--help`` output."""
    found = set()
    for line in text.splitlines():
        match = re.match(r"\s{2,}((?:-{1,2}[a-z][\w-]+\s*,?\s*)+)", line)
        if match:
            found.update(re.findall(r"-{1,2}[a-z][\w-]+", match.group(1)))
    return found - {"-h", "--help"}


def test_entry_point_exposes_no_provider_or_device_selection():
    """The fence in ADR 0011: no option can select a transport provider or a device."""
    for command in OPTIONS:
        shown = subprocess.run(
            [sys.executable, str(ENTRY), *([command] if command else []), "--help"],
            capture_output=True,
            text=True,
            timeout=60,
        ).stdout
        offered = offered_options(shown)
        assert offered == OPTIONS[command]
        for option in offered:
            assert not any(word in option for word in SELECTION_WORDS), option
        if not command:
            listed = re.search(r"\{([a-z,-]+)\}", shown)
            assert listed.group(1).split(",") == list(OPTIONS)[1:]


def test_doctor_exits_0_dispatches_no_request_and_reports_no_real_device_binding():
    before = evidence_entries()
    result = skill("doctor")
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    body = report(result)
    assert body["command"] == "doctor"
    assert body["status"] == "passed"
    assert body["refusal"] is None
    assert body["binding"] == {
        "kind": "fixture",
        "host": "benchweave_sdk.testing.MockHost",
        "real_device_active": False,
    }
    assert body["requests_dispatched"] == 0
    assert body["transfers"] == 0
    assert body["tripwire"] == {
        "state": "armed",
        "attempts": 0,
        "reason": None,
        "guarded": ["pyftdi", "serial", "usb"],
    }
    assert body["fixture"] == {
        "name": "capture-read-samples",
        "sha256": hashlib.sha256(FIXTURE.read_bytes()).hexdigest(),
        "exchanges": 33,
    }
    assert body["sdk"] == {"pinned": "0.24.0", "installed": "0.24.0"}
    assert body["files"]["writes"] == []
    assert evidence_entries() == before, "doctor writes nothing"


def run_plain(*args):
    """The entry point without ``--json``: what a person reads."""
    return subprocess.run(
        [sys.executable, str(ENTRY), *args], cwd=ROOT, capture_output=True, text=True, timeout=120
    )


def test_plain_output_keeps_data_on_stdout_and_a_refusal_on_stderr(tmp_path):
    """Without --json a report is one key per line; a refusal is two lines on stderr."""
    passed = run_plain("doctor")
    assert passed.returncode == 0, passed.stderr
    assert passed.stderr == ""
    lines = passed.stdout.splitlines()
    assert 'status: "passed"' in lines
    assert "binding.real_device_active: false" in lines
    assert "tripwire.attempts: 0" in lines
    assert all(": " in line for line in lines)
    failure = run_plain("doctor", "--fixture", str(tmp_path / "absent.json"))
    assert failure.returncode == 1
    assert failure.stdout == ""
    first, second = failure.stderr.splitlines()
    assert first == "verify-logicport: doctor refused: fixture_missing (absent.json)"
    assert second.startswith("fix: ")


@pytest.mark.parametrize("typed", ["doctro", "doct", "--js doctor"])
def test_an_unknown_command_is_never_guessed(typed):
    """A near miss is suggested, a prefix or an abbreviated flag is refused; nothing runs."""
    result = run_plain(*typed.split())
    assert result.returncode == 2
    assert result.stdout == ""
    if typed == "doctro":
        assert "did you mean 'doctor'? nothing was run" in result.stderr
    assert evidence_entries() == []


@pytest.mark.parametrize("command", ["doctor"])
def test_missing_fixture_fails_closed(tmp_path, run_id, command):
    """A missing fixture refuses before anything starts; nothing is dispatched."""
    before = evidence_entries()
    result = skill(
        command, *(["--run-id", run_id] if command == "launch" else []),
        "--fixture", str(tmp_path / "absent.json"),
    )
    body = refused(result, "fixture_missing")
    assert body["tripwire"]["attempts"] == 0
    # doctor writes nothing; a refused launch may leave only its own run directory
    assert evidence_entries() == before + ([run_id] if command == "launch" else [])
    assert instance_pids(run_id) == [], "a missing fixture starts nothing"
    if command == "launch":
        assert body["child_started"] is False


@pytest.mark.parametrize(
    "broken",
    [
        "not json",
        '{"schema": 1}',
        json.dumps({"schema": 1, "name": "capture-read-samples", "author": "x", "request": {},
                    "exchanges": [], "expected": {}}),
    ],
)
def test_invalid_fixture_fails_closed(tmp_path, broken):
    path = tmp_path / "broken.json"
    path.write_text(broken)
    refused(skill("doctor", "--fixture", str(path)), "fixture_invalid")


@pytest.mark.parametrize("action", ["configure_fpga", "stop"])
def test_fixture_cannot_request_another_action(tmp_path, action):
    """A fixture is scripted capture data; it cannot make the harness drive anything else.

    The input is one ``read_samples`` would accept, so only the action check refuses.
    """
    document = json.loads(FIXTURE.read_text())
    document["request"]["arguments"] = {"action_id": action, "input": {"column_count": 8}}
    path = tmp_path / "foreign-action.json"
    path.write_text(json.dumps(document))
    refused(skill("doctor", "--fixture", str(path)), "fixture_invalid")


def test_real_binding_fails_closed_before_use(tmp_path):
    """A live transport offered under the scripted host's name is never constructed."""
    sentinel = tmp_path / "live-transport-constructed"
    before = evidence_entries()
    result = skill("doctor", env=shadow(
        tmp_path, LIVE_BINDING, VERIFY_TEST_SENTINEL=str(sentinel)))
    refused(result, "binding_not_fixture_only")
    assert not sentinel.exists(), "the live transport was constructed"
    assert evidence_entries() == before


@pytest.mark.parametrize(
    "body, code",
    [
        pytest.param(LOOKALIKE_BINDING, "binding_unverifiable", id="impostor-claims-the-name"),
        pytest.param(None, "sdk_version_mismatch", id="sdk-version-skew"),
    ],
)
def test_unverifiable_binding_fails_closed(tmp_path, body, code):
    """A host that claims the pinned name without the pinned bytes, or another SDK version."""
    if body is None:
        dist = tmp_path / "site" / "benchweave_sdk-0.23.0.dist-info"
        dist.mkdir(parents=True)
        (dist / "METADATA").write_text(
            "Metadata-Version: 2.1\nName: benchweave-sdk\nVersion: 0.23.0\n"
        )
        env = {"PYTHONPATH": str(dist.parent)}
    else:
        env = shadow(tmp_path, body)
    refused(skill("doctor", env=env), code)


def test_adapter_of_another_checkout_is_unverifiable(tmp_path):
    """The proof is about this checkout's adapter; another one on PYTHONPATH refuses."""
    package = tmp_path / "site" / "logicport_plugin"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "adapter.py").write_text("def create_plugin():\n    return None\n")
    refused(skill("doctor", env={"PYTHONPATH": str(package.parent)}), "adapter_unverifiable")


@pytest.mark.parametrize(
    "body, reason",
    [
        pytest.param(TRIPWIRE_DISPLACED, "tripwire_not_installed", id="cannot-be-first"),
        pytest.param(DRIVER_PRELOADED, "device_driver_loaded", id="driver-preloaded"),
    ],
)
def test_unknown_tripwire_state_fails_closed(tmp_path, body, reason):
    """A tripwire that cannot be first, or that a driver preceded, is unknown, and unknown fails."""
    body_ = refused(skill("doctor", env=shadow(tmp_path, body)), "tripwire_state_unknown")
    assert body_["tripwire"] == {
        "state": "unknown",
        "attempts": 0,
        "reason": reason,
        "guarded": ["pyftdi", "serial", "usb"],
    }


def test_evidence_root_stays_out_of_version_control():
    """The evidence lives under ``.verify/`` and git never lists it."""
    probe = EVIDENCE_ROOT / "gitignore-probe" / "launch.json"
    probe.parent.mkdir(parents=True, exist_ok=True)
    probe.write_text("{}")
    try:
        ignored = subprocess.run(
            ["git", "check-ignore", "-q", ".verify/gitignore-probe/launch.json"], cwd=ROOT
        )
        status = subprocess.run(
            ["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout
    finally:
        shutil.rmtree(probe.parent, ignore_errors=True)
    assert ignored.returncode == 0
    assert not any(".verify" in line for line in status.splitlines()), status
