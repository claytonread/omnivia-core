# omnivia-core-cli

`omnivia-core-cli` is the `omnivia` executable in the OmniVia Core package
topology. It parses one frozen command, calls it on a running Core Service
through `omnivia_core_client.ServiceClient`, prints the answer, and exits with
the code that answer maps to.

It owns no state. It does not create or migrate a workspace, holds no lease,
takes no lock, opens no database, and constructs no transport. The shared
client owns managed-local attach/start/reconnect. The isolated administrative
module may stop only a live, identity-corroborated local service.

The compile-time dependency boundary is the one PM ADR-036 defines: this
surface depends on the public `omnivia-core` contracts and on
`omnivia-core-client`, and neither may depend back on it.

## Invocation

```text
omnivia --installation-state ABSOLUTE_PATH --workspace-id ID [--timeout-ms N] <group> <leaf> [options]
```

`--installation-state` is **required on every command**, including the probes,
and `--workspace-id` is required on every command except the `mcp`
administration family below — which administers this installation's dedicated
MCP principals rather than calling one workspace's service, and names the
workspace it binds with its own `--workspace`. Omitting `--workspace-id`
anywhere else is a usage error, exit 2, before a socket is opened.

There is no default installation, no ambient home directory and no environment
fallback: the values that decide which service is called are always stated by
the caller. `--installation-state` must be absolute — a relative path is refused
rather than resolved against the working directory, because a trust anchor that
means different directories from different shells is not one.

`--timeout-ms` is the whole-call budget, covering the connection and the call,
default `10000`. One deadline is built before connecting and reused for the
call, so a slow connect spends the caller's budget rather than being given a
fresh one.

The parser is built from the frozen surface and from nothing else. Every command
is exactly two segments, and there is no alias, no prefix abbreviation and no
path written anywhere but `surface.py` — so a command that is not below cannot
be reached, and cannot be added without adding it to the frozen surface first.

## Service administration

The administrative commands are explicitly namespaced and do not change the
61-command application surface or the 3-probe surface:

- `service start` attaches to the selected service or uses the shared managed
  local launcher and waits for a live readiness answer.
- `service status` dials without starting and reports only a live answer.
- `service stop` dials first, corroborates the published process identity,
  requests graceful shutdown, then waits for both descriptor withdrawal and
  process exit. It never removes the descriptor itself. A published endpoint
  that does not answer is `stop_not_running` only when the recorded pid no longer
  exists; otherwise it remains `stop_service_unreachable`.

A service started by `service start` keeps running after the command exits; only
`service stop` ends it. Workspace ownership, service lifetime and macOS
permissions are described in
[Shared Core installation](../../docs/distribution/shared-core-installation.md#headless-service-operation).

Each accepts `--json` and emits one version-2 lifecycle adapter document. The
optional `safe_status` is encoded as `CoreSafeStatusV1`; it carries no endpoint,
pid, path, service-instance identity, credential, exception, or launcher output.
Its target is derived from the explicitly selected installation-state and
workspace id, with opaque references that reveal neither local path nor endpoint.

## Installed MCP administration

R004 section 9.2's installed experience, as a separate owner/administrator
command family. None of it is in `OPERATION_CATALOGUE`, has a schema, or can be
named by an MCP tool: configure mints authority, and authority a model could
mint is not authority.

```text
omnivia --installation-state ABSOLUTE_PATH mcp configure \
    --host claude-code|codex --workspace ID --profile restricted|authoring
omnivia --installation-state ABSOLUTE_PATH mcp status [--host HOST] [--json]
omnivia --installation-state ABSOLUTE_PATH mcp revoke [--host HOST]
```

`--host` and `--profile` are closed vocabularies and `--workspace` is checked
against the contract's own identifier grammar. There is no scope, capability,
purpose, principal, path, endpoint or credential flag, and there must not be:
the rights a profile implies are derived by the authoritative service from the
frozen catalogue, and the protected configuration path is a function of the
installation root and the host.

`mcp configure` provisions or re-provisions one host's dedicated principal at
the installation service, writes the bearer straight into this installation's
owner-private credential store, publishes an owner-private
`omnivia.mcp-config.v1` atomically, and verifies the installed MCP server's own
handshake and exact advertised inventory before reporting success. It then
prints a host-native snippet naming only the installed MCP command and the
absolute path to that configuration — never a credential — and edits no host
configuration file itself. Repeating it over a healthy setup changes nothing;
a missing, superseded or unsafe local half, or a different profile or
workspace, rotates. A failure after authority is minted revokes that authority
before removing the local half, so the outcome is never a live grant nobody can
present. If that revocation is not confirmed, nothing local is removed at all —
every safe artifact, including the one this configure was superseding, stays
exactly as it stands, and one fixed sentence says to run `mcp revoke` and then
`mcp configure` again. A removal a protected store refuses after a confirmed
revocation is reported as what it is rather than as a completed rollback.

`mcp status` reports every host, or one, as stable redacted state: profile,
workspace identity, principal id, service reachability, grant, credential and
configuration health, and the advertised tool count. It never prints a
credential, a raw grant, a salt, a digest, a path, an endpoint, a peer's words
or any workspace content, and it never starts a service.

`mcp revoke` defaults to every host. It invalidates authority at the service
first and only then removes the local credential and configuration. It is
idempotent, and it preserves workspace data, audits, committed mutations and
service-owned jobs.

The MCP distribution is **not** a dependency of this one — ADR-036 forbids the
edge — so the handshake verification is looked up by name at the moment it is
needed. An installation without `omnivia-core-mcp` gets one fixed sentence
saying so, and the setup is compensated rather than left half-published.

## The 61 application commands

Each reaches exactly one operation of the frozen `OPERATION_CATALOGUE`, one to
one, checked at import. Each declares the purpose it calls under.

| Command | Operation | Purpose |
| --- | --- | --- |
| `workspace list` | `workspace.list` | `workspace_inspection` |
| `workspace create` | `workspace.create` | `workspace_administration` |
| `workspace inspect` | `workspace.inspect` | `workspace_inspection` |
| `memory create` | `memory.create` | `memory_authoring` |
| `memory get` | `memory.get` | `knowledge_retrieval` |
| `memory list` | `memory.list` | `knowledge_retrieval` |
| `memory search` | `memory.search` | `knowledge_retrieval` |
| `import start` | `import.start` | `content_ingestion` |
| `job get` | `job.get` | `job_observation` |
| `job cancel` | `job.cancel` | `job_control` |
| `job retry` | `job.retry` | `job_control` |
| `job events` | `job.events` | `job_observation` |
| `evidence capture` | `evidence.capture` | `content_ingestion` |
| `evidence search` | `evidence.search` | `knowledge_retrieval` |
| `knowledge search` | `knowledge.search` | `knowledge_retrieval` |
| `governance propose` | `knowledge.propose` | `knowledge_governance` |
| `governance approve` | `candidate.approve` | `knowledge_governance` |
| `governance reject` | `candidate.reject` | `knowledge_governance` |
| `governance supersede` | `record.supersede` | `knowledge_governance` |
| `graph traverse` | `graph.traverse` | `knowledge_retrieval` |
| `context-pack build` | `context_pack.build` | `knowledge_retrieval` |
| `chat command` | `chat.command` | `chat_authoring` |
| `chat events` | `chat.events` | `chat_observation` |
| `chat snapshot` | `chat.snapshot` | `chat_observation` |
| `workflow start` | `workflow.start` | `workflow_execution` |
| `workflow inspect` | `workflow.inspect` | `workflow_observation` |
| `workflow control` | `workflow.control` | `workflow_control` |
| `workflow review` | `workflow.review` | `workflow_observation` |
| `decisions status` | `decision.status` | `decision_status` |
| `decisions evaluate` | `decision.evaluate` | `decision_evaluation` |
| `decisions record` | `decision.record.get` | `decision_record` |
| `decisions records` | `decision.record.list` | `decision_record` |
| `decisions definitions` | `decision.definition.list` | `decision_read` |
| `decisions definition` | `decision.definition.get` | `decision_read` |
| `decisions publish` | `decision.definition.publish` | `decision_configuration` |
| `decisions disable` | `decision.definition.disable` | `decision_configuration` |
| `decisions outcome` | `decision.outcome.submit` | `decision_evaluation` |
| `decisions models` | `decision.model.list` | `decision_read` |
| `decisions install` | `decision.model.install` | `decision_configuration` |
| `decisions activate` | `decision.model.activate` | `decision_configuration` |
| `decisions remove` | `decision.model.remove` | `decision_configuration` |
| `decisions settings` | `decision.settings.get` | `decision_settings` |
| `decisions configure` | `decision.settings.update` | `decision_configuration` |
| `continuity register` | `continuity.session.register` | `continuity_session` |
| `continuity checkpoint` | `continuity.checkpoint.append` | `continuity_checkpoint` |
| `continuity close` | `continuity.session.close` | `continuity_session` |
| `continuity handoff` | `continuity.handoff.read` | `continuity_handoff` |
| `engineering search` | `engineering.search` | `engineering_search` |
| `engineering expand` | `engineering.expand` | `engineering_expand` |
| `engineering context` | `engineering.context.build` | `engineering_context` |
| `context priority` | `context.priority.set` | `context_priority` |
| `engineering review` | `engineering.review.record` | `engineering_review` |
| `engineering capture` | `engineering.source.capture.commit` | `engineering_source` |
| `engineering source` | `engineering.source.record` | `engineering_source` |
| `repository register` | `engineering.repository.register` | `engineering_repository` |
| `analysis start` | `analysis.start` | `insights_analysis_request` |
| `decisions result-use` | `decision.result_use.evaluate` | `decision_result_use` |
| `trigger declare` | `trigger.declare` | `trigger_configuration` |
| `trigger lifecycle` | `trigger.lifecycle` | `trigger_configuration` |
| `trigger ingest` | `trigger.ingest` | `trigger_ingestion` |
| `trigger health` | `trigger.health` | `trigger_observation` |

Options on every application command:

- `--input-json JSON_OBJECT` — the operation's input document, default `{}`.
  Exactly one JSON object: a duplicated member name, `NaN`, an infinity, an
  array and a scalar are each refused. The document is never echoed in a
  diagnostic.
- `--principal ID` — the principal to claim. A claim, not a grant: the service
  decides authority from its own grant and refuses one it did not give.
- `--idempotency-key KEY` — make this mutation replay-safe.
- `--record-version VERSION` — guard this mutation with the version it expects.
- `--json` — emit the canonical response envelope instead of the human view.

`--idempotency-key` and `--record-version` are held to the catalogue's posture
for the named operation, read off the frozen entry and checked **before the
connection**: one that is required and absent, or supplied where the operation
does not honour it, is a usage error at exit 2 rather than a request sent for
the service to reject.

## Recording audio

`evidence capture` refuses audio in `--input-json`: that document is a process
argument. Audio is piped to its own command, a second way to the one operation
`evidence.capture` and not a sixty-second application command:

```text
omnivia ... evidence capture-audio --idempotency-key KEY \
    --input-json CLAIMS_OBJECT < recording.wav
```

The claims are the `evidence.capture` input without `text` or `content_base64`,
and must state `media_type` (`audio/mpeg`, `audio/mp4`, `audio/ogg` or
`audio/wav`; no video), `content_length_bytes` (at most 33554432) and
`content_checksum` (`sha256:` and 64 lower-case hex digits) beside
`source_native_id`. They are checked before standard input is read. Standard
input must be piped; it is read to at most one byte past the stated length, and
bytes that do not match the claims are refused at exit 2 with nothing sent. The
33554432 ceiling is this route's alone: content carried in an `evidence.capture`
request stays at 1048576 bytes, audio included.

The recording travels only over the installation-local endpoint, in chunks of at
most 1 MiB under the unchanged frame limit, and is held by the service in memory
until it is committed: an upload lasts at most five minutes, two may be open at
once, and none survives a restart. Committing is an ordinary `evidence.capture`
settlement, replayed by its idempotency key; the same key used once here and once
with the content in the request is an `idempotency_conflict`.

Both this command and Core admit only a strict, supported subset of audio-only
containers, judged over the whole recording. Every MP4 track must have the `soun`
handler and only `mp4a` (declaring an MPEG audio decoder) or `alac` sample
entries, inside a closed set of known boxes: video-bearing, encrypted, unknown or
misplaced structures are refused, so are a text chapter track and other codecs in
MP4 (Opus, FLAC, AC-3, PCM). Media data and the content of metadata boxes are not
searched, so what a title says does not matter; cover art is metadata. An Ogg
must be whole pages whose every logical stream identifies as Opus, Vorbis, Speex
or FLAC and reaches its end-of-stream page. MP3 and WAV are checked by their
signature. Nothing is decoded: decoder compatibility is proven later by the
authorised local player. `--timeout-ms` defaults to `120000` for this command.

## The 3 service probes

| Command | Probe |
| --- | --- |
| `service health` | `service.health` |
| `service readiness` | `service.readiness` |
| `service discover` | `service.discover` |

A probe is not a catalogue operation: it carries no purpose, no scope and no
capability, and it takes no input. It goes to the transport the connected client
already composed — there is no second discovery and no second endpoint. A probe
takes `--json` and nothing else.

A `degraded` or `fail` answer exits **0**. The probe was answered, the
answer is printed in full, and what it means is the caller's to decide.

## Output

Two modes, and whenever stdout carries an answer it contains exactly one
document followed by one newline and no other byte.

| | human (default) | `--json` |
| --- | --- | --- |
| application success | the `result` document, indented, on stdout | the whole canonical response envelope on stdout |
| application error | `code: message` on stderr | the whole canonical envelope, error branch included, on stdout |
| probe | the probe result, indented, on stdout | the canonical probe result on stdout |

Local diagnostics are one fixed sentence each, on stderr, and carry nothing from
an exception, an input document, a path, a workspace or a peer. The service's
own `code` and `message` are printed for an application error because those are
the answer rather than a diagnostic about it.

## Frozen exits

`EXIT_CODES` covers `FROZEN_ERROR_CODES` exactly, checked at import, so no error
the service is allowed to return can reach a caller without a defined exit. An
unrecognised code — a service one minor version ahead naming something this
build has not heard of — exits 1 rather than 0.

| Exit | Meaning | Frozen error codes |
| --- | --- | --- |
| 0 | successful application result, or an answered probe | — |
| 1 | unrecoverable, unreachable, or unrecognised | `internal_non_recoverable` |
| 2 | usage, or a call refused locally and never sent | `invalid_request` |
| 3 | authentication, authorization or purpose | `authentication_required`, `authorization_denied`, `workspace_not_granted`, `capability_not_granted`, `invalid_purpose` |
| 4 | version or migration | `workspace_migration_required`, `incompatible_version`, `upgrade_required`, `tokenizer_unavailable` |
| 5 | conflict or precondition | `conflict`, `mutation_precondition_failed`, `idempotency_conflict`, `workspace_busy`, `bootstrap_in_progress`, `workspace_lease_unavailable` |
| 6 | out of time | `deadline_exceeded`, `cancelled` |
| 7 | temporarily unavailable | `projection_unavailable`, `stale_projection`, `rate_limited`, `dependency_unavailable`, `internal_recoverable` |
| 8 | not found, or over a limit | `not_found`, `size_limit_exceeded`, `context_budget_insufficient`, `token_limit_exceeded` |

## Modules

```text
surface.py   the frozen commands, probes and exit codes -- data, no behaviour
dispatch.py  one command -> one call on an already-connected ServiceClient
main.py      the executable: parse, connect, dispatch, print, exit
```

## Dependency direction

```text
omnivia-core-cli  -->  omnivia-core-client  -->  omnivia-core
```

- `omnivia-core-cli` depends on `omnivia-core` and on `omnivia-core-client`.
- `omnivia-core` must never depend on or import `omnivia_core_cli`.
- `omnivia-core-cli` must never depend on or import `omnivia_core_runtime` or
  `omnivia_core_mcp`.
