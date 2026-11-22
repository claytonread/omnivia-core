# C11 B2 "Write summary artifact" producer-step seam (22 November 2026)

Development-trust record. No route, IPC, producer registration, activation or publication
was added. Matrix remains 107/151.

Core evidence base: `/Users/claytonread/Projects/worktree-omnivia-core-r151-artifact-producer`
branch `codex/core-r151-artifact-producer` at `7a4a652b` (artifact foundation `84799a4a`
plus R20 fix `16380f64` plus the C11 custody/writer/registration commits).

## What Core B2 already provides

- `workflow.start` seals a Workflow plan, admits one canonical Run, binds the plan and
  opens every plan step as `workflow.<route>` through `open_workflow_runtime_steps`
  (`service/workflow_runtime.py`). The step rows are production, immutable and derived
  from the sealed plan.
- `RuntimeScheduler.claim_next` opens the application/runtime attempt and hands out a
  `RuntimeClaim`; settlement advances dependencies and terminalises the step/run
  (`service/runtime_scheduler.py`, `test_t0693_workflow_live_runtime.py`).
- The C11 Core writer entry is already present:
  `write_activity_summary_artifact` in `service/chat_summary_artifact.py`, with durable
  bytes, 0019 row, 0097 reference, blob-catalogue registration, receipt/read-back and the
  empty/aborted/revision/`declared_none` behaviour covered by tests.

## What is missing, and why it is not a small caller

1. **No named B2 step.** There is no sealed Workspace Activity Summary Workflow plan (or
   route/step registration) whose step is the owner's "Write summary artifact". A caller
   with no admitted step would be an inert function claiming integration it does not have.
2. **No canonical step executor.** The scheduler claims and settles work, but Core ships
   no production executor that turns a `RuntimeClaim` into a step implementation call.
   `execution/workflow.py` (`StepRouter`, `DeterministicImplementationRegistry`) is an
   in-memory conformance oracle and states it never writes canonical state; no service
   module imports it. `execution/implementations.py` is likewise not wired to the
   canonical runtime scheduler.
3. **No producer port implementation.** `chat_workspace_activity_summary.py` defines
   `RunAdmissionPort` as a protocol only; there is no production admission driver that
   admits the occurrence's Run/step, hands its claim to a producer caller, and settles the
   step with the artifact receipt.
4. **No summary source/summariser wiring.** The composition takes the completed-Run read
   scope, an injected summariser and the custody writer port; none is reachable from B2
   today (the custody half now exists, the source/summariser/admission wiring does not).
5. **No settlement/authorisation contract for the step outcome.** Preserving the
   aborted/late-revision/empty rules needs the step driver to settle failure/cancellation
   and to make the receipt/card facts visible to the initiating user; that is part of the
   same B2 producer driver, not the writer.
6. **Platform decoder parity** for `artifact.card` remains the cross-repo registration
   half (registry version 5 in Core).

## Exact next change (not implemented here)

A separate B2 producer-driver task must:

- seal/register the named Workspace Activity Summary Workflow plan and its deterministic
  "Write summary artifact" step route in the owning Core registry;
- add the canonical deterministic implementation descriptor and the scheduler claim →
  implementation dispatch seam (or an explicit decision that the worker lives outside
  Core), with the B2 admission gate;
- implement the producer caller: authorised completed visible Runs → summary bytes (via
  the summariser port) → `write_activity_summary_artifact` → receipt/card facts → step
  success/failure/cancellation settlement; and
- bind the matching Platform `artifact.card` decoder before activation.

Until that driver exists, the B2-facing writer is complete and disabled; the missing
chain is the named step + claim/execution driver, not a wrapper around the writer.
