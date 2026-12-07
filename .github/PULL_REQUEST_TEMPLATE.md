## Intent

<!-- What this change is for, not how it works. One or two sentences. -->

**Issue:** <!-- the tracker issue this closes or advances, for example `Closes #14` -->

**Door:** `two-way` | `one-way`
<!--
`two-way`: cheap to reverse. Ship it, change it if wrong.
`one-way`: expensive to undo, such as a wire dialect, a stored capture, a
change to the adapter's load path or a published descriptor. Spend the review
here, and say below what cannot be undone.
-->

**What cannot be undone:** <!-- only when Door is `one-way` -->

**Cleanup:** `none` | `needed` | `done`
<!--
`none`: no leftover old path.
`needed`: something is left to delete later. Say what, below.
`done`: the leftovers were removed in this change.
-->

**What to delete:** <!-- only when Cleanup is `needed` -->

## Change

<!-- What changed, and why. If the reason is not obvious, say it here. -->

**Not done:** <!-- work this pull request leaves out, or `none` -->

**Decisions made without the requester:** <!-- or `none` -->

## System

<!--
Which building blocks this change touches, comma-separated, and whether it
composes, extends or adds: `adapter`, `protocol`, `wire`, `wire_plan`,
`contracts`, `vectors`, `descriptor`, `ui`, `skills`.
-->

- Blocks:
- Grade: `composes` | `extends` | `adds`

## Verification

<!-- The commands you ran and their results, not a claim that it works. -->
