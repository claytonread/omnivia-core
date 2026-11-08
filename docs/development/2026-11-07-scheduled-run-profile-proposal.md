# Scheduled-run profile: proposal for owner approval (7 Nov 2026)

**Decision this serves:** A12 in the PM 7 Nov decision sheet (`docs/tasks/2026-11-07-DECISION-SHEET-approved.md`): "Core proposes and enforces a versioned, finite scheduled-run profile. Clayton approves the proposed ceilings before activation."

**Status:** a proposal. Nothing is active. Slice 8 (activation) stays unwired, and the dispatcher refuses to be built under a profile the owner has not approved.

**What it is:** `scheduled-run-v1`, in `packages/omnivia-core-runtime/src/omnivia_core_runtime/service/scheduled_run_profile.py`.
- The proposal as published, with both owner inputs open, has digest `7a5b3202…990bd0`. (It was `8855b69b…7a5846` before the 24-hour window joined the digest; that value is superseded.)
- The digest names the profile id, B2's policy by its own digest, the daily ceiling, **the 24-hour window that ceiling counts over**, and the catch-up ceiling. It changes when any of them changes.
- Its per-Run ceilings are B2's pilot policy `b2-pilot-v1`, pinned by that policy's digest, `23f6a0a8…446935`. The sealed B2 pilot profile names the same policy by the same digest.
- The full digests are pinned as literals in `test_scheduled_run_profile.py`, so a change to any of the above fails a test instead of passing unnoticed.

**Why it needs its own profile:** a scheduled run is detached background work. The B2 pilot profile excludes that work: it "does not enable delegated Agents, detached background work …" (4 Nov §5). Packet O5 therefore gives scheduling its own profile.

## Proposed values

| Ceiling | Proposed value | Basis | Behaviour at the limit |
|---|---|---|---|
| **Per Run:** execution window | **300,000 ms**, counted from first dispatch | B2's selected ceiling, reused (4 Nov §5). That section calls its values "conservative operating choices … not statistically validated". The B2 corpus of 604 settled attempts measured p99 23.4 s and a maximum of 54.5 s per attempt. | No further dispatch (`window_expired`). The run driver asks the Run's own stop to cancel it. A local timeout does not prove the external call stopped (4 Nov §5), so the Run stays unresolved until it is reconciled. While it is unresolved, it holds the next occurrence. |
| **Per Run:** attempts | **8** | B2's selected ceiling, reused. | No further attempt (`attempts_exhausted`). The dispatcher never retries an occurrence itself: each occurrence has one key, and a second dispatch is a replay. |
| **Per Run:** generated content | **262,144 bytes** | B2's selected ceiling, reused. The executor already refuses response text above the same 262,144 bytes (`MAX_RESPONSE_TEXT_BYTES`). | No further dispatch (`content_exhausted`). |
| **Per Run:** provider tokens | **65,536** | B2's selected ceiling, reused. It is an accounting allowance, not a hard cap. | B2's own arithmetic, `may_dispatch`. A reservation larger than the remaining allowance is refused (`reservation_exceeds_allowance`), never shrunk to fit. An exhausted allowance is refused (`allowance_exhausted`). Unreported usage is not zero: it refuses with `usage_unresolved`. |
| **Per workspace:** concurrent scheduled runs | **1** unresolved at a time | B2's single execution slot, reused. The B2 corpus observed a maximum concurrency of 1. | While the slot is held, a due occurrence of **any** schedule is dead-lettered once as `automation_concurrency`, 0043's existing reason. It is never queued or caught up. |
| **Per workspace:** occurrences posted in any trailing 24 hours | **Owner input** for the count, no proposed value. The **24-hour length of the window is not a second input**: it is part of the digest the owner approves | No measurement exists for the count. The B2 corpus is interactive chat, and no scheduled workload has run. The window is the day the ceiling is named for (`runs_per_day`): 24 hours, 86,400,000,000 µs (`DAY_US`), a unit rather than a limit, and named in the digest as `runsWindowUs`. A different window is a different profile. | Unset: the profile is incomplete, see below. A post counts while it was observed strictly after `now − 24 h`; a dead-lettered occurrence is not a post. At the ceiling, the occurrence is **withheld**: nothing is posted and nothing is recorded for it. If the count falls below the ceiling while the occurrence can still be posted (on time, or inside the capped catch-up window), it is posted. Otherwise a later pass records it as `missed`, with no reason (see "A withheld occurrence" under "Where each limit is enforced"), and it is never caught up. |
| **Per schedule:** longest catch-up window | **Owner input**, no proposed value | No basis exists. The packet chose no default window (1 Nov §13: "Do not invent numeric limits"). The contract already caps a schedule's own window at 86,400,000 ms (`DurationMs`). | A schedule's declared window counts only up to this ceiling. An occurrence later than that is `missed`. |
| **The profile itself** | complete only once both owner inputs are set, and active only once the owner approves its digest | R151.D15: "Unsupported profiles are refused." | Incomplete (`profile_incomplete`): nothing is posted, nothing is dispatched and nothing is recorded for an occurrence while it is withheld. Each one is recorded as `missed`, with no reason, by the first later pass that finds it too late to post or finds a later occurrence due. Unapproved: the dispatcher is not built (`ProfileNotApproved`). |

## Where each limit is enforced

- **Occurrence limits** (concurrency, the 24-hour ceiling, the catch-up ceiling, an incomplete profile):
  - `admit_occurrence` and `catch_up_us` decide them;
  - `ScheduleDispatcher` (`service/trigger_dispatch.py`) calls them on every post;
  - the dispatcher is still constructed by nothing in production.
- **Per-Run limits** (window, attempts, content, tokens):
  - `may_dispatch_attempt` decides them;
  - it has no caller until a run driver enforces B2's per-Run ceilings, which is B2 step 6.
- **Approval, at activation:**
  - `ScheduleDispatcher` refuses to be built (`ProfileNotApproved`) under a profile whose digest is not in `APPROVED_PROFILE_DIGESTS`;
  - the set is empty, because both owner inputs are open: there is no complete profile to approve, and Core invents no value to make one;
  - the owner's approval is a digest literal added to that set in the change that records it, and the digest covers every ceiling, B2's policy and the 24-hour window;
  - this wires nothing: the dispatcher is still constructed by nothing in production.
- **No migration:** every outcome above uses a record that already exists:
  - a 0043 dead letter;
  - a 0091 `missed` gap;
  - or no record at all.
- **A withheld occurrence leaves no record when it is withheld, and later reads as `missed` with no reason:**
  - an occurrence is withheld when `admit_occurrence` returns `profile_incomplete` or `daily_limit_reached`. Those two reasons exist only as its return values, and nothing is written for the occurrence;
  - the existing missed rule records it in a `missed` gap, together with every other occurrence due since the last record (first due instant, last due instant, count). That happens at the first pass that finds it too late to post, or finds a later occurrence due, because only the latest due occurrence can be posted. If the count falls below the ceiling first (`daily_limit_reached` only), while it can still be posted, it is posted instead;
  - 0091 stores a `missed` record with `reason` NULL, and its CHECK requires that (`record_kind = 'missed' AND reason IS NULL`). Only a `refused` record carries a reason, and only `authority_not_current`, `conversation_unavailable` or `release_not_current`;
  - so nothing stored says the profile withheld the occurrence: it reads the same as one the service slept through;
  - recording a reason would widen that closed CHECK, which needs a migration.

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
2. The number of occurrences a workspace may post in any 24 hours. The 24-hour window is not a second input: it is part of the digest the owner approves.
3. The longest catch-up window any schedule may use. Zero is a valid answer, and means no catch-up.
4. Whether a profile for chat turns only qualifies under D15 without Core-enforced memory and CPU limits, which Core cannot enforce for a provider that Platform runs.

## Before activation

All of the following must happen first:

- the owner approves this profile and sets inputs 2 and 3, and the digest of the resulting complete profile is added to `APPROVED_PROFILE_DIGESTS` (until then the dispatcher refuses to be built);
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
  - versioning and the digest, with the real digests pinned as literals: B2's policy `23f6a0a8…446935` (and the sealed B2 pilot profile that names it), the proposal `7a5b3202…990bd0`, and a complete profile used only by that file;
  - that the 24-hour window is pinned, and that changing it changes the digest;
  - that no digest is approved yet, that an unapproved digest is refused, and that only an approved literal digest passes (a changed ceiling, owner input, per-Run policy or window is refused);
  - refusal of values that are not finite counts;
  - that nothing in production uses the profile except the dispatcher.
- `packages/omnivia-core-runtime/tests/phase3/runtime/test_schedule_dispatch.py`, A12 section, runs each occurrence limit through the real dispatcher:
  - an incomplete profile;
  - the 24-hour ceiling;
  - one slot shared across two schedules;
  - the catch-up ceiling;
  - that the dispatcher is not built under an unapproved profile, and is built when only the approval changes.
- The incomplete-profile and 24-hour-ceiling cases also pin what a withheld occurrence leaves: nothing while it is withheld, then a `missed` record with `reason` NULL once it is too late to post.
