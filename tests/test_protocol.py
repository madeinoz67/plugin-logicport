"""Protocol-layer tests: framing, .ccf decode, sample decode, DAC, dialect.

The .ccf header fixture is the real LogicPort.ccf header line (9 CSV
values, CRLF-terminated, body offset 73) with the hardware-proven slot
table; the bitstream body is synthetic. No hardware is contacted.
"""

import pytest

from logicport_plugin import protocol as proto
from logicport_plugin.protocol import (
    CMD_READ,
    CMD_WRITE,
    ReplyFrame,
    parse_reply,
    parse_write_ack,
)

# The real LogicPort.ccf header line (SHA-256 9298a5ea...; record section 9).
REAL_CCF_HEADER = (
    b"9462817,9541984,9542133,9542096,9541917,9463795,9543078,9462791,9477193\r\n"
)


def test_frame_c1_word_and_payload():
    # C1 to word 0x1234 with a one-byte payload: L = 0.
    assert proto.frame_c1(0x1234, b"\x01") == bytes([0xC1, 0x34, 0x12, 0x00, 0x00, 0x01])
    # A five-byte usbWrite40 payload: L = 4.
    frame = proto.frame_c1(0x000A, b"\x01\x02\x03\x04\x05")
    assert frame[:5] == bytes([0xC1, 0x0A, 0x00, 0x04, 0x00])
    assert frame[5:] == b"\x01\x02\x03\x04\x05"


def test_frame_c1_rejects_empty_payload():
    # A C1 always carries at least one payload byte (L = len-1 >= 0).
    with pytest.raises(ValueError):
        proto.frame_c1(0, b"")


def test_frame_c2_matches_hardware_probe():
    # The 2026-10-12 live probe's exact status frame (record section 8).
    assert proto.frame_c2(0x0000, 4) == bytes([0xC2, 0x00, 0x00, 0x04, 0x00])


def test_frame_c3_stop():
    assert proto.frame_c3(0x0000) == bytes([0xC3, 0x00, 0x00, 0x00, 0x00])
    assert proto.frame_c3(0xABCD) == bytes([0xC3, 0xCD, 0xAB, 0x00, 0x00])


def test_payload_wrappers_little_endian():
    assert proto.payload_byte(0x7F) == b"\x7f"
    assert proto.payload_word(0x1234) == b"\x34\x12"
    assert proto.payload_dword(0x12345678) == b"\x78\x56\x34\x12"
    assert proto.payload_40(0x0102030405) == b"\x05\x04\x03\x02\x01"
    with pytest.raises(ValueError):
        proto.payload_word(0x10000)
    with pytest.raises(ValueError):
        proto.payload_40(1 << 40)


def test_trigger_mask_payload_34_bits():
    full = (1 << 34) - 1
    payload = proto.trigger_mask_payload(full)
    assert len(payload) == 5
    assert int.from_bytes(payload, "little") == full
    with pytest.raises(ValueError):
        proto.trigger_mask_payload(1 << 34)


def test_response_parsers_big_endian():
    # Response VALUES are big-endian (record section 3.2/3.5).
    assert proto.parse_read_byte(b"\xe0\xe0\xe0\xe0") == 0xE0
    assert proto.parse_read_word(b"\x01\x02\xff\xff") == 0x0102
    assert proto.parse_read_dword(b"\x01\x02\x03\x04") == 0x01020304
    with pytest.raises(ValueError):
        proto.parse_read_word(b"\x01")
    with pytest.raises(ValueError):
        proto.parse_read_dword(b"\x01\x02")


def test_threshold_dac_check_points():
    # The record's check points: +6 V -> 893, 0 V -> 473, -6 V -> 53.
    assert proto.threshold_dac_code(6.0) == 893
    assert proto.threshold_dac_code(0.0) == 473
    assert proto.threshold_dac_code(-6.0) == 53
    with pytest.raises(ValueError):
        proto.threshold_dac_code(6.1)
    with pytest.raises(ValueError):
        proto.threshold_dac_code(float("nan"))


def test_pack_rate_word():
    assert proto.pack_rate_word(0x1234, 0x0005) == 0x00051234
    assert proto.pack_rate_word(0xFFFF) == 0xFFFF
    with pytest.raises(ValueError):
        proto.pack_rate_word(0x10000)


def test_wire_address_proven_and_families():
    # Proven: status 0x100000 -> wire 0x0000 (live probe).
    assert proto.wire_address(proto.REG_STATUS) == 0x0000
    assert proto.wire_address(proto.REG_TRIGGER_POSITION) == 0x000A
    # All documented families encode low-16. The page rides the C3 select
    # (segment_of: addr >> 16, hardware-proven 2026-10-28/29 on four
    # pages), so families that share this low word are told apart one frame
    # earlier — see test_low_word_collision_is_resolved_by_the_segment.
    assert proto.wire_address(proto.REG_FREQ_SELECT) == 0x0000
    assert proto.wire_address(0x1000000) == 0x0000


def test_sample_plane_wire_address():
    assert proto.sample_plane_wire_address(0, 1) == 0x0102
    assert proto.sample_plane_wire_address(1, 1) == 0x2001
    assert proto.sample_plane_wire_address(4, 1) == 0x9001
    # The second ping-pong page sits a PAGE_STRIDE above the first.
    assert proto.sample_plane_wire_address(0, 1 + proto.PAGE_STRIDE) == 0x0502
    with pytest.raises(ValueError):
        proto.sample_plane_wire_address(5, 0)


def test_ccf_header_real_values():
    header = proto.parse_ccf_header(REAL_CCF_HEADER)
    assert header.body_offset == 73
    assert header.decoded == (
        0x10243, 0xFF02, 0xFF97, 0xFFB2, 0xFF7F, 0x10191, 0xFBC4, 0x10265, 0x1FA2B
    )
    assert header.slot_lengths[0] == 1057840
    assert header.slot_lengths[7] == 1058384
    # The XOR-chain checksum matches exactly (record section 9).
    assert header.checksum == 0x1FA2B
    assert header.chain == 0x1FA2B
    assert header.checksum_ok is True


def test_ccf_slots_tile_the_real_file():
    header = proto.parse_ccf_header(REAL_CCF_HEADER)
    assert proto.ccf_slot_bounds(header, 0) == (73, 1057840)
    offset, length = proto.ccf_slot_bounds(header, 7)
    assert offset == 7329385
    # The eight slots tile the 8,387,769-byte file exactly.
    assert offset + length == 8387769
    with pytest.raises(ValueError):
        proto.ccf_slot_bounds(header, 8)


def test_ccf_header_rejects_malformed():
    with pytest.raises(ValueError):
        proto.parse_ccf_header(b"")
    with pytest.raises(ValueError):
        proto.parse_ccf_header(b"1,2,3\n")  # wrong field count
    with pytest.raises(ValueError):
        proto.parse_ccf_header(b"a,b,c,d,e,f,g,h,i\n")  # non-decimal
    with pytest.raises(ValueError):
        proto.parse_ccf_header(b"1,2,3,4,5,6,7,8,9")  # no LF


def test_extract_ccf_slot_and_overrun():
    header = proto.parse_ccf_header(REAL_CCF_HEADER)
    data = REAL_CCF_HEADER + b"\xaa" * 16
    with pytest.raises(ValueError):
        proto.extract_ccf_slot(data, header, 0)  # slot overruns the file
    # A small synthetic .ccf: raw values are the XOR of the wanted decoded
    # lengths' bases (decoded 100 -> raw 100 ^ 0x916662), slots of 1600 bytes.
    raw_value = str(100 ^ proto.CCF_XOR_KEY).encode()
    line = b",".join([raw_value] * 9) + b"\n"
    body = b"\x11" * (8 * 1600)
    blob = line + body
    header2 = proto.parse_ccf_header(blob)
    slot = proto.extract_ccf_slot(blob, header2, 2)
    assert slot == b"\x11" * 1600


def test_swap_first_pages_boundary():
    # The C loader swaps only when the slot is longer than 8192 bytes.
    exact = bytes(range(256)) * 32  # 8192 bytes
    assert proto.swap_first_pages(exact) == exact
    longer = exact + b"tail"
    swapped = proto.swap_first_pages(longer)
    assert swapped[:4096] == exact[4096:8192]
    assert swapped[4096:8192] == exact[:4096]
    assert swapped[8192:] == b"tail"


def test_rle_count_formula():
    # count = (flag&7)<<32 | p3<<24 | p2<<16 | p1<<8 | p0 (record section 6.5).
    planes = bytes([0xA5, 0x5A, 0x00, 0xFF, 0x0B])
    assert proto.decode_rle_count(planes) == (0x3 << 32) | (0xFF << 24) | (0x5A << 8) | 0xA5
    # A minimal run of 5: p0=5, everything else 0, flag bit 3 set.
    assert proto.decode_rle_count(bytes([5, 0, 0, 0, 0x08])) == 5
    with pytest.raises(ValueError):
        proto.decode_rle_count(b"\x00\x00")


def test_sample_state_inverted_storage():
    # Stored 0 means HIGH: all-zero planes -> all 34 channels HIGH.
    assert proto.decode_sample_state(bytes(5), odd_column=False) == (1 << 34) - 1
    # Stored 1 means LOW: all-ones -> all LOW.
    assert proto.decode_sample_state(b"\xff" * 5, odd_column=True) == 0
    # D0 stored 0 -> HIGH; D1 stored 1 -> LOW.
    state = proto.decode_sample_state(bytes([0b00000010, 0, 0, 0, 0]), odd_column=False)
    assert state & 0b11 == 0b01
    # CLK1/CLK2 on even columns: flag bits 1/2, inverted (stored 1 -> LOW).
    state = proto.decode_sample_state(bytes([0, 0, 0, 0, 0b00000110]), odd_column=False)
    assert (state >> 32) & 0b11 == 0b00
    # Odd columns read CLK1 from flag bit 5.
    state = proto.decode_sample_state(bytes([0, 0, 0, 0, 0b00100000]), odd_column=True)
    assert (state >> 32) & 1 == 0


def test_deinterleave_and_decode_columns():
    # Two pages of five planes, one column each -> two output columns.
    page_a = [b"\x00", b"\x00", b"\x00", b"\x00", b"\x00"]
    page_b = [b"\x05", b"\x00", b"\x00", b"\x00", b"\x08"]  # odd col: a run of 5
    columns = proto.deinterleave_pages(page_a, page_b)
    assert len(columns) == 2
    assert columns[0][1] is False  # even
    assert columns[1][1] is True  # odd
    decoded = proto.decode_columns(columns)
    assert decoded.columns[0] == (1 << 34) - 1  # all HIGH
    assert decoded.runs == (0, 5)
    assert decoded.columns[1] == decoded.columns[0]  # the run carries
    assert decoded.col_time == (0, 1)
    assert decoded.total_samples == 6  # 1 sample column + a run of 5


def test_decode_columns_mixed_planes():
    # D0 stored 0 (HIGH), D1 stored 1 (LOW) on the even column.
    page_a = [bytes([0b00000010]), b"\x00", b"\x00", b"\x00", b"\x00"]
    page_b = [b"\x00", b"\x00", b"\x00", b"\x00", b"\x00"]
    decoded = proto.decode_columns(proto.deinterleave_pages(page_a, page_b))
    assert decoded.columns[0] & 0b11 == 0b01
    assert decoded.columns[1] == (1 << 34) - 1
    assert decoded.total_samples == 2


def test_trigger_column_formulas():
    # Raw form (record section 6.7) and the compensated form (section 6.4).
    assert proto.trigger_column_raw(8, 3) == 6
    assert proto.trigger_column_raw(2047, 0) == 0  # ((2047-0)+1) mod 2048
    assert proto.trigger_column_compensated(2047, 0) == -21  # may go negative
    with pytest.raises(ValueError):
        proto.trigger_column_raw(8, 1 << 11)


def test_sample_mode_byte_literal_formula():
    # The documented formula with the VB-style complement (record 5a):
    # the first term is always 4; values are unverified (flagged).
    assert proto.sample_mode_byte(0, 0) == 12
    assert proto.sample_mode_byte(0, 1) == 4
    assert proto.sample_mode_byte(1, 0) == 13
    assert proto.sample_mode_byte(1, 1) == 5


def test_stream_transactions():
    assert proto.stream_send(b"\xc3\x00\x00\x00\x00") == {
        "kind": "stream_send",
        "data": b"\xc3\x00\x00\x00\x00",
    }
    receive = proto.stream_receive(4, 4)
    assert receive == {
        "kind": "stream_receive",
        "max_bytes": 4,
        "termination": "lf",
        "exact_bytes": 4,
    }
    with pytest.raises(ValueError):
        proto.stream_receive(0, None)
    with pytest.raises(ValueError):
        proto.stream_receive(4, 5)


def test_ftdi_control_dialect():
    assert proto.ftdi_reset_device() == {"kind": "ftdi_control", "op": "reset_device"}
    assert proto.ftdi_set_timeouts() == {
        "kind": "ftdi_control", "op": "set_timeouts", "read_ms": 5000, "write_ms": 5000
    }
    assert proto.ftdi_set_latency() == {"kind": "ftdi_control", "op": "set_latency", "ms": 4}
    assert proto.ftdi_set_baud() == {"kind": "ftdi_control", "op": "set_baud", "baud": 460800}
    assert proto.ftdi_purge("rx") == {"kind": "ftdi_control", "op": "purge", "queue": "rx"}
    assert proto.ftdi_set_bitmode(0x07, 0x01) == {
        "kind": "ftdi_control", "op": "set_bitmode", "mask": 0x07, "mode": 0x01
    }
    assert proto.ftdi_read_pins() == {"kind": "ftdi_control", "op": "read_pins"}
    with pytest.raises(ValueError):
        proto.ftdi_purge("both")
    assert proto.decode_pin_byte(b"\x10") == 0x10
    with pytest.raises(ValueError):
        proto.decode_pin_byte(b"")


def test_open_slots_state():
    # Threshold decoded (0x100008); the masks decoded from the bench's
    # proven configure chain (full_load.c: segment 0x0100, offsets 0x0003
    # and 0x0008). The rate-payload slot stays open and rate_word refuses.
    assert proto.REGISTER_THRESHOLD_DAC == 0x100008
    assert proto.REGISTER_TRIGGER_MASK_A == 0x01000003
    assert proto.REGISTER_TRIGGER_MASK_B == 0x01000008
    assert proto.RATE_COMMAND_PAYLOAD is None


def test_aux_semantics_slot_open():
    """Fold R10: the aux header byte's meaning is unproven (#562) — a
    register-slot pin of None, so pinning it later is one assignment and
    nothing interprets the byte today."""
    assert proto.AUX_SEMANTICS is None


def test_evidence_kind_taxonomy():
    """Fold R16: every evidence kind the adapter records is a named
    constant, and EVIDENCE_KINDS is exactly their union — a typo at a
    record_evidence call site is a NameError, not a silent new kind."""
    assert proto.EVIDENCE_KINDS == frozenset(
        {
            proto.EVIDENCE_STATUS_AUX,
            proto.EVIDENCE_WRITE_ACK,
            proto.EVIDENCE_COUNTER_GAP,
            proto.EVIDENCE_COUNTER_REBASELINED,
            proto.EVIDENCE_CAPTURE_GATE,
            proto.EVIDENCE_C3_DRAIN,
            proto.EVIDENCE_C3_ACK,
            proto.EVIDENCE_PRIME,
            proto.EVIDENCE_CONFIGURE_PENDING_WRITES,
            proto.EVIDENCE_FETCH_DATASET,
        }
    )
    for kind in proto.EVIDENCE_KINDS:
        assert kind.startswith("logicport.")


# --- Fold-in round 2 (RED first): frequency counter, bounds, trigger
# position writes, sequencer (protocol-spec.md, confirmed 2026-10-12). ---


def test_frequency_counter_registers_and_math():
    # Register constants of the confirmed counter page.
    assert proto.REG_FREQ_SELECT == 0x40000000
    assert proto.REG_FREQ_COUNT == 0x40000001
    assert proto.REG_FREQ_RUNNING_MAX == 0x40000005
    # Hz = count x 10 (the 10 Hz resolution of the specifications).
    assert proto.frequency_hz(123456) == 1234560
    # The ready gate: 0 means the count is ready.
    assert proto.freq_ready(0x00) is True
    assert proto.freq_ready(0x01) is False
    with pytest.raises(ValueError):
        proto.freq_ready(b"")  # type: ignore[arg-type]


def test_frequency_counter_period_convention():
    # The device's own display convention: zero frequency reads ">100ms".
    assert proto.period_display(0) == ">100ms"
    assert proto.period_display(10) == "100ms"  # 1/10 Hz = 100 ms
    assert proto.period_display(1000) == "1ms"
    assert proto.period_display(2_500_000) == "400ns"


def test_frequency_poll_interval_floor():
    # Round-robin polling waits longer than 75 ms between cycles.
    assert proto.FREQ_POLL_INTERVAL_MIN_MS > 75


def test_frequency_round_robin_lag_plan():
    # One-iteration lag: select N+1, then read N, over the four channels.
    plan = proto.freq_round_robin(4)
    assert plan == [(1, 0), (2, 1), (3, 2), (0, 3)]
    with pytest.raises(ValueError):
        proto.freq_round_robin(5)  # only four counter channels exist


def test_reader_column_bounds_settled():
    # SDR buffers 4096 columns (0xFFF bounds); DDR buffers 2048 (0x7FF).
    assert proto.SDR_COLUMN_COUNT_MAX == 0xFFF
    assert proto.DDR_COLUMN_COUNT_MAX == 0x7FF
    assert proto.DDR_COLUMN_COUNT_MAX == proto.COLUMN_COUNT_MAX
    # N = 0x7FF - trigger position for BOTH readers.
    assert proto.columns_from_trigger_position(0) == 0x7FF
    assert proto.columns_from_trigger_position(5) == 0x7FA


def test_trigger_position_words_branches():
    # Mode flag not 1: +7 / -7, no division.
    assert proto.trigger_position_words(0, 1, 100) == (107, 93)
    # Mode flag 1, clock type 2: +35 / -30.
    assert proto.trigger_position_words(1, 2, 100) == (135, 70)
    # Mode flag 1, other clock types: +7 / -7, then divide by clock type.
    assert proto.trigger_position_words(1, 3, 300) == (307 // 3, 293 // 3)
    # Clock type 4 is not implemented.
    with pytest.raises(ValueError):
        proto.trigger_position_words(1, 4, 100)
    with pytest.raises(ValueError):
        proto.trigger_position_words(1, 5, 100)


def test_trigger_position_write_frames():
    # Registers 0x100004 and 0x100006, LE16 payloads, C1 frames.
    frames = proto.trigger_position_frames(0, 1, 100)
    assert len(frames) == 2
    assert frames[0] == proto.frame_c1(proto.wire_address(0x100004), proto.payload_word(107))
    assert frames[1] == proto.frame_c1(proto.wire_address(0x100006), proto.payload_word(93))


def test_term_states_pack_lsb_first():
    # 34 term states, channel i at bit i: channel 0 is the least significant.
    # 0 = don't care, 1 = plane A, 2 = plane B, 3 = both.
    terms = [0] * 34
    terms[0] = 1  # channel 0 -> plane A, bit 0
    terms[33] = 2  # channel 33 -> plane B, bit 33
    terms[17] = 3  # both planes, bit 17
    mask_a, mask_b = proto.pack_term_states(terms)
    # The sender accumulates from channel 33 down to 0, so bit k = channel k.
    # Plane A takes states 1 and 3; plane B takes 2 and 3.
    assert mask_a == (1 << 0) | (1 << 17)
    assert mask_b == (1 << 33) | (1 << 17)
    # 40-bit carriers, fitting the usbWrite40 payloads.
    proto.payload_40(mask_a)
    proto.payload_40(mask_b)
    with pytest.raises(ValueError):
        proto.pack_term_states([0] * 33)
    with pytest.raises(ValueError):
        proto.pack_term_states([4] + [0] * 33)


def test_sequencer_write_plan():
    # The plan opens with the pattern planes, then the edge planes, then the tail.
    # The four Value-term registers are sent only when range_active is true.
    # when terms AND state terms are active; the condition rows drop
    # without terms and the state rows drop without state terms.
    terms = [0] * 34
    terms[0] = 1
    writes = proto.sequencer_write_plan(
        segment=0,
        terms=terms,
        state_terms_active=True,
        term_type=1,
        dwell1=0,
        condition_mask_a=1 << 33,
        condition_mask_b=0,
        state_mask_a=0,
        state_mask_b=0,
        control=0,
        match_mask=0xFF,
        param1=100,
        param1_dword=True,
        param2=7,
        param2_dword=False,
        flag=0,
        match_and=0,
        control2=0,
    )
    assert len(writes) == 11  # pattern pair, edge pair, seven tail rows
    # Without state terms the two state-mask rows drop: 13 writes.
    writes_no_state = proto.sequencer_write_plan(
        segment=0,
        terms=terms,
        state_terms_active=False,
        term_type=1,
        dwell1=0,
        condition_mask_a=1 << 33,
        condition_mask_b=0,
        state_mask_a=0,
        state_mask_b=0,
        control=0,
        match_mask=0xFF,
        param1=100,
        param1_dword=True,
        param2=7,
        param2_dword=False,
        flag=0,
        match_and=0,
        control2=0,
    )
    assert len(writes_no_state) == 9
    base = proto.SEQUENCER_SEGMENT_BASES[0]
    assert base == 0x200000
    order = [(register, len(payload)) for register, payload, _ in writes]
    assert order[0] == (base + 0x00, 5)  # pattern plane A
    assert order[1] == (base + 0x05, 5)  # pattern plane B
    assert order[2] == (base + 0x29, 5)  # edge plane A
    assert order[3] == (base + 0x2E, 5)  # edge plane B
    assert order[4] == (base + 0x18, 1)  # control byte
    assert order[5] == (base + 0x19, 1)  # match mask
    assert order[6] == (base + 0x0E, 4)  # param 1 as dword
    assert order[7] == (base + 0x0A, 2)  # param 2 as word
    assert order[-1] == (base + 0x17, 1)  # control byte 2
    # A plain edge or pattern plan carries no Value-term register.
    registers = {register for register, _, _ in writes}
    assert not registers & {base + 0x12, base + 0x1A, base + 0x1F, base + 0x24}
    # Segment 1 uses the 0x400000 base, the 2^22 bank.
    writes1 = proto.sequencer_write_plan(
        segment=1,
        terms=terms,
        state_terms_active=False,
        term_type=1,
        dwell1=0,
        condition_mask_a=1 << 33,
        condition_mask_b=0,
        state_mask_a=0,
        state_mask_b=0,
        control=0,
        match_mask=0,
        param1=0,
        param1_dword=False,
        param2=0,
        param2_dword=False,
        flag=0,
        match_and=0,
        control2=0,
    )
    assert all(register >= 0x400000 for register, _, _ in writes1)
    assert proto.SEQUENCER_SEGMENT_BASES == (0x200000, 0x400000)
    with pytest.raises(ValueError):
        proto.sequencer_write_plan(
            segment=2, terms=terms, state_terms_active=False, term_type=0, dwell1=0,
            condition_mask_a=0, condition_mask_b=0, state_mask_a=0,
            state_mask_b=0, control=0, match_mask=0, param1=0,
            param1_dword=False, param2=0, param2_dword=False,
            flag=0, match_and=0, control2=0,
        )


def test_wire_address_families_low16():
    # The record's register addresses encode low-16 (the doc addresses are
    # authoritative); segment_of carries each one's page in the C3 select.
    assert proto.wire_address(0x40000000) == 0x0000
    assert proto.wire_address(0x40000001) == 0x0001
    assert proto.wire_address(0x40000005) == 0x0005
    assert proto.wire_address(0x100004) == 0x0004
    assert proto.wire_address(0x100006) == 0x0006
    assert proto.wire_address(0x200012) == 0x0012
    assert proto.wire_address(0x600012) == 0x0012


# --- The C3 page-select model (benchweave#562 item 1): a register is named
# --- by a C3 frame carrying addr >> 16, then the C1/C2 frame's low word. ---
#
# The code ran this model while its own comments still described the
# addenda-5/6 "no address on the wire" reading; the correction was lost
# once (commit f85452d). These pins hold the model the code runs.


def test_segment_of_is_the_c3_page_select():
    """``segment_of`` is ``addr >> 16``: the page the C3 frame selects.

    Hand-derived from the record's register map (§C: "a register is
    selected by a C3 frame carrying addr >> 16") and Session findings
    addendum 26. Among the pages below are the four the 2026-10-28 session
    exercised live (issue #562; record, Section 5d addendum of that
    evening): 0x0010, 0x4000, 0x0200 and 0x2000.
    """
    assert proto.segment_of(proto.REG_STATUS) == 0x0010  # 0x100000
    assert proto.segment_of(proto.REG_TRIGGER_POSITION) == 0x0010  # 0x10000A
    assert proto.segment_of(proto.REGISTER_TRIGGER_MASK_A) == 0x0100  # 0x01000003
    assert proto.segment_of(proto.ENGINE_ENABLE_REGISTER) == 0x0100  # 0x01000000
    assert proto.segment_of(proto.REG_FREQ_SELECT) == 0x4000  # 0x40000000
    assert proto.segment_of(proto.PLANE_D0_D7) == 0x0200  # 0x02000101
    assert proto.segment_of(proto.REG_CLOCK_A) == 0x2000  # 0x20000000
    with pytest.raises(ValueError, match="16-bit select field"):
        proto.segment_of(1 << 32)
    with pytest.raises(ValueError, match="nonnegative int"):
        proto.segment_of(-1)
    with pytest.raises(ValueError):
        proto.segment_of(True)  # type: ignore[arg-type]


def test_low_word_collision_is_resolved_by_the_segment():
    """Families that share a low word differ in the page the C3 selects,
    which is why ``wire_address`` masks instead of refusing."""
    status, counter = proto.REG_STATUS, proto.REG_FREQ_SELECT
    assert proto.wire_address(status) == proto.wire_address(counter) == 0x0000
    assert (proto.segment_of(status), proto.segment_of(counter)) == (0x0010, 0x4000)
    # Sequencer segments 0 and 1 share every offset word.
    segment_0, segment_1 = proto.SEQUENCER_SEGMENT_BASES
    assert proto.wire_address(segment_0 + 0x18) == proto.wire_address(segment_1 + 0x18) == 0x0018
    assert proto.segment_of(segment_0) == 0x0020
    assert proto.segment_of(segment_1) == 0x0040
    # The three addresses the old comment said were refused all encode.
    colliding = (0x1000000, 0x2000000, 0x40000000)
    assert [proto.wire_address(register) for register in colliding] == [0, 0, 0]


def test_c3_page_select_frames_match_the_record_table():
    """``frame_c3(segment_of(register))`` is the five-byte select the record
    tabulates (Session findings addendum 26), hand-expanded little-endian:
    ``C3 seg_lo seg_hi 00 00``."""
    table = {
        proto.REG_STATUS: "C3 10 00 00 00",  # the status read, page 0x0010
        proto.REGISTER_TRIGGER_MASK_A: "C3 00 01 00 00",  # mask A, page 0x0100
        proto.REG_FREQ_SELECT: "C3 00 40 00 00",  # the counter bank
        proto.PLANE_D0_D7: "C3 00 02 00 00",  # the sample page
        proto.REG_CLOCK_A: "C3 00 20 00 00",  # the clock bank
    }
    for register, wire in table.items():
        assert proto.frame_c3(proto.segment_of(register)) == bytes.fromhex(wire), hex(register)


def test_parse_c3_ack_accepts_the_observed_acks():
    """The three-byte C3 ACK, hand-recorded on the device.

    Issue #562 (2026-10-28): two consecutive frames answered ``C3 00 09``
    then ``C3 00 0A``, the command counter advancing across them. The
    record (Bench addendum 5 to addendum 10): ``C3 00 01``, ``C3 00 32``,
    ``C3 00 5B`` across one run.
    """
    assert proto.parse_c3_ack(bytes.fromhex("C3 00 09")) == ReplyFrame(0xC3, 0x09, 0, b"")
    assert proto.parse_c3_ack(bytes.fromhex("C3 00 0A")) == ReplyFrame(0xC3, 0x0A, 0, b"")
    assert proto.parse_c3_ack(bytes.fromhex("C3 00 01")).counter == 0x01
    assert proto.parse_c3_ack(bytes.fromhex("C3 00 32")).counter == 0x32
    assert proto.parse_c3_ack(bytes.fromhex("C3 00 5B")).counter == 0x5B


@pytest.mark.parametrize(
    "wire",
    [
        "C1 00 09",  # a write ACK left in the pipe
        "C2 00 09",  # a read reply left in the pipe
        "C3 01 09",  # second byte not 00
        "C3 00",  # short
        "C3 00 09 00",  # long
        "",  # a quiet line
    ],
)
def test_parse_c3_ack_refuses_every_other_shape(wire):
    """A mis-read reply must not pass as an ACK: another command's echo, a
    non-zero second byte, or any length but three."""
    with pytest.raises(ValueError):
        proto.parse_c3_ack(bytes.fromhex(wire))


def test_parse_c3_ack_refuses_non_bytes():
    with pytest.raises(ValueError):
        proto.parse_c3_ack("C3 00 09")  # type: ignore[arg-type]


# --- Fold-in round 3 (RED first): the reply grammar (hardware-proven
# 2026-10-26 wire truth, issue #562 / tools/write_probe.c). ---

def test_parse_reply_real_probe_bytes():
    # Hand-recorded from the 2026-10-26 addr_probe run (count=4 @ 0x0000):
    # count+4 = 8 bytes: header C2 00 19 00 + four zero payload bytes.
    # Four-byte header, settled by the bench tools (freq_probe.c states
    # "header is 4 bytes"; vocab_probe.c reads payload at buf[4+k]).
    frame = bytes.fromhex("C200190000000000")
    r = parse_reply(frame)
    assert r == ReplyFrame(cmd_echo=0xC2, counter=0x19, aux=0x00,
                           payload=bytes(4))


def test_parse_reply_exposes_payload_be_value():
    r = parse_reply(bytes.fromhex("C2001A00" "0000000A"))
    assert int.from_bytes(r.payload, "big") == 10


def test_parse_reply_wrong_cmd_refuses():
    with pytest.raises(ValueError, match="command echo"):
        parse_reply(bytes.fromhex("C3001900000000"), expected_cmd=CMD_READ)


def test_parse_reply_second_byte_must_be_zero():
    with pytest.raises(ValueError, match="second byte"):
        parse_reply(bytes.fromhex("C2011900000000"))


def test_parse_reply_short_refuses():
    with pytest.raises(ValueError, match="at least 4"):
        parse_reply(bytes.fromhex("C20019"))


def test_parse_write_ack_real_probe_bytes():
    # Hand-recorded from write_probe: write to 0x0008 acked "C1 00 37".
    r = parse_write_ack(bytes.fromhex("C10037"))
    assert r == ReplyFrame(cmd_echo=CMD_WRITE, counter=0x37, aux=0, payload=b"")


def test_parse_write_ack_wrong_length_refuses():
    with pytest.raises(ValueError, match="exactly 3"):
        parse_write_ack(bytes.fromhex("C100"))
    with pytest.raises(ValueError, match="exactly 3"):
        parse_write_ack(bytes.fromhex("C1003700"))


# --- Sibling wire-truth round (main #562), ported into the superset -------


def test_hardware_observed_reply_grammar():
    """The reply grammar pinned by hardware (record section 10 and
    addendum 76).

    Total length is the requested count plus four: FOUR header bytes then
    ``count`` payload bytes. The request's length field carries
    ``count - 1``. The header size is settled by the bench tools.
    """
    assert proto.READ_REPLY_HEADER_BYTES == 4
    assert proto.WRITE_ACK_BYTES == 3
    # About 119 ms observed per write; poll loops pace at this cadence.
    assert proto.WRITE_ACK_LATENCY_MS == 119


def test_reply_length_rule_is_resolved():
    """Total = count + 4, split four header bytes then `count` payload.

    The count field in the REQUEST carries ``count - 1`` (an L+1 encoding),
    which is why the total is larger than the raw field. Both parsers now
    agree on the split, not only the total; the four-byte header comes
    from the bench tools that produced the measurements.
    """
    for count in (1, 4, 8, 0x7FF):
        frame = bytes([0xC2, 0x00, 0x40, 0x00]) + bytes(count)
        assert len(frame) == proto.read_reply_length(count)
        assert len(proto.parse_reply(frame).payload) == count
        counter, data = proto.parse_read_reply(frame, count)
        assert (counter, len(data)) == (0x40, count)


def test_forbidden_wake_byte_is_named():
    """Writing 0x61 to 0x00100000 faults the device (record addendum 76).

    The prohibition is carried as named constants so no client re-derives
    it, and the plugin sends no init write at all.
    """
    assert proto.FORBIDDEN_WAKE_BYTE == 0x61
    assert proto.FORBIDDEN_WAKE_ADDRESS == 0x00100000


def test_command_baud_default_and_the_load_arithmetic():
    """The default baud op carries the command rate, and the load arithmetic
    holds.

    The adapter configures at ``LOAD_BAUD``: ``_action_configure_fpga``
    raises the line before the load pass (the configure_fpga tests script
    that exchange), and the resync flush restores ``INIT_BAUD`` through the
    default asserted here. An earlier revision carried a `CONFIG_BAUD =
    3000000` constant that no code path transmitted, asserted by a test that
    only proved the constant equalled itself, under a name and docstring
    saying the load rode INIT_BAUD with no faster path. The arithmetic is
    what matters and it lives here now: 8N1 costs ten bit times per byte, so
    460800 carries 46,080 B/s and a 1,057,840-byte slot needs 22.96 s. A 3
    Mbaud line would still need 3.53 s, which is why the records' old
    "~1.4 s" claim was impossible.
    """
    assert proto.ftdi_set_baud() == {
        "kind": "ftdi_control", "op": "set_baud", "baud": proto.INIT_BAUD,
    }
    assert not hasattr(proto, "CONFIG_BAUD")
    slot_bytes, bits_per_byte = 1_057_840, 10
    assert round(slot_bytes / (proto.INIT_BAUD / bits_per_byte), 2) == 22.96
    assert round(slot_bytes / (3_000_000 / bits_per_byte), 2) == 3.53


def test_read_reply_length_rule():
    # The reply runs the requested count plus four bytes.
    for count in (1, 4, 8, 0x7FF):
        assert proto.read_reply_length(count) == count + proto.READ_REPLY_HEADER_BYTES


def test_parse_read_reply_shape():
    # The observed frame: C2, 00, counter, aux (four header bytes), then
    # `count` payload bytes. Total length is the requested count plus four.
    # The four-byte header is settled by the bench tools that measured the
    # device (freq_probe.c: "header is 4 bytes"; vocab_probe.c reads
    # buf[4+k]), so this splitter agrees with parse_reply.
    frame = bytes([0xC2, 0x00, 0x35, 0x00]) + b"\x00" * 4
    counter, data = proto.parse_read_reply(frame, 4)
    assert counter == 0x35
    assert data == b"\x00" * 4
    # The data bytes are returned verbatim; nothing decodes them.
    frame = bytes([0xC2, 0x00, 0x36, 0x00]) + b"\x01\x02\x03"
    counter, data = proto.parse_read_reply(frame, 3)
    assert counter == 0x36
    assert data == b"\x01\x02\x03"
    with pytest.raises(ValueError):
        proto.parse_read_reply(bytes([0xC1, 0x00, 0x37]) + b"\x00" * 5, 4)  # wrong echo
    with pytest.raises(ValueError):
        proto.parse_read_reply(bytes([0xC2, 0x01, 0x37]) + b"\x00" * 5, 4)  # byte 1 not 00
    with pytest.raises(ValueError):
        proto.parse_read_reply(bytes([0xC2, 0x00, 0x37]) + b"\x00" * 4, 4)  # short
    with pytest.raises(ValueError):
        proto.parse_read_reply(bytes([0xC2, 0x00, 0x37]) + b"\x00" * 6, 4)  # long


def test_parse_write_ack_shape():
    # Exactly three bytes: C1, 00, the command counter. The superset
    # parser returns the ReplyFrame; the counter rides .counter (the
    # sibling's int-returning form, adapted at its call site).
    assert proto.parse_write_ack(bytes([0xC1, 0x00, 0x3C])).counter == 0x3C
    with pytest.raises(ValueError):
        proto.parse_write_ack(bytes([0xC1, 0x00, 0x3C, 0x00]))  # too long
    with pytest.raises(ValueError):
        proto.parse_write_ack(bytes([0xC2, 0x00, 0x3C]))  # wrong echo
    with pytest.raises(ValueError):
        proto.parse_write_ack(bytes([0xC1, 0x01, 0x3C]))  # byte 1 not 00
    with pytest.raises(ValueError):
        proto.parse_write_ack(b"")  # empty


def test_command_counter_continuity():
    """One counter covers reads and writes (record section 10): a
    contiguous step is ok, a skipped value means a lost frame, a repeat
    means a duplicate. The counter is one byte, so continuity is modular
    (fold R1): 0xFF to 0x00 continues and does not gap — the same rule
    the adapter's counter view enforces."""
    assert proto.counter_step(0x35, 0x36) == "ok"
    assert proto.counter_step(0x4E, 0x4F) == "ok"
    assert proto.counter_step(0x3B, 0x3D) == "gap"  # one command lost
    assert proto.counter_step(0x3C, 0x3C) == "repeat"  # duplicate frame
    assert proto.counter_step(0xFF, 0x00) == "ok"  # modular wrap (fold R1)

# --- Guide section 5: one page-exchanged image per load (addendum 82/83) ---

def test_image_for_load_exchanges_first_two_pages():
    # Eight slots of 513*16 = 8208 bytes each, slot 1 page-tagged so the
    # exchange is visible. image_for_load composes extract_ccf_slot with
    # swap_first_pages: out comes slot 1 alone, first two pages exchanged.
    def page(tag):
        return bytes([tag]) * 4096
    count = str(513 ^ proto.CCF_XOR_KEY).encode()
    line = b",".join([count] * 9) + b"\n"
    slot0 = b"\xee" * 8208
    slot1 = page(0xCC) + page(0xDD) + b"\x0b" * 16  # 8208, two full pages + tail
    body = slot0 + slot1 + b"\xee" * (8208 * 6)
    raw = line + body
    header = proto.parse_ccf_header(raw)
    image = proto.image_for_load(raw, header, 1)
    assert image == page(0xDD) + page(0xCC) + b"\x0b" * 16
    assert len(image) == 8208


def test_image_for_load_rejects_short_slot():
    # Two pages are the exchange minimum; a 64-byte slot cannot be loaded.
    count = str(4 ^ proto.CCF_XOR_KEY).encode()
    line = b",".join([count] * 9) + b"\n"
    raw = line + b"\x00" * (8 * 64)
    header = proto.parse_ccf_header(raw)
    with pytest.raises(ValueError):
        proto.image_for_load(raw, header, 0)
