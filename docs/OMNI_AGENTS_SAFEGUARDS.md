# Omni Agents architectural safeguards

The rules applied by the Polly Safeguard PR reviewer to pull requests targeting
the Omni Agents integration branch. Each rule states what to look for in a diff,
its severity, when not to report it, and the required fix.

## Review contract

**Required** rules are blocking when the PR demonstrably violates them.
**Recommended** rules are non-blocking notes unless paired with a concrete
correctness, security, or required contract violation.

Scope and anti-hallucination double-check:

- Review ONLY the frozen PR diff (`base_sha...head_sha`). Read surrounding
  source files from the trusted base checkout only for context.
- Before marking any finding **Blocking**, verify that the defect actually
  exists in the added or modified lines of the diff — not inferred, speculative,
  unchanged historical code, or already handled elsewhere in the diff.
- Every blocking finding MUST cite:
  1. the rule identifier (for example `R1-no-prose-matching`),
  2. the exact file path and line number from the diff,
  3. concrete evidence from the changed lines, and
  4. the concrete structural fix to write instead.
- Do not report unchanged historical code, pure code moves without new logic, or
  documentation prose that states these policies.

---

## R1-no-prose-matching: Zero prose or string-matching control flow (Required)

Never use regex (`re.search`, `re.match`, `re.findall`, `re.compile`, JS
`RegExp`), substring checks (`"..." in text`, `.includes(...)`), or keyword
lists over agent responses, assistant messages, user prompts, tool output prose,
shell command text, ticket descriptions/comments, or error/close-reason prose to:

- classify safety, approval, or read-only vs. mutating intent;
- drive state transitions, task routing, blocker detection, or retry decisions;
- extract structured IDs, commands, or verdicts from natural-language text; or
- branch UI state or approval presentation.

**When not to report:** Pure display formatting, Markdown rendering, exact
literal secret-value exfiltration checks before publishing (matching upstream
`polly-review.yml`), or strict parsing of machine-generated protocol headers,
structured JSON schemas, RFC timestamps, UUIDs, or URLs.

**Fix:** Pass structured tool parameters, typed enums, explicit error codes,
capability flags, message `kind`/`origin`, or schema-validated JSON outputs.

---

## R2-typed-allowlist-no-denylist: Zero text-prefix denylists masquerading as allowlists (Required)

Never filter chat messages, events, or UI cards via whack-a-mole text-prefix
denylists or client-side regex scrubbing of server-emitted plumbing.

**Fix:** Allowlist by typed message `origin`/`kind` on the client and stop
emitting internal plumbing from the server in the first place.

---

## R3-no-stringly-state: Zero state encoded in free-text prefixes, brackets, or stringly fields (Required)

Never encode structured state inside bracketed text markers (such as
`[Focused task: ...]`), colon-delimited key prefixes (`action:`, `blocked:`), or
overloaded string flags (such as `paused = "budget"`).

**Fix:** Store and transmit explicit typed columns, enum fields, or structured
objects.

---

## R4-no-silent-stubs: Zero silent `200 OK` stubs, placeholder returns, or dead handlers (Required)

Never ship routes, tools, or handlers that return hardcoded placeholder data,
silently succeed with `200 OK` without performing the claimed mutation, or leave
unwired no-op callbacks behind.

**Fix:** Implement the real behavior end-to-end or return an explicit
`501 Not Implemented` / error status until backed by real storage and execution.

---

## R5-event-loop-safety: Zero blocking synchronous I/O on async event loops (Required)

Never run synchronous database calls, filesystem I/O, `subprocess`, sync HTTP,
or `time.sleep` directly inside `async def` routes, WebSocket handlers, or
background tasks on the server event loop.

**Fix:** Offload blocking calls with `asyncio.to_thread` (or use async drivers)
and keep the event loop non-blocking.

---

## R6-no-n-plus-one-or-per-row-pollers: Zero N+1 DB loops or per-row frontend pollers (Required)

Never execute per-item database queries inside a loop over tasks, sessions, or
agents, and never mount per-row frontend polling loops that issue N requests per
render cycle.

**Fix:** Batch queries with `IN (...)` / joins on the server and share a single
paginated or event-driven query/subscription on the frontend.

---

## R7-layer-and-monolith-boundaries: Zero reverse imports or monolith bolting (Required)

- `omnigent.factory` is the lower layer and must never import
  `omnigent.omni_agents`. Invert dependencies through injected interfaces.
- Built-in Omni Agents tools must use the `sys_` prefix, never `omni_`.
- Do not bolt Omni Agents-specific product state or UI onto shared core chat
  monoliths (`chatStore.ts`, `NewChatDialog.tsx`, `ChatPage.tsx`, `Sidebar.tsx`,
  `ApprovalCard.tsx`); keep Omni Agents modules decoupled and self-contained.

---

## R8-privacy-identity-and-no-internal-guts: Zero internal-guts leaks, cross-user leaks, or spoofable identity (Required)

- Never render internal plumbing in visible DOM or ARIA labels (raw
  `mcp__omnigent__sys_*` tool identifiers, raw hex worker/session IDs, raw
  RRULE strings, or internal host filesystem paths).
- Never trust model-supplied or client-supplied user identity fields for
  authorization, memory, preference, or skill isolation; derive caller identity
  exclusively from server-side authenticated context and enforce strict
  per-user isolation.

---

## R9-autonomy-and-no-hardcoded-rank-rules: Zero blocking approvals on reversible ops and zero hardcoded rank rules (Required)

- Reversible internal agent operations must execute autonomously without
  blocking human approval cards; destructive delete confirmations must remain
  non-blocking and scoped strictly to irreversible actions.
- Never hardcode person names, user ranks, seniority tiers, or role-based send
  rules in product code; supply all routing and send policies as runtime
  configuration.

---

## R10-dedupe-oss-cleanliness-and-tests: Zero duplicated helpers, zero OSS leaks, and real tests (Required)

- Do not duplicate shared helpers or constants across modules when a single
  authoritative source exists.
- Added code, tests, filenames, comments, workflows, and docs must obey
  `dev/lint/lint_reference_policy.py` with zero internal hostnames, workspace
  IDs, private deployment names, or internal links. Never repeat prohibited
  literals in review feedback.
- Behavior changes must include meaningful unit or integration regression tests
  that exercise real behavior and fail if the bug regresses.
