# EZUI core coding principles

Canonical coding principles for this repository.
All agents must read this file and [DESIGN.md](DESIGN.md) completely before reviewing or changing code and always follow them.
Product, UI, and user-facing behavior decisions live in DESIGN.md.
Project-specific rules here take precedence over generic coding preferences.
Implementation plans and task notes reference these principles rather than redefine them.
Historical plans, logs, and proposals record earlier decisions and are not current coding instructions.

## Simplicity and maintainability

- Keep every implementation simple, direct, and maintainable.
  Simple tasks must not require complicated mechanisms.
- Prefer subtraction: remove obsolete code, unnecessary wrappers, duplicate state, and speculative abstractions.
  Add no framework, dependency, general operation engine, or future-proofing without concrete need.
- Start changes from deletion when possible.
  A change that adds a helper, adapter, or layer must remove at least one existing path.
  "Cleaner structure," shorter files, or fewer lines alone do not justify a stage.
- Change code only for a reproducible user-visible or data-integrity defect, a named measurable cost, or deletion of proven dead code/tests.
  Pure relocation and adapter flattening are not goals.
- Reduce execution paths, competing state representations, fallback behavior, and ownership layers before extracting more helpers or modules.
  A module split earns its place when it reduces what callers must understand.
  Shorter files and fewer lines alone do not establish simpler design.
- Keep functions focused and dependencies, side effects, state transitions, and failure outcomes explicit.
  Understand existing behavior before simplifying it.
  Keep record inspection distinct from mutating reconciliation; names must reveal effects.
- Reuse existing functionality when useful, but do not extract helpers merely to eliminate similar text.
  Two or three copies of a small block, such as 15 lines, can be clearer than a shared helper with no net simplification.
- Consolidate non-trivial logic repeated more than three times when sharing brings tangible maintenance benefits, such as implementing validation, state changes, or error handling once.
  Count alone does not justify wrapping trivial code.
  Evaluate helper parameters, indirection, coupling, and caller complexity as well as line count.
- Keep one authoritative implementation for a shared concern when consolidation is worthwhile.
  Do not maintain competing copies of business rules in routes, JavaScript, or tests.

## Architecture

- Core logic lives in `ezui/core/` and never imports FastAPI or Jinja.
  Core owns business validation, files, commands, and system effects.
- Routes in `ezui/web/` parse requests, call core, and render HTML or JSON.
  Routes never execute commands or manipulate files directly.
- Each complete card/action has a clear core entry point owning domain validation, read-modify-write coordination, persistence/application, and partial-failure context.
  Reuse focused domain helpers where useful; avoid parallel public/private entry points that only repeat admission checks.
- Validate untrusted input at its boundary and trust validated internal model contracts.
  Model defaults belong to model; fixtures must not force production fallbacks for attributes real models guarantee.
- Templates display data; JavaScript provides interaction, explicit saves, live updates, and required recovery flows.
  Keep existing FastAPI/Jinja/JavaScript structure without adding a frontend framework.
- Serialize complete read-modify-write operations where needed; moving code into a worker thread does not make it atomic.
  Dispatch whole blocking core actions rather than individual commands that split transaction ownership.
- Firewall-only writes use `firewall_transaction()`, which owns validation, commit, and reload.
  Keep the transaction inside the complete core action; do not open it in a route and dispatch mutation to a worker thread, because UCI ownership is thread-local.
- Multi-config network/DHCP/firewall saves keep `pending.commit_now()`: mutate and commit inside the rollback transaction, then reload after it exits.
  A reload failure then leaves the requested configuration saved and retryable.

## Imports

- Production code imports local modules, then qualifies calls: `from ezui.core import uci` and `uci.show(...)`.
  Do not import local functions or constants directly when the module has a stable public name.
- Direct imports remain appropriate for exception classes, type aliases, typing helpers, standard-library names, and one-off pure helpers where qualification hurts readability.
- Tests may import focused functions and private helpers needed to isolate internals.
- Never import a private name from another production module; expose a public helper or move it.
- Never use wildcard imports.
- Use a module alias when the module name is too generic or collides with a local name (`config_module`, `network_logic`).
  Do not create compatibility aliases that bind a module function to a local name.
- Keep deferred imports for circular dependencies, but import the module rather than a function when practical.

## Security and implementation constraints

- Subprocess execution lives only in `ezui/core/run.py`, with argv lists.
  Never use `shell=True` or `os.system`.
  Never use `ubus`, `opkg`, or `iptables`; package manager is `apk`.
- HTML card saves use form posts; JSON API bodies use Pydantic models.
  Core validates values before mutation.
  UCI identifiers from URLs match `^[A-Za-z0-9_]+$` and refer to existing sections; UCI values contain no newlines.
- Never log passwords, session tokens, CSRF tokens, or operation capabilities.
  Pass new password to `passwd` through stdin.

## Testing and delivery

- Test real behavior, state, and edge cases against independent expected results.
  Existing implementation or passing assertion does not define product requirement.
  Do not test only that mock was called or replace function under test.
  Each test should name the concrete defect or user action it protects.
- Keep tests representative, not exhaustive.
  Use one case per behavior and one boundary per invalid-input class; do not enumerate Cartesian products of independent modes, fields, or flags.
  Cover representative transitions plus targeted exceptions.
- Do not simulate simultaneous writers, rapid-repeat of an action the UI locks, or other UI-prevented behavior.
  Deliberate independent-control queue behavior is product behavior and follows DESIGN.md browser proof.
  Idempotent repeat behavior may be asserted once at the owning layer.
- Assert each fact at one owning layer.
  Follow DESIGN.md for browser proof of normal user flows; add non-browser end-to-end checks only for persistence, application, recovery, or cross-layer contracts.
  Browser mutation tests prove the black-box outcome: drive the UI and assert the realized router state (UCI/runtime/file effect), not UI success text alone.
  Capture the relevant router state once per action/outcome and assert it immediately; never carry a snapshot across a later mutation or another test.
  Put value/boundary matrices, backend failure injection, rollback, and persistence contracts in unit/integration tests; browser scenarios cover representative normal flows and representative visible failure/recovery states.
  Main browser scenarios start directly on their page; real setup/login/session/password flows run on the dedicated auth browser VM.
  Delete duplicate assertions and tests whose behavior or path no longer exists, and prefer merging a new assertion into an existing representative scenario over adding another browser scenario.
- Browser test performance is part of maintenance.
  Keep `tests/browser/support/` helpers as the single path for navigation, waits, state snapshots, and cleanup.
  Do not use `networkidle`, fixed sleeps, or real-time confirm/poll waits when an explicit condition or browser clock advance is available.
  Reuse the browser process/context per suite VM and keep static-asset caching enabled; never send blanket no-cache headers or cache-bust static URLs in tests.
  Measure full browser-suite wall time sequentially when changing browser tests or harness; a performance phase is kept at >=5% reduction versus the previous accepted phase, or when accepted as a simplification that removes redundant browser scenarios/code, without losing product proof, skips, or fail-closed cleanup.
  Test-only helpers must be read-only, allowlisted, and started only inside the disposable E2E VM; they never modify product behavior or default templates and never write router state.
- Test code is maintenance surface.
  Prefer deleting a redundant test over adding another test framework, fixture layer, or helper.
  Share non-trivial test-environment setup and cleanup across browser and integration tests, especially custom-network and dummy-device lifecycle; replace the duplicate paths instead of copying them into steps.
- Units test focused functions and substitute external effects at narrow boundaries.
  They require no router or external service and never change host credentials, services, networking, clock, or files outside test-owned scratch.
  No unintended process execution or outbound sockets, including during collection.
  Keep production code free of test-mode workarounds.
  Synthetic runtime identities, accommodations for incomplete mocks, and dummy-client preservation policy belong in fixtures/harness.
- Integration covers HTTP/application lifecycles, real transports, and router-facing behavior that would require extensive internal mocks.
  Browser tests cover actual interaction, serialization, visible outcomes, and recovery.
  Keep tests under existing `verify`, `test`, `test-integration`, and `test-browser` targets; add no test targets or variables.
- E2E VM tests may mutate the disposable VM but must leave the test baseline clean and remove owned overlay/run state.
  Register cleanup after acquisition; remove only owned resources and preserve unrelated state, stock interfaces/rules, management keys/forwards, and established dummy clients.
  Cleanup failures are test failures.
  Never clear root password on a real router or broaden host/NAS privileges for testing.
- Follow [AGENTS.md completeness loop](AGENTS.md#completeness-loop) for authorized implementation stages.
  Keep stages small, run applicable checks, obtain adversarial review, resolve substantive findings, and commit the stage before advancing when commits are authorized.
  Missing/failed required checks and stale evidence never count as completion.
- Before every commit, `make verify` and `make test` must pass unless the user explicitly authorizes an exception.
- Documentation-only changes that do not touch application code, tests, templates, static assets, packaging, or runtime artifacts require `make verify` and main-agent review, but not `make test`, integration, browser, or deployment.
  Record the omitted checks and the reason in the commit or stage record.
