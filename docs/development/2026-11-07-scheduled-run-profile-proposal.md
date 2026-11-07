# Scheduled-run profile: proposal for owner approval (7 Nov 2026)

**Decision this serves:** A12 in the PM 7 Nov decision sheet (`docs/tasks/2026-11-07-DECISION-SHEET-approved.md`): "Core proposes and enforces a versioned, finite scheduled-run profile. Clayton approves the proposed ceilings before activation."

**Status:** a proposal. Nothing is active. Slice 8 (activation) stays unwired.

**What it is:** `scheduled-run-v1`, in `packages/omnivia-core-runtime/src/omnivia_core_runtime/service/scheduled_run_profile.py`.
- The proposal as published, with both owner inputs open, has digest `7a5b3202…990bd0`. The digest changes when any ceiling changes, or the 24-hour window the daily ceiling counts over.
- Its per-Run ceilings are B2's pilot policy `b2-pilot-v1`, pinned by that policy's digest, `23f6a0a8…446935`.

**Why it needs its own profile:** a scheduled run is detached background work. The B2 pilot profile excludes that work: it "does not enable delegated Agents, detached background work …" (4 Nov §5). Packet O5 therefore gives scheduling its own profile.

## Proposed values

| Ceiling | Proposed value | Basis | Behaviour at the limit |
|---|---|---|---|
| **Per Run:** execution window | **300,000 ms**, counted from first dispatch | B2's selected ceiling, reused (4 Nov §5). That section calls its values "conservative operating choices … not statistically validated". The B2 corpus of 604 settled attempts measured p99 23.4 s and a maximum of 54.5 s per attempt. | No further dispatch (`window_expired`). The run driver asks the Run's own stop to cancel it. A local timeout does not prove the external call stopped (4 Nov §5), so the Run stays unresolved until it is reconciled. While it is unresolved, it holds the next occurrence. |
| **Per Run:** attempts | **8** | B2's selected ceiling, reused. | No further attempt (`attempts_exhausted`). The dispatcher never retries an occurrence itself: each occurrence has one key, and a second dispatch is a replay. |
| **Per Run:** generated content | **262,144 bytes** | B2's selected ceiling, reused. The executor already refuses response text above the same 262,144 bytes (`MAX_RESPONSE_TEXT_BYTES`). | No further dispatch (`content_exhausted`). |
| **Per Run:** provider tokens | **65,536** | B2's selected ceiling, reused. It is an accounting allowance, not a hard cap. | B2's own arithmetic, `may_dispatch`. A reservation larger than the remaining allowance is refused (`reservation_exceeds_allowance`), never shrunk to fit. An exhausted allowance is refused (`allowance_exhausted`). Unreported usage is not zero: it refuses with `usage_unresolved`. |
| **Per workspace:** concurrent scheduled runs | **1** unresolved at a time | B2's single execution slot, reused. The B2 corpus observed a maximum concurrency of 1. | While the slot is held, a due occurrence of **any** schedule is dead-lettered once as `automation_concurrency`, 0043's existing reason. It is never queued or caught up. |
| **Per workspace:** occurrences posted in any trailing 24 hours | **Owner input**, no proposed value | No measurement exists. The B2 corpus is interactive chat, and no scheduled workload has run. | Unset: the profile is incomplete, see below. At the ceiling, the occurrence is withheld and nothing is recorded. Once it is too late to post, the existing rule records it in a `missed` gap, and it is never caught up. Posting resumes when the 24-hour count falls below the ceiling. |
| **Per schedule:** longest catch-up window | **Owner input**, no proposed value | No basis exists. The packet chose no default window (1 Nov §13: "Do not invent numeric limits"). The contract already caps a schedule's own window at 86,400,000 ms (`DurationMs`). | A schedule's declared window counts only up to this ceiling. An occurrence later than that is `missed`. |
| **The profile itself** | complete only once both owner inputs are set | R151.D15: "Unsupported profiles are refused." | Incomplete (`profile_incomplete`): nothing is posted, nothing is dispatched and nothing new is recorded. Each occurrence becomes `missed` once it is too late. |

## Where each limit is enforced

- **Occurrence limits** (concurrency, the 24-hour ceiling, the catch-up ceiling, an incomplete profile):
  - `admit_occurrence` and `catch_up_us` decide them;
  - `ScheduleDispatcher` (`service/trigger_dispatch.py`) calls them on every post;
  - the dispatcher is still constructed by nothing in production.
- **Per-Run limits** (window, attempts, content, tokens):
  - `may_dispatch_attempt` decides them;
  - it has no caller until a run driver enforces B2's per-Run ceilings, which is B2 step 6.
- **No migration:** every outcome above uses a record that already exists:
  - a 0043 dead letter;
  - a 0091 `missed` gap;
  - or no record at all.
- **No reason code stored:** a withheld occurrence is recorded as `missed` without saying why. Recording a reason would widen 0091's closed refusal CHECK, which needs a migration.

## Not in the profile, and why

- **B2's pending queue** (one pending request, expiring after 300,000 ms): an occurrence never queues, because overlap dead-letters it.
- **On-time tolerance** (`on_time_us`): this is how late a pass may find an occurrence and still count it on time. It is the dispatcher's own cadence, set in slice 8 together with the poll.
  - The service loop ticks every 250 ms (`main.py`).
  - The dispatcher's pass cadence has not been chosen.
- **The other R151.D15 dimensions:** memory, CPU, process count, output/log size and temporary storage.
  - A scheduled chat turn starts no Core process. The provider runs behind Platform's bridge, so Core cannot enforce memory or CPU for it.
  - The output Core reads is bounded by the content ceiling and the route's stream bounds: 4 MiB per response and 512 KiB per line.
  - These dimensions are a D15 qualification dependency, not a ceiling Core can claim here.

## Owner inputs still open

1. Approval of the four reused per-Run values and the single execution slot.
2. The number of occurrences a workspace may post in any 24 hours.
3. The longest catch-up window any schedule may use. Zero is a valid answer, and means no catch-up.
4. Whether a profile for chat turns only qualifies under D15 without Core-enforced memory and CPU limits, which Core cannot enforce for a provider that Platform runs.

## Before activation (unchanged)

All of the following must happen first:

- the owner approves this profile and sets inputs 2 and 3;
- B2 step 6 lands: a run driver that calls `may_dispatch_attempt` before each dispatch;
- D15 qualification;
- H8, for slice 7;
- slice 8 itself:
  - the wiring;
  - the scheduler security review;
  - the live direct journey;
  - the isolated-lane exercise of each limit that the decision sheet asks for;
  - an independent refute.

## Tests

- `packages/omnivia-core-runtime/tests/phase3/runtime/test_scheduled_run_profile.py` tests each ceiling at its limit and on either side of it. It also tests:
  - versioning and the digest;
  - refusal of values that are not finite counts;
  - that nothing in production uses the profile except the dispatcher.
- `packages/omnivia-core-runtime/tests/phase3/runtime/test_schedule_dispatch.py`, A12 section, runs each occurrence limit through the real dispatcher:
  - an incomplete profile;
  - the 24-hour ceiling;
  - one slot shared across two schedules;
  - the catch-up ceiling.
