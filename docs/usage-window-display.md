# Usage window display contract

## ADR: Provider payload order does not set AGY display order

Accepted on 2026-12-15. This covers the display of Antigravity (AGY)
quota windows, not quota calculation or model routing.

Render each AGY pool with the short window first in both the original
Paseo view and the Activity view. Identify the windows by the exact
provider + stable window ID contract, not by labels, locale, reset time,
duration alone, or raw payload order.

| Pool | First | Second |
| --- | --- | --- |
| Gemini | `gemini-5h` | `gemini-weekly` |
| Claude/GPT (AGY 3p) | `3p-5h` | `3p-weekly` |

Place the Gemini pair before the AGY Claude/GPT pair. Do not reorder other
providers. Keep extra/unknown windows in their original positions and
do not infer a pair from an unknown ID. Omit missing windows rather than
manufacturing a value. Moving a known window changes only presentation;
keep its descriptors, value, and reset with that same ID.

**Why.** Provider lists can be weekly-first, and deferring to that order
made the AGY card inconsistent with the short-window-first convention.
This rule also keeps a short and weekly bar adjacent to the correct pool
rather than making the first short window appear to belong to another
model group.

**Required regression.** Feed `gemini-weekly, gemini-5h, 3p-weekly,
3p-5h` (the observed provider shape) and verify the DOM row order by
stable IDs in both views: `gemini-5h, gemini-weekly, 3p-5h, 3p-weekly`.
Include an incomplete/unknown-window fixture and an unrelated provider
fixture. The same data must remain associated with each window after
reordering. A textual rule alone does not replace these checks.

## Activity details and rounding

The existing 5-hour and weekly rows open a popup for their logical pool on click,
tap, Enter, or Space. Escape and outside clicks close it. This keeps the ordinary
card layout intact instead of adding a disclosure pill or shifting adjacent rows.

If both displayed observations increased and the 5-hour increase is larger than
its rounding uncertainty, a weekly increase that could still be zero can be
shown as a broad preliminary interval in the popup. It does not draw ticks or
imply a slot count: dividing by its zero lower bound would falsely imply a
bounded number of slots. Flat, contradictory, and unavailable observations do
not produce estimates.


The 5h elapsed-time marker is not a consumption estimate: an older sample can
still provide a valid reset time. Draw it while the reported 5h window contains
the current time, and hide it if the reset is missing, expired, or more than 5h
ahead. Freshness remains necessary for usage-derived weekly overlays.
