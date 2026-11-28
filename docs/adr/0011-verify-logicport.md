# 0011. Simulator-only LogicPort verification

- Status: Accepted
- Date: 2026-11-29
- Issue: [#11](https://github.com/madeinoz67/plugin-logicport/issues/11)
- Deciders: Architect (proposal), Stephen Eaton ([Gate 1 approval](https://github.com/madeinoz67/plugin-logicport/issues/11#issuecomment-7247133274))

## Context

QA needs repeatable proof of capture through the real plugin adapter while keeping physical hardware outside the verification path. The [adapter lifecycle](https://github.com/madeinoz67/plugin-logicport/blob/5c92fca128bacb929bc5f2e8f890de8ec0599b89/src/logicport_plugin/adapter.py) accepts host services at `Plugin.open`, serves requests through `Plugin.execute` and closes the bound transport at `Plugin.close`. The [adapter tests](https://github.com/madeinoz67/plugin-logicport/blob/5c92fca128bacb929bc5f2e8f890de8ec0599b89/tests/test_plugin.py) already use the SDK's `MockHost`.

## Decision and contracts

- Construct the pinned SDK's scripted `MockHost` inside the verification entry point. Expose no provider-selection or device-selection path. Fail closed before use on missing fixtures or a real or unverifiable binding.
- Doctor checks fixture availability and the fixture-only binding without dispatching a request. Launch reports readiness after adapter open and static identify succeed against the mock. Drive a fixture-backed capture and check the expected result and consumption of scripted exchanges.
- Install a tripwire at the actual device-open boundary before startup. Prove it catches a deliberate synthetic invocation before any physical access, preferably with neither USB nor serial devices exposed. Require zero device-open attempts in the normal run. Unknown checks fail.
- Create gitignored `.verify/<run-id>/` directories with mode `0700` at creation. Persist allowlisted fields for fixture identity, command status, capture and cleanup. Exclude credentials. Record ownership and child process identity in a per-run manifest.
- Close the adapter and reap the verified run-owned child. Refuse cleanup on unverifiable ownership without deleting anything. Verify the child exits and the evidence survives.

## Options considered

| Option | Consequence |
| --- | --- |
| Fixture-only adapter runner | Exercises the real lifecycle and capture with a deterministic transport using the pinned SDK. |
| Capture existing test output | Smaller change and lacks separate readiness, capture and cleanup proof. |
| Full host with simulator | Covers registration and expands the scope and isolation requirements. |

## Implementation and proof

1. Add fixture-only doctor, launch and cleanup. Check missing and real binding cases, mismatched ownership and the synthetic tripwire control.
2. Add capture drive and evidence collection. Validate fixture consumption, recorded capture and exclusion of synthetic credential markers.
3. Add a valid skill name and description and feature pages for capture, descriptor, adapter and plugin UI. This can run alongside entry-point work once the command contract is fixed.
4. Execute the whole skill once from startup through cleanup. Confirm the normal run reports zero device-open attempts, the child exits and evidence remains.

## Stability boundaries, consequences and rollback

Keep production adapter, discovery, protocol, descriptor and UI contracts and the SDK pin stable. The standalone harness depends on scripted fixtures and covers their behaviour through the adapter. Roll back by reverting the verification skill and its ignore rule. No data migration is required. Keep retained evidence out of version control.
