# author: Stephen Eaton
"""Proving tests for the verify-logicport skill (ADR 0011, issue #11).

Every test drives the skill's entry point the way an operator does: a
subprocess with the documented command line, the pinned SDK's scripted
``MockHost`` and the real plugin adapter. No test reaches the adapter or the
host through an internal setter. Where a test needs a tampered or live
environment it puts a ``sitecustomize`` on ``PYTHONPATH``; the command line
never changes.

A run binds its control socket under its checkout, and that path must fit
100 bytes. The runs therefore launch from a short checkout of their own
(``launch_checkout``), whatever depth this suite's own checkout sits at.

The LogicPort is real hardware. Nothing here opens, probes or enumerates a
device. The only device-open attempts are the tripwire control's synthetic
ones, and the harness must refuse them inside its own instance.
"""

import ast
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import time
import types
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / ".claude" / "skills" / "verify-logicport"
#: Where the entry point sits inside a checkout.
ENTRY_PATH = SKILL.relative_to(ROOT) / "helpers" / "verify_logicport.py"
FIXTURE = SKILL / "fixtures" / "capture-read-samples.json"
MANIFEST = "manifest.json"
TIMES = ("recorded_at", "created_at", "started_at")

#: Where the suite drives the skill from: the checkout, its entry point and
#: its evidence root. ``launch_checkout`` moves all three to a short checkout.
CHECKOUT = ROOT
ENTRY = ROOT / ENTRY_PATH
EVIDENCE_ROOT = ROOT / ".verify"

#: The whole option surface of the entry point. A provider or device would
#: need an option, an environment variable or a config key to be selected.
OPTIONS = {
    "": {"--json", "--verbose"},
    "doctor": {"--fixture"},
    "launch": {"--run-id", "--fixture"},
    "drive": {"--run-id", "--feature"},
    "tripwire-control": {"--run-id"},
    "cleanup": {"--run-id"},
}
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
ARMED = {"state": "armed", "attempts": 0, "reason": None, "guarded": ["pyftdi", "serial", "usb"]}
IDENTIFY = {
    "status": "ok",
    "manufacturer": "Intronix",
    "model": "LogicPort",
    "source": "commissioned",
}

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


def skill_in(checkout, *args, env=None, stdin=None, umask=None):
    """The entry point of a checkout's copy of the skill bytes, run from that checkout."""
    return subprocess.run(
        [sys.executable, str(checkout / ENTRY_PATH), "--json", *args],
        cwd=checkout,
        env={**os.environ, **(env or {})},
        input=stdin,
        capture_output=True,
        text=True,
        timeout=120,
        **({"umask": umask} if umask is not None else {}),
    )


def skill(*args, **kwargs):
    """Run the entry point as an operator does, with ``--json``: from the launch checkout."""
    result = skill_in(CHECKOUT, *args, **kwargs)
    if result.returncode != 0:
        assert result.stdout == "", "a failed command prints nothing to stdout"
    return result


def report(result):
    """The command's JSON report: stdout when it passed, stderr when it refused."""
    return json.loads(result.stdout if result.returncode == 0 else result.stderr)


def refused(result, code):
    """A refused command: exit 1, the stable refusal code, its version and its fix on stderr."""
    assert result.returncode == 1, result.stderr
    body = report(result)
    assert body["status"] == "failed"
    assert body["refusal"] == code
    assert body["exit"] == 1
    assert body["skill"] == {"name": "verify-logicport", "version": "1.0.0"}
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


def instance_pids(run_id=None):
    """The instance processes this checkout started, read from the process table.

    With ``run_id``, only the one serving that run.
    """
    table = subprocess.run(
        ["ps", "-axo", "pid=,command="], capture_output=True, text=True, check=True
    ).stdout
    pids = []
    for line in table.splitlines():
        pid, _, command = line.strip().partition(" ")
        words = command.split()
        if (
            words[:1] == [sys.executable]
            and any(word.endswith("/verify_instance.py") for word in words[1:3])
            and (run_id is None or f"--run-id {run_id}" in command)
        ):
            pids.append(int(pid))
    return pids


@pytest.fixture(autouse=True)
def no_run_left_behind():
    """Every test leaves no run directory and no instance behind it, whatever it asserts.

    The public cleanup stops an instance a failing test left serving. The
    process table is the last check: an instance outlives its run directory
    when a test removes the directory itself.
    """
    runs, instances = set(evidence_entries()), set(instance_pids())
    yield
    for name in sorted(set(evidence_entries()) - runs):
        if (EVIDENCE_ROOT / name / MANIFEST).is_file():
            subprocess.run(
                [sys.executable, str(ENTRY), "cleanup", "--run-id", name],
                cwd=CHECKOUT,
                capture_output=True,
                timeout=180,
            )
        shutil.rmtree(EVIDENCE_ROOT / name, ignore_errors=True)
    strays = sorted(set(instance_pids()) - instances)
    for pid in strays:
        os.kill(pid, signal.SIGKILL)
    assert not strays, f"instances left running: {strays}"


@pytest.fixture
def run_id():
    """A run id private to one test."""
    return f"t-{uuid.uuid4().hex[:12]}"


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
    assert body["tripwire"] == ARMED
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
        [sys.executable, str(ENTRY), *args], cwd=CHECKOUT, capture_output=True, text=True,
        timeout=120,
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
    assert first == "verify-logicport 1.0.0: doctor refused: fixture_missing (absent.json)"
    assert second.startswith("fix: ")


@pytest.mark.parametrize("typed", ["doctro", "doct", "--js doctor"])
def test_an_unknown_command_is_never_guessed(typed):
    """A near miss is suggested, a prefix or an abbreviated flag is refused; nothing runs."""
    before = evidence_entries()
    result = run_plain(*typed.split())
    assert result.returncode == 2
    assert result.stdout == ""
    if typed == "doctro":
        assert "did you mean 'doctor'? nothing was run" in result.stderr
    assert evidence_entries() == before


@pytest.mark.parametrize("command", ["doctor", "launch"])
def test_missing_fixture_fails_closed(tmp_path, run_id, command):
    """A missing fixture refuses before anything starts and before anything is written."""
    before = evidence_entries()
    result = skill(
        command, *(["--run-id", run_id] if command == "launch" else []),
        "--fixture", str(tmp_path / "absent.json"),
    )
    body = refused(result, "fixture_missing")
    assert body["tripwire"]["attempts"] == 0
    assert evidence_entries() == before, "a missing fixture writes nothing"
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


@pytest.mark.parametrize("command", ["doctor", "launch"])
def test_real_binding_fails_closed_before_use(tmp_path, run_id, command):
    """A live transport offered under the scripted host's name is never constructed."""
    sentinel = tmp_path / "live-transport-constructed"
    before = evidence_entries()
    result = skill(
        command, *(["--run-id", run_id] if command == "launch" else []),
        env=shadow(tmp_path, LIVE_BINDING, VERIFY_TEST_SENTINEL=str(sentinel)),
    )
    body = refused(result, "binding_not_fixture_only")
    assert not sentinel.exists(), "the live transport was constructed"
    assert instance_pids(run_id) == []
    if command == "launch":
        assert body["child_started"] is False
        # The refused launch leaves its record, and nothing else beside the manifest.
        assert without_times(record(run_id, "launch.json")) == {
            "schema": 1,
            "run_id": run_id,
            "command": "launch",
            "status": "failed",
            "refusal": "binding_not_fixture_only",
            "child_started": False,
            "doctor": None,
            "identify": None,
            "child": None,
            "tripwire": ARMED,
        }
        assert sorted(entry.name for entry in (EVIDENCE_ROOT / run_id).iterdir()) == [
            "launch.json", "manifest.json",
        ]
    else:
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


def record(run_id, name):
    return json.loads((EVIDENCE_ROOT / run_id / name).read_text())


def without_times(value):
    """A record with its timestamps removed, so it can be compared exactly."""
    if isinstance(value, dict):
        return {key: without_times(item) for key, item in value.items() if key not in TIMES}
    if isinstance(value, list):
        return [without_times(item) for item in value]
    return value


def mode(path):
    return stat.S_IMODE(path.lstat().st_mode)


def digests(run_id):
    """Name and digest of every regular file in the run directory."""
    return {
        entry.name: hashlib.sha256(entry.read_bytes()).hexdigest()
        for entry in sorted((EVIDENCE_ROOT / run_id).iterdir())
        if entry.is_file()
    }


def launched(run_id, *args, **kwargs):
    """A run with its instance ready, through the public launch."""
    result = skill("launch", "--run-id", run_id, *args, **kwargs)
    assert result.returncode == 0, result.stderr
    return report(result)


def rewrite_manifest(run_id, change):
    path = EVIDENCE_ROOT / run_id / "manifest.json"
    manifest = json.loads(path.read_text())
    change(manifest)
    path.write_text(json.dumps(manifest))


def test_launch_reports_ready_only_after_open_and_the_static_identify(run_id):
    """AC-1: ready means the adapter opened and the static identify answered against the mock."""
    body = launched(run_id)
    pid = body["child"]["pid"]
    assert body["status"] == "ready"
    assert body["run_id"] == run_id
    assert body["device_open_attempts"] == 0
    assert instance_pids(run_id) == [pid]
    ready = without_times(record(run_id, "ready.json"))
    assert ready == {
        "schema": 1,
        "run_id": run_id,
        "pid": pid,
        "adapter_opened": True,
        "identify": IDENTIFY,
        "requests_dispatched": 0,
        "transfers": 0,
        "scripted": 33,
        "pending": 33,
        "tripwire": ARMED,
    }
    launch = without_times(record(run_id, "launch.json"))
    headroom = launch["doctor"].pop("control_socket")["headroom_bytes"]
    # The room depends on the launch checkout's path. The boundary tests pin the
    # number where a fixture fixes that length.
    assert headroom > 0
    assert launch == {
        "schema": 1,
        "run_id": run_id,
        "command": "launch",
        "status": "ready",
        "refusal": None,
        "child_started": True,
        "doctor": {
            "sdk": {"pinned": "0.24.0", "installed": "0.24.0"},
            "fixture": {
                "name": "capture-read-samples",
                "sha256": hashlib.sha256(FIXTURE.read_bytes()).hexdigest(),
                "exchanges": 33,
            },
            "binding": {
                "kind": "fixture",
                "host": "benchweave_sdk.testing.MockHost",
                "real_device_active": False,
            },
            "adapter": {"entry": "logicport_plugin.adapter.create_plugin"},
            "requests_dispatched": 0,
            "transfers": 0,
        },
        "identify": IDENTIFY,
        "child": {
            "pid": pid,
            "ppid": launch["child"]["ppid"],
            "state": "ready",
            "instance_sha256": hashlib.sha256(
                (SKILL / "helpers" / "verify_instance.py").read_bytes()
            ).hexdigest(),
        },
        "tripwire": ARMED,
    }
    manifest = record(run_id, "manifest.json")
    assert manifest["owner"]["uid"] == os.getuid()
    assert manifest["skill"] == {"name": "verify-logicport", "version": "1.0.0"}
    assert manifest["sdk_pin"] == "0.24.0"
    assert manifest["binding"] == {
        "kind": "fixture",
        "host": "benchweave_sdk.testing.MockHost",
        "fixture": "capture-read-samples",
        "fixture_sha256": hashlib.sha256(FIXTURE.read_bytes()).hexdigest(),
    }
    assert manifest["child"]["pid"] == pid
    assert manifest["child"]["state"] == "ready"


def socket_path(checkout, run_id):
    """The control socket a run binds under ``checkout``, as the bytes the kernel must fit."""
    return os.fsencode(f"{checkout}/.verify/{run_id}/ctl")


def make_checkout() -> Path:
    """A unique path 24 bytes long that holds this checkout's skill bytes as a checkout.

    The copy carries ``pyproject.toml`` and the skill. ``src/logicport_plugin``
    is a symlink to this checkout's, because the adapter is imported from this
    checkout's environment and the harness refuses another checkout's.
    """
    base = Path("/tmp").resolve()
    name = ("lp" + uuid.uuid4().hex[:6]).ljust(23 - len(str(base)), "-")
    root = base / name
    root.mkdir()
    shutil.copytree(
        SKILL, root / SKILL.relative_to(ROOT), ignore=shutil.ignore_patterns("__pycache__")
    )
    shutil.copy2(ROOT / "pyproject.toml", root / "pyproject.toml")
    (root / "src").mkdir()
    (root / "src" / "logicport_plugin").symlink_to(ROOT / "src" / "logicport_plugin")
    return root


def remove_checkout(root: Path) -> None:
    """Take a checkout down through the public cleanup. A failure is reported, not buried.

    A cleanup that refuses leaves the checkout where it is, with the run it
    would not certify, and fails the test that owns the checkout.
    """
    for run in sorted((root / ".verify").glob("*")):
        cleaned = skill_in(root, "cleanup", "--run-id", run.name)
        assert cleaned.returncode == 0, f"cleanup of {run.name} in {root} refused:\n{cleaned.stderr}"
    shutil.rmtree(root)


@pytest.fixture(scope="module", autouse=True)
def launch_checkout():
    """The module's runs launch from one short checkout, whatever depth this suite's own sits at.

    A run binds its control socket at ``<checkout>/.verify/<run-id>/ctl``, and
    the path must fit 100 bytes. The checkout this suite lives in can be as
    deep as an agent worktree, so the module copies the skill bytes to a
    unique 24-byte path and drives them there. The tests that need a
    geometry of their own take a ``short_checkout``.
    """
    root = make_checkout()
    # The module's helpers read these names when they run.
    module = sys.modules[__name__]
    module.CHECKOUT, module.ENTRY = root, root / ENTRY_PATH
    module.EVIDENCE_ROOT = root / ".verify"
    try:
        yield root
    finally:
        module.CHECKOUT, module.ENTRY = ROOT, ROOT / ENTRY_PATH
        module.EVIDENCE_ROOT = ROOT / ".verify"
        remove_checkout(root)


@pytest.fixture
def short_checkout():
    """This checkout's skill bytes at a path 24 bytes long, so a run id's room is known.

    The room a run id has depends on the length of the checkout's path. A minted
    id is 23 characters: from a path of 65 bytes the default launch refuses.
    From a path under 23 bytes the room is more than the 64 characters of the
    longest legal run id, so the headroom's upper calibration is true only
    where the path is at least that long.
    """
    root = make_checkout()
    try:
        yield root
    finally:
        remove_checkout(root)


def test_a_minted_run_keeps_its_evidence_private_under_a_permissive_umask(short_checkout):
    """AC-4 evidence rules: ``.verify/<run-id>/`` is 0700 at creation and its files 0600.

    The id is the one the entry point mints, in a checkout whose path length the
    fixture fixed. A deep worktree cannot fit a minted id, and a supplied
    ``--run-id`` would not exercise the minting this test is about.
    """
    result = skill_in(short_checkout, "launch", umask=0)
    assert result.returncode == 0, result.stderr
    body = report(result)
    run_id = body["run_id"]
    assert re.fullmatch(r"\d{8}t\d{6}z-[0-9a-f]{6}", run_id)
    headroom = body["doctor"]["control_socket"]["headroom_bytes"]
    assert 0 < headroom <= 64, "the room of a checkout whose path the fixture fixed"
    run_dir = short_checkout / ".verify" / run_id
    assert mode(run_dir) == 0o700
    for name in ("manifest.json", "launch.json", "ready.json"):
        assert mode(run_dir / name) == 0o600
    assert mode(run_dir / "ctl") == 0o700, "the control socket is owner-only too"
    assert json.loads((run_dir / "manifest.json").read_text())["owner"]["uid"] == os.getuid()
    assert body["evidence_dir"] == f".verify/{run_id}"
    assert skill_in(short_checkout, "cleanup", "--run-id", run_id).returncode == 0


def test_a_run_id_as_long_as_the_headroom_binds_a_path_of_exactly_100_bytes(short_checkout):
    """AC-3 (#21): ``headroom_bytes`` counts both separators around the run id.

    An id as long as the reported room binds a control socket of exactly 100
    bytes, the stated budget.
    """
    room = 100 - len(socket_path(short_checkout, ""))
    run_id = "b" * room
    result = skill_in(short_checkout, "launch", "--run-id", run_id)
    assert result.returncode == 0, result.stderr
    assert report(result)["doctor"]["control_socket"]["headroom_bytes"] == room
    socket = short_checkout / ".verify" / run_id / "ctl"
    assert len(os.fsencode(str(socket))) == 100
    assert stat.S_ISSOCK(socket.lstat().st_mode), "the instance bound it"
    assert skill_in(short_checkout, "cleanup", "--run-id", run_id).returncode == 0


def test_a_run_id_one_byte_past_the_headroom_is_refused_before_anything_starts(short_checkout):
    """AC-4 (#21): one byte over is a clean refusal, where the kernel would still bind.

    macOS takes 103 bytes of socket path and Linux 107, so a launch that asked
    only the kernel would start here. The refusal comes first: no run
    directory, no socket and no child.
    """
    room = 100 - len(socket_path(short_checkout, ""))
    run_id = "b" * (room + 1)
    body = refused(
        skill_in(short_checkout, "launch", "--run-id", run_id), "control_socket_path_too_long"
    )
    assert body["child_started"] is False
    assert not (short_checkout / ".verify" / run_id).exists()
    assert instance_pids(run_id) == []


def test_the_module_launches_from_a_checkout_with_room_for_a_minted_run():
    """#21: the suite does not depend on its checkout's path length: its runs bind under a short one.

    An 80-byte checkout has no room for a legal run id, so a launch there
    refuses. CI's own checkout is short enough to hide that, so no other test
    can tell if a launch moves back into the real checkout: this one goes red.
    """
    result = skill("launch")
    assert result.returncode == 0, result.stderr
    run_id = report(result)["run_id"]
    socket = EVIDENCE_ROOT / run_id / "ctl"
    assert stat.S_ISSOCK(socket.lstat().st_mode), "a minted launch bound its control socket"
    assert len(os.fsencode(str(socket))) <= 100
    assert not EVIDENCE_ROOT.is_relative_to(ROOT), "the runs bind outside the real checkout"
    assert skill("cleanup", "--run-id", run_id).returncode == 0


def test_remove_checkout_fails_the_test_and_leaves_the_checkout_when_a_cleanup_refuses(run_id):
    """#24: a cleanup that refuses fails the test and the checkout stays where it is.

    The run has no manifest, so the public cleanup refuses it and no instance
    starts. The checkout is this test's own. Both fixtures tear down through
    the same helper, so a refusing run in a fixture's checkout errors that
    test at teardown and pins nothing.

    PIN (issue #24): not red-then-green evidence. It guards behaviour that
    already held when this test was written (PR #23). The helper mutations
    that kill it are recorded on the pull request that closes #24.
    """
    root = make_checkout()
    try:
        (root / ".verify").mkdir(mode=0o700)
        (root / ".verify" / run_id).mkdir(mode=0o700)
        refusal = skill_in(root, "cleanup", "--run-id", run_id)
        refused(refusal, "ownership_unverifiable")
        # Any exception fails the owning test, so its type is the helper's to choose.
        with pytest.raises((Exception, pytest.fail.Exception)) as caught:
            remove_checkout(root)
        # pytest indents every line of an assert's message but the first.
        failure = [line.strip() for line in str(caught.value).splitlines()]
        stderr = [line.strip() for line in refusal.stderr.splitlines()]
        assert run_id in failure[0], "the failure names the run"
        assert failure[1 : 1 + len(stderr)] == stderr, "the failure carries the refusal's stderr"
        assert root.is_dir(), "a refused cleanup leaves the checkout where it is"
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_remove_checkout_cleans_the_runs_then_removes_the_checkout(run_id):
    """#24: when no cleanup refuses, the helper returns and the checkout is gone.

    The checkout holds a run whose instance is serving. A removal that
    skipped the cleanup would leave that instance behind, and an empty
    checkout would pass without the helper cleaning anything.

    PIN (issue #24): not red-then-green evidence. It guards behaviour that
    already held when this test was written (PR #23). The helper mutations
    that kill it are recorded on the pull request that closes #24.
    """
    root = make_checkout()
    try:
        launch = skill_in(root, "launch", "--run-id", run_id)
        assert launch.returncode == 0, launch.stderr
        remove_checkout(root)
        assert not root.exists(), "the checkout is gone"
        assert instance_pids(run_id) == [], "the helper stopped the instance through the public cleanup"
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.mark.parametrize("bad", ["../escape", "SHORT", "x", "a" * 80, "has/slash", "has.dot"])
def test_a_run_id_that_is_not_a_plain_name_is_refused(bad):
    before = evidence_entries()
    body = refused(skill("launch", "--run-id", bad), "run_id_invalid")
    assert body["child_started"] is False
    assert evidence_entries() == before


def test_launch_refuses_to_start_a_second_instance_for_a_run(run_id):
    pid = launched(run_id)["child"]["pid"]
    before = digests(run_id)
    body = refused(skill("launch", "--run-id", run_id), "run_already_launched")
    assert body["child_started"] is False
    assert instance_pids(run_id) == [pid]
    assert digests(run_id) == before


def test_launch_does_not_report_ready_when_the_instance_cannot_start(tmp_path, run_id):
    """A run whose launch was refused can be launched again; an instance with no lock fails it."""
    refused(
        skill(
            "launch",
            "--run-id",
            run_id,
            env=shadow(tmp_path, LIVE_BINDING, VERIFY_TEST_SENTINEL=str(tmp_path / "sentinel")),
        ),
        "binding_not_fixture_only",
    )
    with open(EVIDENCE_ROOT / run_id / "instance.lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        body = refused(skill("launch", "--run-id", run_id), "instance_lock_held")
    assert body["child_started"] is True
    assert instance_pids(run_id) == []
    launch = without_times(record(run_id, "launch.json"))
    assert launch["status"] == "failed"
    assert launch["refusal"] == "instance_lock_held"
    assert launch["identify"] is None
    assert launch["child"]["state"] == "failed"
    assert without_times(record(run_id, "manifest.json"))["child"]["state"] == "failed"
    assert without_times(record(run_id, "instance-failed.json")) == {
        "schema": 1,
        "run_id": run_id,
        "stage": "lock",
        "refusal": "instance_lock_held",
        "tripwire": ARMED,
    }
    assert skill("cleanup", "--run-id", run_id).returncode == 0


def test_cleanup_closes_the_adapter_reaps_the_child_and_keeps_the_evidence(run_id):
    """AC-4: no process remains, the adapter closed, and every earlier record is intact."""
    pid = launched(run_id)["child"]["pid"]
    before = digests(run_id)
    result = skill("cleanup", "--run-id", run_id)
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    body = report(result)
    assert body["status"] == "cleaned"
    assert body["child"] == {"pid": pid, "exited": True, "stop": "request"}
    assert body["device_open_attempts"] == 0
    run_dir = EVIDENCE_ROOT / run_id
    assert instance_pids(run_id) == []
    assert wait_for_exit(pid)
    assert mode(run_dir) == 0o700
    assert without_times(record(run_id, "close.json")) == {
        "schema": 1,
        "run_id": run_id,
        "status": "closed",
        "reason": "stop",
        "adapter_closed": True,
        "transport_closed": True,
        "tripwire": ARMED,
    }
    assert without_times(record(run_id, "cleanup.json")) == {
        "schema": 1,
        "run_id": run_id,
        "command": "cleanup",
        "status": "cleaned",
        "refusal": None,
        "ownership": "verified",
        "child": {"pid": pid, "exited": True, "stop": "request"},
        "evidence": {
            "survived": True,
            "records": ["close.json", "launch.json", "manifest.json", "ready.json"],
        },
        "run": {"tripwire": "armed", "attempts": 0},
        "tripwire": ARMED,
    }
    after = digests(run_id)
    assert set(after) == set(before) | {"cleanup.json", "close.json"}
    assert {name: after[name] for name in before} == before, "cleanup alters no earlier evidence"
    assert sorted(entry.name for entry in run_dir.iterdir()) == [
        "cleanup.json", "close.json", "instance.lock", "launch.json", "manifest.json", "ready.json",
    ]
    assert all(mode(run_dir / name) == 0o600 for name in after)


@pytest.mark.parametrize(
    "tamper, code",
    [
        pytest.param(
            lambda manifest: manifest["child"].__setitem__("pid", os.getpid()),
            "ownership_mismatch",
            id="child-pid-is-another-live-process",
        ),
        pytest.param(
            lambda manifest: manifest["owner"].__setitem__("uid", os.getuid() + 1),
            "ownership_mismatch",
            id="another-owner",
        ),
        pytest.param(
            lambda manifest: manifest.__setitem__("run_id", manifest["run_id"] + "-copy"),
            "ownership_mismatch",
            id="manifest-of-another-run",
        ),
        pytest.param("unlink", "ownership_unverifiable", id="manifest-missing"),
        pytest.param("truncate", "ownership_unverifiable", id="manifest-corrupt"),
        pytest.param(0o755, "ownership_unverifiable", id="run-directory-not-private"),
    ],
)
def test_cleanup_refuses_ownership_it_cannot_verify_and_deletes_nothing(run_id, tamper, code):
    pid = launched(run_id)["child"]["pid"]
    run_dir = EVIDENCE_ROOT / run_id
    path = run_dir / "manifest.json"
    saved = path.read_bytes()
    if tamper == "unlink":
        path.unlink()
    elif tamper == "truncate":
        path.write_bytes(saved[:30])
    elif isinstance(tamper, int):
        run_dir.chmod(tamper)
    else:
        rewrite_manifest(run_id, tamper)
    touched = digests(run_id)
    refused(skill("cleanup", "--run-id", run_id), code)
    assert digests(run_id) == touched, "a refused cleanup writes and deletes nothing"
    assert mode(run_dir) == (tamper if isinstance(tamper, int) else 0o700)
    assert instance_pids(run_id) == [pid], "a refused cleanup stops nothing"
    if isinstance(tamper, int):
        run_dir.chmod(0o700)
    else:
        path.write_bytes(saved)
    assert skill("cleanup", "--run-id", run_id).returncode == 0


def test_cleanup_refuses_a_run_it_cannot_find():
    before = evidence_entries()
    refused(skill("cleanup", "--run-id", "t-absent-00000000"), "ownership_unverifiable")
    assert evidence_entries() == before


def test_cleanup_does_not_signal_an_instance_that_does_not_answer(run_id):
    """Cleanup never signals: an instance that cannot be asked is named and left alone."""
    pid = launched(run_id)["child"]["pid"]
    before = digests(run_id)
    os.kill(pid, signal.SIGSTOP)
    try:
        body = refused(skill("cleanup", "--run-id", run_id), "instance_unresponsive")
        assert body["child"]["pid"] == pid
    finally:
        os.kill(pid, signal.SIGCONT)
    assert digests(run_id) == before
    assert instance_pids(run_id) == [pid]
    assert skill("cleanup", "--run-id", run_id).returncode == 0


def test_an_instance_that_died_without_closing_leaves_the_tripwire_state_unknown(run_id):
    """No close record means no final tripwire state; the run cannot be certified clean."""
    pid = launched(run_id)["child"]["pid"]
    os.kill(pid, signal.SIGKILL)
    assert wait_for_exit(pid)
    result = skill("cleanup", "--run-id", run_id)
    assert result.returncode == 1, result.stderr
    body = report(result)
    assert body["status"] == "failed"
    assert body["refusal"] == "tripwire_state_unknown"
    assert body["child"] == {"pid": pid, "exited": True, "stop": "already_exited"}
    assert not (EVIDENCE_ROOT / run_id / "close.json").exists()


def test_tripwire_control_catches_a_synthetic_device_open_before_any_access(run_id):
    """The deliberate attempt is made inside the run's own instance and refused at the boundary.

    The last two attempts call the pinned SDK's own device-open functions with synthetic
    endpoints. Their ``origin`` shows where the tripwire stopped them: the driver load each
    opener executes before anything else.
    """
    pid = launched(run_id)["child"]["pid"]
    result = skill("tripwire-control", "--run-id", run_id)
    assert result.returncode == 0, result.stderr
    body = report(result)
    assert body["status"] == "caught"
    assert body["device_open_attempts"] == 4
    assert instance_pids(run_id) == [pid], "the same instance is still serving, still armed"
    control = without_times(record(run_id, "tripwire-control.json"))
    armed = {**ARMED, "attempts": 4}
    assert control == {
        "schema": 1,
        "run_id": run_id,
        "status": "caught",
        "attempted": 4,
        "refused": 4,
        "reached_driver": 0,
        "attempts": [
            {
                "boundary": "pyftdi",
                "call": "import",
                "origin": "__main__.load",
                "refused": True,
            },
            {
                "boundary": "serial",
                "call": "import",
                "origin": "__main__.load",
                "refused": True,
            },
            {
                "boundary": "pyftdi",
                "call": "open_ftdi",
                "origin": "benchweave_sdk_server.ftdi._require_backend",
                "refused": True,
            },
            {
                "boundary": "serial",
                "call": "open_serial_port",
                "origin": "benchweave_sdk_server.serial.open_serial_port",
                "refused": True,
            },
        ],
        "tripwire": armed,
    }
    cleaned = skill("cleanup", "--run-id", run_id)
    assert cleaned.returncode == 0, cleaned.stderr
    cleanup = report(cleaned)
    assert cleanup["status"] == "cleaned"
    assert cleanup["device_open_attempts"] == 4, "every attempt is accounted for by the control"
    assert cleanup["run"] == {"tripwire": "armed", "attempts": 4}
    assert without_times(record(run_id, "close.json"))["tripwire"] == armed
    assert instance_pids(run_id) == []


def test_the_tripwire_control_runs_once_per_run(run_id):
    """A second control would add attempts no record accounts for; it is refused."""
    launched(run_id)
    assert skill("tripwire-control", "--run-id", run_id).returncode == 0
    before = digests(run_id)
    body = refused(skill("tripwire-control", "--run-id", run_id), "tripwire_control_already_run")
    assert body["device_open_attempts"] == 4
    assert digests(run_id) == before


@pytest.mark.parametrize(
    "tamper",
    [
        pytest.param("state", id="record-reports-unknown"),
        pytest.param("truncate", id="record-corrupt"),
        pytest.param("unlink", id="record-missing"),
    ],
)
def test_a_run_whose_tripwire_records_cannot_be_read_fails_cleanup(run_id, tamper):
    """Unknown fails: the instance is still stopped, the evidence kept, the run not certified.

    PIN (issue #16): not red-then-green evidence. The `record-reports-unknown`
    param guards behaviour that already held when this test was written, so the
    test pins it; it is killed only by mutation M22 (recorded in PR #13).
    """
    pid = launched(run_id)["child"]["pid"]
    path = EVIDENCE_ROOT / run_id / "launch.json"
    if tamper == "unlink":
        path.unlink()
    elif tamper == "truncate":
        path.write_text(path.read_text()[:30])
    else:
        launch = json.loads(path.read_text())
        launch["tripwire"]["state"] = "unknown"
        path.write_text(json.dumps(launch))
    result = skill("cleanup", "--run-id", run_id)
    assert result.returncode == 1, result.stderr
    body = report(result)
    assert body["status"] == "failed"
    assert body["refusal"] == "tripwire_state_unknown"
    assert body["child"] == {"pid": pid, "exited": True, "stop": "request"}
    assert body["run"] == {"tripwire": "unknown", "attempts": 0}
    assert instance_pids(run_id) == []
    assert without_times(record(run_id, "close.json"))["status"] == "closed"
    failed = without_times(record(run_id, "cleanup.json"))
    assert failed["status"] == "failed"
    assert failed["refusal"] == "tripwire_state_unknown"


def load_helper(monkeypatch, name):
    """A helper module of the skill, loaded from its file: the skill is not an installed package.

    The two unit checks use it. Every other test goes through the entry point.
    """
    path = SKILL / "helpers" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"verify_{name}_under_test", path)
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolve annotations through sys.modules; the helpers import each other by name
    monkeypatch.setitem(sys.modules, spec.name, module)
    monkeypatch.setattr(sys, "path", [str(path.parent), *sys.path])
    spec.loader.exec_module(module)
    return module


def test_the_control_stops_before_the_sdk_openers_when_a_load_is_not_refused(tmp_path, monkeypatch):
    """Unit check of the control's gate: the one branch an operator run must never show.

    A broken tripwire on a machine with the device attached must still not
    reach the SDK's device-open functions. A blind tripwire and stub driver
    modules stand in for that here, so no real driver is loaded. It is a
    unit check because the instance runs under ``python -I``: nothing from
    outside can break its tripwire, so the entry point cannot show this
    branch.
    """
    module = load_helper(monkeypatch, "verify_instance")
    armed = {"state": "armed", "attempts": 0, "reason": None}
    blind = SimpleNamespace(attempts=[], require_armed=lambda: armed)
    for name in ("pyftdi", "pyftdi.ftdi", "serial"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    run = SimpleNamespace(id="t-unit-control-0000", dir=tmp_path)
    record = module.tripwire_control(module.Instance(run, b"", blind))
    assert [record[key] for key in ("status", "attempted", "refused", "reached_driver")] == [
        "not_caught", 2, 0, 2,
    ]
    assert [attempt["call"] for attempt in record["attempts"]] == ["import", "import"]
    assert "benchweave_sdk_server.ftdi" not in sys.modules, "the SDK openers were never reached"


def test_control_refuses_a_run_whose_instance_is_not_serving(run_id):
    launched(run_id)
    assert skill("cleanup", "--run-id", run_id).returncode == 0
    before = digests(run_id)
    body = refused(skill("tripwire-control", "--run-id", run_id), "instance_not_running")
    assert body["child"] == {"pid": body["child"]["pid"], "exited": False, "stop": "none"}
    assert digests(run_id) == before


def driven(run_id, **kwargs):
    """The capture feature of a ready run, through the public drive."""
    result = skill("drive", "--run-id", run_id, "--feature", "capture", **kwargs)
    assert result.returncode == 0, result.stderr
    return report(result)


def fixture_document(**changes):
    document = json.loads(FIXTURE.read_text())
    document.update(changes)
    return document


def test_drive_gives_the_expected_capture_and_consumes_every_exchange(run_id):
    """AC-3: the mapped feature is driven through the mock and its proof is written and kept."""
    launched(run_id)
    body = driven(run_id)
    assert body["status"] == "captured"
    assert body["device_open_attempts"] == 0
    assert body["evidence_dir"] == f".verify/{run_id}"
    capture = without_times(record(run_id, "capture.json"))
    assert capture == {
        "schema": 1,
        "run_id": run_id,
        "feature": "capture",
        "action": "read_samples",
        "status": "captured",
        "refusal": None,
        "fixture": {
            "name": "capture-read-samples",
            "sha256": hashlib.sha256(FIXTURE.read_bytes()).hexdigest(),
        },
        "result": {
            "column_count": 8,
            "page_base": 1,
            "trigger_position": 0,
            "columns": [
                17178820863,
                17178820863,
                17178820863,
                12901656058,
                17178820863,
                12901656058,
                17178820863,
                12901656058,
            ],
            "runs": [0, 5, 0, 0, 0, 0, 0, 0],
            "total_samples": 12,
        },
        "matches_expected": True,
        "scripted": 33,
        "transfers": 33,
        "pending": 0,
        "evidence": [{"kind": "logicport.capture_gate", "count": 1}],
        "tripwire": ARMED,
    }
    assert without_times(record(run_id, "drive.json")) == {
        "schema": 1,
        "run_id": run_id,
        "command": "drive",
        "feature": "capture",
        "status": "captured",
        "refusal": None,
        "tripwire": ARMED,
    }
    assert skill("cleanup", "--run-id", run_id).returncode == 0
    kept = without_times(record(run_id, "capture.json"))
    assert kept == capture, "the capture proof survives the cleanup"
    assert record(run_id, "cleanup.json")["evidence"]["records"] == [
        "capture.json", "close.json", "drive.json", "launch.json", "manifest.json", "ready.json",
    ]


@pytest.mark.parametrize(
    "change, code",
    [
        pytest.param("truncated", "capture_failed", id="script-too-short"),
        pytest.param("extended", "exchanges_not_consumed", id="script-too-long"),
        pytest.param("wrong-expectation", "capture_mismatch", id="result-differs-from-expected"),
    ],
)
def test_a_capture_that_leaves_an_exchange_or_misses_its_expectation_fails(
    tmp_path, run_id, change, code
):
    """Consumption and the expected result are checked, not assumed."""
    document = fixture_document()
    if change == "truncated":
        document["exchanges"] = document["exchanges"][:-1]
    elif change == "extended":
        document["exchanges"] = document["exchanges"] + document["exchanges"][-1:]
    else:
        document["expected"]["result"]["total_samples"] = 99
    path = tmp_path / f"{change}.json"
    path.write_text(json.dumps(document))
    launched(run_id, "--fixture", str(path))
    before = digests(run_id)
    body = refused(skill("drive", "--run-id", run_id, "--feature", "capture"), code)
    assert body["capture"]["status"] == "failed"
    assert body["device_open_attempts"] == 0
    failed = without_times(record(run_id, "capture.json"))
    assert failed["refusal"] == code
    assert failed["status"] == "failed"
    assert failed["fixture"]["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert digests(run_id)["ready.json"] == before["ready.json"]
    assert skill("cleanup", "--run-id", run_id).returncode == 0


def test_the_capture_feature_is_driven_once_per_run(run_id):
    """The script is spent after one capture; a second drive would prove nothing."""
    launched(run_id)
    driven(run_id)
    before = digests(run_id)
    refused(skill("drive", "--run-id", run_id, "--feature", "capture"), "capture_already_driven")
    assert digests(run_id) == before


def test_drive_refuses_a_run_whose_instance_is_not_serving(run_id):
    launched(run_id)
    assert skill("cleanup", "--run-id", run_id).returncode == 0
    refused(skill("drive", "--run-id", run_id, "--feature", "capture"), "instance_not_running")


@pytest.mark.parametrize("name", ["capture.json", "drive.json"])
def test_a_run_whose_capture_records_report_an_unknown_tripwire_fails_cleanup(run_id, name):
    """The capture's own records join the verdict, not only the launch and the close.

    PIN (issue #16): not red-then-green evidence. It guards behaviour that
    already held when this test was written, so it pins it; it is killed only
    by mutation M26 (recorded in PR #13).
    """
    launched(run_id)
    driven(run_id)
    path = EVIDENCE_ROOT / run_id / name
    document = json.loads(path.read_text())
    document["tripwire"]["state"] = "unknown"
    path.write_text(json.dumps(document))
    result = skill("cleanup", "--run-id", run_id)
    assert result.returncode == 1, result.stderr
    assert report(result)["refusal"] == "tripwire_state_unknown"
    assert instance_pids(run_id) == []
    assert record(run_id, "cleanup.json")["status"] == "failed"


#: The non-stdlib import roots of the three packages of the pinned SDK, as
#: installed. A new one after an SDK upgrade is a re-review of the tripwire's
#: coverage, not a line to add quietly: the device drivers among them are the
#: ones the tripwire must guard.
KNOWN_SDK_IMPORTS = {
    "click",
    "copier",
    "cryptography",
    "fastapi",
    "fastmcp",
    "jinja2",
    "jsonschema",
    "markupsafe",
    "playwright",
    "pytest",
    "referencing",
    "rich",
    "starlette",
    "uvicorn",
}
#: The three packages of the pinned SDK, by the distribution that installs each.
SDK_PACKAGES = {
    "benchweave_sdk": "benchweave-sdk",
    "benchweave_sdk_server": "benchweave-sdk",
    "benchweave_ui_html": "benchweave-ui-html",
}
DRIVER_LOAD_SITES = {
    "benchweave_sdk_server/ftdi.py:_require_backend",
    "benchweave_sdk_server/ftdi.py:_pyftdi_enumerate_urls",
    "benchweave_sdk_server/serial.py:open_serial_port",
    "benchweave_sdk_server/serial.py:_pyserial_enumerate",
}
FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)


def outside_imports(tree):
    """(imported root, enclosing function) for each import that is not stdlib or the SDK's own.

    A static read of the installed source: nothing is imported or executed.
    """
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    stdlib = set(sys.stdlib_module_names)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module]
        else:
            continue
        holder = node
        while holder in parents and not isinstance(holder, FUNCTION):
            holder = parents[holder]
        scope = holder.name if isinstance(holder, FUNCTION) else "<module>"
        for name in names:
            root = name.partition(".")[0]
            if root not in stdlib and not root.startswith("benchweave_"):
                yield root, scope


def test_the_tripwire_covers_every_device_driver_load_in_the_pinned_sdk():
    """The boundary claim, checked against the installed SDK's source.

    A device driver is loaded in exactly four functions of the pinned SDK,
    and the tripwire guards the roots those four load. Both halves are
    pinned here: an SDK upgrade that moves or adds a driver load, or any
    other new import, turns this red until the tripwire is re-reviewed.

    PIN (issue #16): not red-then-green evidence. It guards behaviour that
    already held when this test was written, so it pins it; it is killed only
    by mutation M29 (recorded in PR #13).
    """
    from importlib.metadata import distribution

    guarded = set(report(skill("doctor"))["tripwire"]["guarded"])
    found, sites = set(), set()
    for package, distribution_name in SDK_PACKAGES.items():
        installed = Path(str(distribution(distribution_name).locate_file(package)))
        for path in sorted(installed.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for root, scope in outside_imports(tree):
                found.add(root)
                if root in guarded:
                    sites.add(f"{package}/{path.relative_to(installed)}:{scope}")
    assert found == set(KNOWN_SDK_IMPORTS) | {"pyftdi", "serial"}, found
    assert sites == DRIVER_LOAD_SITES, sites
    assert {"pyftdi", "serial"} <= guarded


#: The four user-facing features the issue names, and the H2s each page carries.
FEATURES = ("adapter", "capture", "descriptor", "plugin-ui")
PAGE_SECTIONS = ("Sub-features", "Path to the feature", "Driving it", "Known problems")
ENTRY_COMMAND = "uv run python .claude/skills/verify-logicport/helpers/verify_logicport.py"


def sections(text):
    """The H2 sections of a page: title to body."""
    parts = re.split(r"^## (.+)$", text, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


def named_paths(text):
    """Every repository path a page names in backticks."""
    return re.findall(r"`((?:src|tests|docs|\.claude)/[^`\s*<>{}]+)`", text)


def skill_commands(text):
    return re.findall(r"verify_logicport\.py(?: --json)? ([a-z-]+)", text)


def test_the_skill_registers_with_valid_front_matter():
    """AC-5: without front matter Claude Code does not register the skill."""
    text = (SKILL / "SKILL.md").read_text()
    match = re.match(r"---\n(.*?)\n---\n", text, re.S)
    assert match, "SKILL.md opens with YAML front matter"
    front = dict(line.split(": ", 1) for line in match.group(1).splitlines())
    assert set(front) == {"name", "description"}
    assert front["name"] == SKILL.name
    assert re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", front["name"]) and len(front["name"]) <= 64
    assert 0 < len(front["description"]) <= 1024
    for word in ("LogicPort", "fixture", "device"):
        assert word in front["description"]
    try:
        import yaml  # PyYAML rides in the venv with the pinned SDK's server extra
    except ImportError:
        yaml = None
    if yaml is not None:
        assert yaml.safe_load(match.group(1)) == front, "the front matter is valid YAML"
    assert len(text.splitlines()) < 500


def test_the_skill_doc_carries_its_parts_and_names_only_real_paths_and_commands():
    """The pstack shape: Launch, Doctor, Drive, Evidence, Cleanup, Helpers, and the feature map."""
    text = (SKILL / "SKILL.md").read_text()
    body = sections(text)
    for title in ("Launch", "Doctor", "Drive", "Evidence", "Cleanup", "Helpers", "Feature map"):
        assert title in body and body[title].strip(), f"SKILL.md lacks the {title} section"
    assert ENTRY_COMMAND in text, "the helper's invocation is shown"
    assert set(skill_commands(text)) == set(OPTIONS) - {""}, "every command is documented"
    for path in named_paths(text):
        assert (ROOT / path).exists(), f"SKILL.md names {path}"
    for word in ("0700", ".verify/<run-id>/", "real hardware", "device_open_attempts"):
        assert word in text, word


def test_the_feature_index_lists_the_four_features():
    pages = sorted(page.name for page in (SKILL / "features").iterdir())
    assert pages == ["README.md", *(f"{feature}.md" for feature in FEATURES)]
    index = (SKILL / "features" / "README.md").read_text()
    for feature in FEATURES:
        assert f"]({feature}.md)" in index
    for path in named_paths(index):
        assert (ROOT / path).exists(), f"the index names {path}"


@pytest.mark.parametrize("feature", FEATURES)
def test_each_feature_page_has_its_sub_features_path_drive_steps_and_known_problems(feature):
    """AC-5: one page per feature, each answering what it is, where it lives, how to drive it."""
    page = (SKILL / "features" / f"{feature}.md").read_text()
    body = sections(page)
    for title in PAGE_SECTIONS:
        assert title in body and body[title].strip(), f"{feature}.md lacks '{title}'"
    assert body["Sub-features"].count("- **") >= 2, "a page names at least two sub-features"
    assert "```sh" in body["Driving it"], "the drive steps are commands"
    assert "- " in body["Known problems"], "a page names what is not proven"
    for path in named_paths(page):
        assert (ROOT / path).exists(), f"{feature}.md names {path}"
    for command in skill_commands(page):
        assert command in OPTIONS and command, f"{feature}.md shows an unknown command {command}"


@pytest.mark.parametrize("feature", ["descriptor", "plugin-ui"])
def test_the_offline_drive_commands_on_a_feature_page_pass(feature):
    """The SDK checks a page shows are real: each one runs offline and exits 0."""
    page = (SKILL / "features" / f"{feature}.md").read_text()
    commands = re.findall(r"^(uv run benchweave-sdk [^\n`]+)$", page, re.M)
    assert len(commands) >= 2
    for command in commands:
        result = subprocess.run(
            shlex.split(command), cwd=ROOT, capture_output=True, text=True, timeout=120
        )
        assert result.returncode == 0, f"{command}\n{result.stdout}{result.stderr}"


def test_launch_reads_the_fixture_from_stdin(run_id):
    result = skill("launch", "--run-id", run_id, "--fixture", "-", stdin=FIXTURE.read_text())
    assert result.returncode == 0, result.stderr
    assert record(run_id, "manifest.json")["binding"]["fixture_sha256"] == hashlib.sha256(
        FIXTURE.read_bytes()
    ).hexdigest()
    assert driven(run_id)["status"] == "captured"
    assert skill("cleanup", "--run-id", run_id).returncode == 0


#: Synthetic credentials and host knobs. A real host would read the binding
#: document and the bitstream path; the harness must ignore all of them.
PRIVATE = {
    "AWS_SECRET_ACCESS_KEY": "synthetic-" + "0123456789abcdef0123456789abcdef01234567",
    "GITHUB_TOKEN": "ghp_" + "Synthetic0123456789abcdef0123456789abcdef01",
    "LOGICPORT_CCF": "synthetic-ccf-path-do-not-read",
    "BENCHWEAVE_STANDALONE_BINDINGS": "synthetic-bindings-document-do-not-read",
}


def test_evidence_holds_allowlisted_fields_and_no_credential_from_the_environment(run_id):
    """AC-3/AC-4 evidence rules: allowlisted fields only, no credential, no path, no host knob."""
    outputs = []
    for command in (
        ["launch", "--run-id", run_id],
        ["tripwire-control", "--run-id", run_id],
        ["drive", "--run-id", run_id, "--feature", "capture"],
        ["cleanup", "--run-id", run_id],
    ):
        result = skill(*command, env=PRIVATE)
        assert result.returncode == 0, result.stderr
        assert result.stdout, command
        outputs += [result.stdout, result.stderr]
    run_dir = EVIDENCE_ROOT / run_id
    files = sorted(entry for entry in run_dir.iterdir() if entry.suffix == ".json")
    assert len(files) == 8
    records = "".join(entry.read_text() for entry in files)
    text = records + "".join(outputs)
    for name, value in PRIVATE.items():
        assert value not in text, f"{name} reached the evidence or the report"
        assert name not in text, f"the name {name} reached the evidence or the report"
    assert str(CHECKOUT) not in records, "a local path"
    assert str(ROOT) not in records, "a local path: the checkout the adapter was imported from"
    assert os.environ.get("HOME", "/nonexistent-home") not in text
    # The control's attempts and the capture coexist in one run, each accounted for.
    assert record(run_id, "capture.json")["tripwire"]["attempts"] == 4
    cleanup = record(run_id, "cleanup.json")
    assert cleanup["run"] == {"tripwire": "armed", "attempts": 4}
    assert cleanup["evidence"]["survived"] is True


def test_the_evidence_writer_refuses_a_field_outside_the_allowlist(tmp_path, monkeypatch):
    """Unit check of the writer: the last gate before anything reaches the directory."""
    support = load_helper(monkeypatch, "verify_support")
    manifest = {
        "schema": 1,
        "run_id": "t-allowlist-000000",
        "owner": {"uid": os.getuid(), "pid": os.getpid(), "created_at": support.now()},
        "skill": {"name": "verify-logicport", "version": "1.0.0"},
        "sdk_pin": "0.24.0",
        "binding": {
            "kind": "fixture",
            "host": "benchweave_sdk.testing.MockHost",
            "fixture": "capture-read-samples",
            "fixture_sha256": hashlib.sha256(FIXTURE.read_bytes()).hexdigest(),
        },
        "child": None,
    }
    support.write_record(tmp_path, "manifest.json", manifest)
    for intruder in (
        {"environment": dict(PRIVATE)},
        {"token": next(iter(PRIVATE.values()))},
        {"owner": {**manifest["owner"], "user": "someone"}},
        {"owner": {**manifest["owner"], "uid": "0"}},
        {"binding": {**manifest["binding"], "fixture": "../" + "x" * 40}},
    ):
        with pytest.raises(support.Refusal) as refused_error:
            support.write_record(tmp_path, "manifest.json", {**manifest, **intruder})
        assert refused_error.value.code == "evidence_field_not_allowlisted"
    assert json.loads((tmp_path / "manifest.json").read_text()) == manifest
    # A refusal code with no fix entry cannot be persisted either.
    with pytest.raises(support.Refusal):
        support.write_record(tmp_path, "manifest.json", {**manifest, "run_id": None})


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
    # The rule belongs to the real checkout: a launch checkout is no git repository.
    created = not (ROOT / ".verify").exists()
    probe = ROOT / ".verify" / "gitignore-probe" / "launch.json"
    probe.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    probe.write_text("{}")
    try:
        ignored = subprocess.run(
            ["git", "check-ignore", "-q", ".verify/gitignore-probe/launch.json"], cwd=ROOT
        )
        status = subprocess.run(
            ["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout
    finally:
        shutil.rmtree(ROOT / ".verify" if created else probe.parent, ignore_errors=True)
    assert ignored.returncode == 0
    assert not any(".verify" in line for line in status.splitlines()), status


def scripted_probes(monkeypatch, support, kills, ps_returncode, ps_stdout=""):
    """Point ``process_gone``'s two probes at a script: kill outcomes, then the ps answer.

    ``kills`` holds one outcome per kill probe, ``None`` for "the pid is
    present" and an exception instance for "the probe raised". The list is
    read in order and its last entry repeats.
    """
    seen = []

    def kill(pid, signal_number):
        seen.append((pid, signal_number))
        outcome = kills[min(len(seen) - 1, len(kills) - 1)]
        if outcome is not None:
            raise outcome

    ps = SimpleNamespace(
        run=lambda *args, **kwargs: subprocess.CompletedProcess(
            args, ps_returncode, ps_stdout, ""
        )
    )
    monkeypatch.setattr(support, "os", SimpleNamespace(kill=kill))
    monkeypatch.setattr(support, "subprocess", ps)
    return seen


def test_process_gone_retries_the_kill_probe_when_ps_misses_a_reaped_pid(monkeypatch):
    """AC-1 (#19): a pid reaped between the probes is gone, not "not gone".

    The kill probe answers "present" and then the pid is reaped, so ``ps``
    exits nonzero because the pid left the process table. The kill probe is
    the authority for existence: the second probe sees the pid is gone.
    """
    support = load_helper(monkeypatch, "verify_support")
    seen = scripted_probes(monkeypatch, support, [None, ProcessLookupError()], ps_returncode=1)
    assert support.process_gone(4242, 1.0) is True
    assert len(seen) == 2, "the kill probe ran again after ps missed the pid"


def test_process_gone_answers_not_gone_for_a_live_pid_within_the_timeout(monkeypatch):
    """AC-2 (#19): a live pid still answers "not gone", and the wait is the timeout."""
    support = load_helper(monkeypatch, "verify_support")
    child = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(30)"])
    try:
        started = time.monotonic()
        answer = support.process_gone(child.pid, 0.3)
        waited = time.monotonic() - started
    finally:
        child.kill()
        child.wait(timeout=10)
    assert answer is False
    assert waited >= 0.3
    assert waited < 5.0


def test_process_gone_stays_not_gone_when_ps_fails_for_a_live_pid(monkeypatch):
    """AC-3 (#19): a ps failure that is not a death stays fail-closed.

    ``ps`` can fail for a reason other than a dead pid. The pid is live, so
    the answer must stay "not gone" whatever ``ps`` reports.
    """
    support = load_helper(monkeypatch, "verify_support")
    scripted_probes(monkeypatch, support, [None], ps_returncode=1)
    assert support.process_gone(os.getpid(), 1.0) is False


def test_process_gone_still_counts_a_zombie_as_gone(monkeypatch):
    """AC-4 (#19): the zombie branch is unchanged: init did not reap, so ps says Z."""
    support = load_helper(monkeypatch, "verify_support")
    scripted_probes(monkeypatch, support, [None], ps_returncode=0, ps_stdout="Z\n")
    assert support.process_gone(4242, 1.0) is True
