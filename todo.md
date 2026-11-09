# todo — active section (train keeps running; deferrals named)

## Deferrals (owner named, not silent holds)

- [ ] DEFERRED → PRINCIPAL: six iCloud sync duplicates (`* 2.*` files) —
      one rm pass when you say.
- [ ] WATCH → SDK lane: global benchweave-sdk CLI 0.4.1 refuses the
      descriptor's otdp pin 0.2.4 (served tops at 0.2.2). Pinned 0.24.0
      is green; matters only at the next SDK pin bump. Tell the d9
      session when that bump starts.

## Active

- [x] FIRST REAL CAPTURE (doccap-run1, addendum 83) + reproducible
      (doccap-run2, addendum 84). The whole prior failure arc ran a
      device faulted by eight-image whole-body streams.
- [x] Phase 5 adapter port LANDED (ddf6eda + 5c07c5a): configure_fpga
      loads one page-exchanged image at 3 Mbaud, guide-verbatim.
- [ ] NEXT (hardware returns tonight — HOLD until then): bench-validate
      the plugin's own configure_fpga against the live device (the
      recipe is proven as a tool; the adapter's transfer-layer version
      of it is not yet), then read_samples against a fresh capture. One
      continuous session; a mid-session close/reopen desyncs (ee-class
      law). The unconfigure prologue (4a8562b) handles the
      already-configured state the device is in right now.
- [ ] Frequency-counter cross-check: fold the section 10 reads (two
      reads, discard the first) INTO doccap on the live session that
      just captured — a fresh process desyncs on a configured device.
      May need capture ARMED, not completed.
- [ ] Phase 3 vectors: journal a working session (record_device_session)
      once the adapter validates, and pin vectors.json rows from it —
      fixtures regenerate from device captures, never hand-edited.
- [ ] d9 test-vehicle work when a request arrives — PRIORITY OVERRIDES ALL
      LOCAL ROWS (principal directive); blocked-on-SDK/gateway items get
      messaged to the d9 session for THEIR todo, per the same directive.
