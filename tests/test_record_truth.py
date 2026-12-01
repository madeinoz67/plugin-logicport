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
import json
from importlib.resources import files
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


def _package_text(name: str) -> str:
    return files("logicport_plugin").joinpath(name).read_text()


def test_load_rate_prose_matches_the_adapter():
    """protocol.py said the plugin configures at INIT_BAUD and "never raises
    the rate"; protocol.md said it "has no faster path". The adapter raises
    the line to LOAD_BAUD before the load pass, and the resync flush after a
    DONE pass puts INIT_BAUD back for the command dialect."""
    block = _comment(
        _block(inspect.getsource(proto), "#: Bitstream configuration is the one phase", "ENGINE_ENABLE_BYTE = ")
    )
    assert "never raises the rate" not in block
    assert "LOAD_BAUD" in block
    summary = _flat(_package_text("protocol.md"))
    assert "drives configuration at `INIT_BAUD` and has no faster path" not in summary
    # Held to the code.
    adapter_source = inspect.getsource(adapter_module)
    assert "ftdi_set_baud(proto.LOAD_BAUD)" in adapter_source
    assert proto.ftdi_set_baud() == {"kind": "ftdi_control", "op": "set_baud", "baud": proto.INIT_BAUD}


def _unset_register_slots() -> list[str]:
    """The register-slot constants the module leaves ``None``, read off it."""
    return sorted(
        name
        for name, value in vars(proto).items()
        if (name.startswith("REGISTER_") or name == "RATE_COMMAND_PAYLOAD") and value is None
    )


def test_register_slot_prose_matches_the_assigned_slots():
    """The module docstring listed the threshold DAC word and the trigger
    masks among the unset destinations and the section header called all of
    them open items; protocol.md listed the mask destinations as an open
    item and as open-item constants. In the code only RATE_COMMAND_PAYLOAD
    is unset."""
    assert _unset_register_slots() == ["RATE_COMMAND_PAYLOAD"]  # read off the module
    doc = _flat(proto.__doc__)
    assert "threshold DAC word, trigger masks A/B) and the 1-byte payload" not in doc
    assert "RATE_COMMAND_PAYLOAD" in doc
    assert "OPEN ITEMS: destination not decoded" not in inspect.getsource(proto)
    summary = _flat(_package_text("protocol.md"))
    assert "- Trigger-mask destination registers" not in summary
    assert "(`REGISTER_TRIGGER_MASK_A/B`, `RATE_COMMAND_PAYLOAD`)" not in summary


def test_status_prose_names_the_receipt_the_code_returns():
    """protocol.py's status section said `Adapter._read_status` "reports
    `complete: None`", and protocol.md said the gate is ungated
    "(`complete: None`)". The class is Plugin, and its status read answers
    the standard receipt, which carries no completion field. The ungated
    state is recorded as capture_gate evidence and on the fetch dataset."""
    source = inspect.getsource(proto)
    assert "Adapter._read_status" not in source
    assert "reports `complete: None`" not in source
    assert "Plugin._read_status" in source
    summary = _flat(_package_text("protocol.md"))
    assert "ungated (`complete: None`)" not in summary
    # Held to the code.
    assert hasattr(adapter_module.Plugin, "_read_status")
    assert not hasattr(adapter_module, "Adapter")
    adapter_source = inspect.getsource(adapter_module)
    assert '"kind": proto.EVIDENCE_CAPTURE_GATE, "source": None' in adapter_source
    assert '"completion_proven": False' in adapter_source


def _descriptions() -> dict[str, str]:
    descriptor = json.loads(_package_text("descriptor.json"))
    rows = {row["name"]: row["description"] for row in descriptor["parameters"]}
    rows["<summary>"] = descriptor["description"]
    return rows


def test_descriptor_summary_names_the_assigned_slots():
    """The descriptor's summary said the configuration-write destinations
    "are open items and refuse loudly". In the code only the C1 rate-command
    payload is unset; the threshold and mask destinations are assigned and
    served."""
    assert _unset_register_slots() == ["RATE_COMMAND_PAYLOAD"]  # read off the module
    assert "destination registers are open items" not in _flat(_descriptions()["<summary>"])


def test_frequency_descriptions_grade_the_evidence_per_the_record():
    """The four counter descriptions said "the counter registers were never
    probed on hardware". Record addendum 76 (2026-10-29) grades that, and a
    flat "validated" would be a new over-claim: the register path is proven
    on the bench's clock inputs only, select 0 was anomalous, and selects 1
    to 31 read zero in a sweep with no signal on them."""
    descriptions = _descriptions()
    for slot, select in enumerate("abcd"):
        description = _flat(descriptions[f"frequency_{select}"])
        assert "never probed on hardware" not in description, select
        assert f"Frequency-counter select {slot}" in description
        assert "proven on the bench's clock inputs only" in description
        assert "select 33 read 14000 Hz" in description
        assert "not a reading through this adapter" in description
    assert "select 0 read 1180 Hz on D0 where the capture measured 500 Hz" in _flat(
        descriptions["frequency_a"]
    )
    for select in "bcd":
        assert "selects 1 to 31 read zero" in _flat(descriptions[f"frequency_{select}"]), select


def test_summary_no_longer_lists_the_page_bits_as_open():
    """protocol.md's open items still said the page-bits decomposition was
    open and that the discriminating experiment "has not been taken". It was
    taken on 2026-10-28/29: the page select is a C3 frame carrying addr >> 16.
    f85452d corrected protocol.py and wire_plan.py; the summary was left."""
    summary = _flat(_package_text("protocol.md"))
    assert "an owner-watched step that has not been taken" not in summary
    assert "`segment_of` and `wire_address` in `protocol.py`" in summary
    # Held to the code: the two halves the summary names.
    assert proto.segment_of(proto.REG_STATUS) == 0x0010
    assert proto.wire_address(proto.REG_STATUS) == 0x0000


def test_the_addenda_copy_is_marked_superseded_and_kept_verbatim():
    """docs/ree/wire-decode-2026-10-28.md is the addenda-5/6 text that
    wire_plan.py implements. Its addressing claim is refuted. The copy is
    history: it must say so above the text, and the copied text stays."""
    flat = _flat((ROOT / "docs" / "ree" / "wire-decode-2026-10-28.md").read_text())
    head = flat[: flat.index("Session findings addendum 5")]
    assert "SUPERSEDED IN PART" in head
    assert "addr >> 16" in head
    # The copied record text is not edited.
    assert "There is no page, no register offset, and no per-cell address" in flat
    assert "It is not a page select." in flat


def _methods_calling(call: str) -> list[str]:
    """Names of the Plugin methods whose source contains ``call``."""
    return sorted(
        name
        for name, member in inspect.getmembers(adapter_module.Plugin, inspect.isfunction)
        if call in inspect.getsource(member)
    )


def test_the_c3_reply_is_recorded_as_proven_and_parsed():
    """protocol.md's reply-grammar block still said the C3 reply shape was
    UNPROVEN and that the adapter drains after a C3; adapter.py's _c3_drain
    docstring, its bound's comment and the abort path's comment said the
    same. The grammar is proven, three bytes ``C3 00 <counter>``
    (2026-10-28), and the write paths parse it through _select_segment. Only
    the class abort still drains."""
    summary = _flat(_package_text("protocol.md"))
    assert "The C3 stop frame's reply shape is UNPROVEN" not in summary
    drain_doc = _flat(adapter_module.Plugin._c3_drain.__doc__)
    assert "reply shape is UNPROVEN" not in drain_doc
    adapter_source = _flat(inspect.getsource(adapter_module))
    assert "a C3 ACK, if the device sends one" not in adapter_source
    assert "the C3 reply shape is unproven" not in adapter_source
    # Held to the code: who parses, who drains.
    assert _methods_calling("proto.parse_c3_ack(") == ["_select_segment"]
    callers = _methods_calling("self._c3_drain(")
    assert callers == ["_class_abort"]
    for caller in callers:
        assert caller in drain_doc


# --- The ADR item 3 pin index -------------------------------------------------
#
# benchweave#562's accepted execution ADR, item 3, names the truths the truth
# fix must verify. Each is pinned by a named test. The index says which, so a
# pin cannot be deleted or renamed without the clause it guards failing here.
# A pin whose behaviour already passed at base is proven by mutation: the
# mutant that failed each marked pin is named beside it.

ADR_ITEM_3_PINS = {
    "counter side effects": {
        "tests/test_descriptor_truth.py": (
            "test_counter_reads_declare_state_change",  # RED: frequency_d read_policy under-classified
            "test_read_verb_equals_derived_maximum",  # RED: read verb set to none
            "test_read_verb_escalation_refuses_underclassification",
            "test_read_counter_action_is_served_and_declared",
        ),
        "tests/test_plugin.py": ("test_invoke_read_counter_channel",),  # RED: no select write
    },
    "serialisation": {
        "tests/test_plugin.py": (
            "test_counter_reads_are_serialized",  # RED: _read_frequency lock removed
            "test_read_counter_action_does_not_interleave_with_a_counter_read",  # RED: action lock removed
        ),
    },
    "all four advertised counter parameters": {
        "tests/test_descriptor_truth.py": (
            "test_measure_channels_match_served_counter_slots",  # RED: frequency_d out of the slot map
            "test_declared_read_parameters_are_served",  # RED: frequency_d out of the descriptor
        ),
        "tests/test_plugin.py": ("test_read_frequency_slot",),  # RED: frequency_d selects slot 2
        "tests/test_vectors.py": ("test_three_cycle_replay_never_wedges_the_counter",),
    },
    "explicit unsupported configure and arm": {
        "tests/test_plugin.py": (
            "test_class_configure_refuses_open_destinations",  # RED: configure fabricates ok
            "test_class_arm_refuses_without_a_proven_state",  # RED: arm emits state unknown
            "test_arm_state_unknown_violates_the_vendored_output_schema",
        ),
    },
    "checked FPGA completion and send counts": {
        "tests/test_plugin.py": (
            "test_configure_fpga_done_pin_never_asserts_refuses",  # RED: a DONE-less pass counts
            "test_configure_fpga_retries_when_done_never_asserts",
            "test_configure_fpga_pass_fails_when_init_never_asserts",  # RED: INIT check removed
            "test_configure_fpga_fails_a_short_bitstream_send",  # RED: short send ignored
            "test_configure_fpga_short_write_propagates",
            "test_invoke_resync_fails_when_flush_short",  # RED: short flush ignored
        ),
    },
    "no proven capture-complete gate": {
        "tests/test_plugin.py": (
            "test_read_samples_records_the_capture_gate_hook_once",  # RED: a gate source claimed
            "test_class_fetch_records_the_capture_gate_hook_once",  # RED: a gate source claimed
            "test_class_fetch_builds_a_conforming_dataset",  # RED: completion_proven true
        ),
        "tests/test_protocol.py": ("test_aux_semantics_slot_open",),  # RED: aux byte interpreted
    },
    "the C3 page-select model the prose describes": {
        "tests/test_protocol.py": (
            "test_segment_of_is_the_c3_page_select",  # RED: segment_of returns the low word
            "test_c3_page_select_frames_match_the_record_table",
            "test_parse_c3_ack_accepts_the_observed_acks",
            "test_parse_c3_ack_refuses_every_other_shape",  # RED: an ACK check removed
        ),
        "tests/test_plugin.py": (
            "test_c3_ack_is_parsed_and_advances_the_counter",  # RED: the ACK is drained
            "test_a_page_select_never_leaves_without_its_priming_write",  # RED: refusal disabled
            "test_a_page_select_is_sent_on_page_change_only",  # RED: cache ignored
        ),
    },
}


def test_adr_item_3_pins_resolve():
    """Every pin the index names exists in its module. A pin deleted or
    renamed fails here with the clause it guards."""
    assert len(ADR_ITEM_3_PINS) == 7
    for clause, modules in ADR_ITEM_3_PINS.items():
        for relative, names in modules.items():
            source = (ROOT / relative).read_text()
            for name in names:
                assert f"def {name}(" in source, f"{clause}: {relative} lost pin {name}"
