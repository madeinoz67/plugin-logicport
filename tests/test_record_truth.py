# author: Stephen Eaton
"""Record truth (benchweave#562 item 1, part e): the prose beside the code.

The commit that ended the two-model desync (f85452d, 2026-11-09) sat on one
machine for three weeks because nothing pinned it: prose that contradicts the
code has no failing test of its own. Each test here reads the package's own
text and holds one claim the record makes about the code to what the code
does. The phrases are short and exact, so a reworded but true sentence passes
and the old false sentence fails.

No hardware is contacted. Nothing here is device evidence.
"""

import inspect
from pathlib import Path

from logicport_plugin import adapter as adapter_module
from logicport_plugin import protocol as proto
from logicport_plugin import wire_plan

ROOT = Path(__file__).resolve().parents[1]
RECORD = ROOT / "docs" / "LogicPort-Protocol.md"


def _flat(text: str) -> str:
    """Whitespace-collapsed text, so a tripwire survives a re-wrap."""
    return " ".join(text.split())


def _block(source: str, start: str, end: str) -> str:
    """The source text from one anchor up to the next."""
    first = source.index(start)
    return source[first : source.index(end, first)]


def _comment(block: str) -> str:
    """A comment block as prose: the ``#`` markers dropped, then flattened."""
    lines = [line.lstrip().removeprefix("#:").removeprefix("#") for line in block.splitlines()]
    return _flat(" ".join(lines))


def test_register_map_comment_states_the_c3_model():
    """The register-map comment said no wire mapping was hardware-proven and
    that ``wire_address`` refuses the low-word-colliding addresses. It masks:
    the page rides the C3 select, and the record proved that on four pages
    (2026-10-28/29)."""
    block = _comment(
        _block(inspect.getsource(proto), "# --- Register map (Protocol §5b)", "REG_STATUS = 0x100000")
    )
    assert "refuses them" not in block
    assert "NO wire mapping is hardware-proven" not in block
    assert "addr >> 16" in block
    assert "masks and does not refuse" in block


def test_address_helpers_are_live_not_retracted():
    """``PLANE_BASES``, ``wire_address`` and ``sample_plane_wire_address``
    each carried "kept for history, do not use" while the adapter called
    them to build its frames. The prose must not mark live code unused."""
    source = inspect.getsource(proto)
    bases = _comment(_block(source, "#: The five plane bases in channel order", "PLANE_BASES = ("))
    assert "do not use" not in bases
    for function in (proto.wire_address, proto.sample_plane_wire_address):
        doc = _flat(function.__doc__)
        assert "do not use" not in doc, function.__name__
        assert "segment_of" in doc, function.__name__
    # The claim "live", held to the code: the adapter builds frames with them.
    adapter_source = inspect.getsource(adapter_module)
    assert "proto.wire_address(" in adapter_source
    assert "proto.sample_plane_wire_address(" in adapter_source


def test_wire_plan_is_marked_superseded():
    """``wire_plan`` is the addenda-5/6 model, "no address on the wire",
    which the 2026-10-28/29 experiment refuted. It stays as history, its
    docstring says so, and nothing on the adapter's path imports it."""
    doc = _flat(wire_plan.__doc__)
    assert "SUPERSEDED BY HARDWARE" in doc
    assert "addr >> 16" in doc
    assert "wire_plan" not in inspect.getsource(adapter_module)


def test_wire_plan_marker_does_not_vouch_for_the_status_decode():
    """The carried marker listed "the status decode" among what addenda 5/6
    got right. This package retracts the status-bit decode (#562, 2026-10-26):
    the byte the probes read where a status byte was expected was the
    command counter, and no capture-complete or phase semantics are proven
    on the adapter's path."""
    doc = _flat(wire_plan.__doc__)
    assert "send order, the status decode" not in doc
    assert "retract" in doc
    # Held to the code: nothing outside this module's own tests calls it.
    assert "decode_status" not in inspect.getsource(adapter_module)
    assert "decode_status" not in inspect.getsource(proto)


def test_the_history_citation_names_headings_this_record_carries():
    """The carried history cited "record addenda 83/84". This repository's
    record copy carries no addendum above 76, so the citation named nothing
    a reader can open."""
    record = RECORD.read_text()
    doc = _flat(proto.wire_address.__doc__)
    assert "addenda 83/84" not in doc
    for heading in (
        "Section 5d addendum, 2026-10-28 evening: the arming chain is hardware-validated",
        "Session findings addendum 26, 2026-10-29",
    ):
        assert f"## {heading}" in record, heading
        assert heading in doc, heading
