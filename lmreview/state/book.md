# Rulebook v0060

99 active entries, 8179 words (when + expect; the reviewer sees these, not why or examples). Generated from book.jsonl; do not edit.

## Principle (84)

### cx05k1-008

**When** A change splits a batch into groups (by device, backend, size or another attribute) and builds results or listener notifications from the per-group passes.

**Expect** Where an output is positional, or a named consumer relies on its order, ask that it keep input order (placed by original index), tested with items interleaved across groups. Keyed results and aligned pairs are fine. Where groups do blocking work on independent devices or backends, ask that they run concurrently (a worker per group), not serially.

*Why (record only)*: Grouping silently reorders positional outputs and serializes independent I/O. Keyed outputs and in-memory passes are unaffected.

<sub>v3 · major severity · area distributed,overall · 2 comments from 1 PRs</sub>

### cx05k1-011

**When** Code wraps calls in threads, executors or async, or loops sleeping to re-check another component's work.

**Expect** Flag by name each wrapped call whose callee does not block (e.g. task submission): call it directly, dropping unneeded async. Ask to replace polling with a status API on the owning component, removing settings only polling needs.

*Why (record only)*: Needless async and polling add complexity, latency and knobs.

<sub>v2 · major severity · area mp,overall · 3 comments from 1 PRs</sub>

### cx07k1-002

**When** A change adds benchmarks, CI or end-to-end cases that are narrower than their place or overlap existing ones, or adds tests of straightforward functions to a shared test file. Narrow cases include a file for one backend or variant in a general-purpose folder, or cases running one path with different models.

**Expect** Ask to fold them into the existing shared file or case, keeping the most demanding configuration, or to remove them. Ask to keep tests of straightforward functions minimal. Do not ask to cut, merge or move unit tests of a module's own behavior that sit in their own file.

*Why (record only)*: Duplicated CI cases and benchmarks cost run time and maintenance. Cheap focused unit-test files do not.

<sub>v4 · minor severity · area ci-build,examples,overall · 3 comments from 3 PRs</sub>

### cx07k1-004

**When** A change acquires something to release exactly once: in-flight entries (tasks, leases) removed by completion, error or client release; a descriptor or heap object freed per path or held by raw pointer.

**Expect** Ask for one owner releasing it once on every path and client (moving out frees nothing; use an owning type); handles marked released even if release raises; repeated-operation tests asserting return to baseline; a size gauge for pending containers.

*Why (record only)*: Missed releases leak; doubled releases hit reused handles.

<sub>v2 · blocker severity · area distributed,kernels,mp,overall · 7 comments from 4 PRs</sub>

### cx07k1-005

**When** A change adds or keeps code nothing needs: a fallback when an always-needed dependency or requested setting is missing or unsupported; a knob nothing in the repository sets to a non-default value; a check an upstream owner (e.g. the inference engine) already does; logs repeating existing ones, e.g. throttled or periodic logs during a condition whose entry and exit are already logged.

**Expect** Ask why it is needed and to remove it with the counters, flags and branches only it serves; raise an error naming an unsupported value instead of falling back.

*Why (record only)*: Unneeded paths add untested code and hide misconfiguration.

<sub>v2 · major severity · area ci-build,memory,mp,overall,vllm-integration · 7 comments from 5 PRs</sub>

### cx07k1-006

**When** A value is optional or special-cased though a real value always makes sense: a parameter defaulting to None that falls back to an ambient default, or a single-item case given as None, a sentinel or a scalar instead of the general structure.

**Expect** Ask to require the real value (a required parameter, the general structure even with one entry) and drop the fallbacks and branches, consistently across related helpers.

*Why (record only)*: Optional forms hide ambient defaults and spread special-case branches.

<sub>v2 · minor severity · area distributed,mp,platform · 3 comments from 3 PRs</sub>

### cx07k1-007

**When** State depends on a peer or producer: events producers send to a central consumer, or a peer restart detected against a baseline (boot token, epoch) recorded lazily rather than when the dependent state was established.

**Expect** Ask for per-producer sequence numbers the receiver checks for gaps and reordering, and a baseline captured synchronously where the dependent state is created, seeding the detector.

*Why (record only)*: Undetected divergence silently corrupts the consumer's state.

<sub>v2 · major severity · area mp,vllm-integration · 2 comments from 2 PRs</sub>

### cx07k1-009

**When** A diff adds or changes a public interface or class without full docstrings or with object or Any types, or deletes or shortens a still-accurate docstring or comment.

**Expect** Require docstrings on every public method describing parameters, return value and errors raised, precise types instead of object or Any, and restoring still-accurate text.

*Why (record only)*: Callers and later readers rely on documented contracts.

<sub>v2 · minor severity · area core-other,distributed,mp,platform · 5 comments from 3 PRs</sub>

### cx08k1-003

**When** A doc, comment, name or branch scopes something to modes, paths, vendors or backends: which modes use a component or what a path contains, including text from a deprecated mode; a generic concept framed against one vendor (e.g. 'non-CUDA accelerator', 'CUDA-only'); a claim generalized from one backend; a feature loosely credited to a vendor or hardware generation.

**Expect** Raise each such sentence, proposing wording: every mode using it; only components a path uses; one non-deprecated mode, not a mix; generic concepts by capability, not vendor; claims and branches limited to verified backends, the rest marked 'To be verified'; the precise technical fact, not a vendor label. Known fact: the transfer kernels in a device's ops module serve both engine-driven and LMCache-driven transfer.

*Why (record only)*: Wrong scope misleads backend implementers and hides untested branches.

<sub>v1 · minor severity · area distributed,docs · 11 comments from 3 PRs</sub>

### v0003c1-006

**When** a change extracts a few lines into a new helper function or method that has exactly one call site and no independent reuse

**Expect** Ask the author to inline the code into its single caller, unless the helper provides real reuse or genuinely clarifies the caller.

*Why (record only)*: Trivial single-use helpers add indirection and spread one operation across places without adding reuse.

<sub>v1 · nit severity · area mp · 2 comments from 1 PRs</sub>

### v0009c5-002

**When** A comment, docstring or message refers outside the file. It points to PR or plan context (a numbered goal or phase), or it justifies the code by another module or function ('same as', 'matching', 'mirrors').

**Expect** Ask to remove the reference and, if the local reason is missing, to state it in terms of the code. Do not flag a pointer to where a contract this code consumes or emulates is defined, such as the producer of a format it decodes or the native layer a test double stands in for.

*Why (record only)*: Readers cannot follow plan context or 'same as X' justifications. A pointer to a contract's owner tells them where the truth lives.

<sub>v4 · nit severity · area memory,mp · 3 comments from 2 PRs</sub>

### v0011c1-002

**When** A change sets the thread or dispatch mode of a liveness probe or heartbeat, or puts a slow handler on a path the probe shares.

**Expect** Flag a probe that a slow handler on the same path (e.g. one dispatcher thread) can stall; ask to serve the probe on the normal worker pool.

*Why (record only)*: A probe that a slow unrelated handler can stall reports a healthy server as dead and triggers needless downgrade or reaping.

<sub>v3 · major severity · area docs · 1 comments from 1 PRs</sub>

### v0012c3-001

**When** A timing window: (a) a reset of shared state reachable while requests or transfers are in flight; (b) a value from another component or peer (lookup result, health, boot token) used at a later step while its source can change, even before the first observation; (c) lazy run-once side effects in a future or handle several callers may poll.

**Expect** Require a regression test driving the code into the window: (a) reset with a running request, and racing in-flight transfers if asynchronous; (b) the source changing inside it (hit downgraded to zero before allocation, peer restarted before the first check), asserting the code acts on the latest value; repeated identical results do not count; (c) concurrent consumers, one delayed, asserting it runs exactly once.

*Why (record only)*: These failures only appear when a test deliberately drives the code into the window.

<sub>v2 · major severity · area mp,overall,vllm-integration · 5 comments from 4 PRs</sub>

### v0012c3-004

**When** A guide to extending the system (new device, backend, connector) lists required APIs incompletely or ungrouped, or mixes required steps with internals or optional features.

**Expect** Ask to list every required API with full signature by category, and to split a basic section with only the steps readers must do from an advanced section for optional features.

*Why (record only)*: Readers need concrete, complete required steps, kept apart from optional depth.

<sub>v3 · major severity · area docs · 5 comments from 1 PRs</sub>

### v0015c1-001

**When** A dispatcher or registry calls handlers with a payload in a way that implies their signature (iterating or unpacking it), or registers a type unlike the handler's parameter type.

**Expect** Ask that handlers take one payload passed unchanged and typed Any (wrap multi-argument handlers to take a tuple), and that registered types match the handler parameters.

*Why (record only)*: An implicit or mismatched handler signature works for today's callers but misleads the next one who registers a handler.

<sub>v3 · minor severity · area mp · 3 comments from 1 PRs</sub>

### v0015c1-003

**When** A registry, cache or map keys values by something that does not determine them (e.g. the registering module), or picks among entries an invariant makes equivalent.

**Expect** Ask to drop that key and its bookkeeping, and to return the first equivalent match.

*Why (record only)*: Keying by an irrelevant dimension adds priority rules and documented ambiguity, and it suggests that entries can differ when they cannot.

<sub>v3 · major severity · area mp · 2 comments from 1 PRs</sub>

### v0016c1-002

**When** A change computes, copies or allocates a value unconditionally before a branch, but some branch overwrites, replaces or ignores it.

**Expect** Ask the author to move the computation into the branch or branches that use the value.

*Why (record only)*: Unconditional work that one branch discards costs time and memory on that path and hides which path depends on the value.

<sub>v2 · nit severity · area inprocess · 1 comments from 1 PRs</sub>

### v0017c2-004

**When** A change uses an object (client, socket, connection) from code that may run on another thread, such as a callback.

**Expect** Ask which thread runs it and to verify the object is thread-safe; zmq sockets are not.

*Why (record only)*: Concurrent use of a non-thread-safe client or socket corrupts messages or crashes intermittently.

<sub>v3 · major severity · area mp · 1 comments from 1 PRs</sub>

### v0019c1-006

**When** A change adds an option or parameter meant only for benchmarking, testing or experiments that changes behavior production should not use.

**Expect** Ask to label it non-production in its docstring or help text, e.g. 'benchmark only', wherever it is declared.

*Why (record only)*: An unlabeled option looks like a supported production setting, and users will enable it in production.

<sub>v2 · nit severity · area distributed,mp · 2 comments from 1 PRs</sub>

### v0019c1-008

**When** A workflow acquires locks, pins or references on items, then later releases some because they were not needed.

**Expect** Ask to simplify the workflow: determine the needed items first and acquire only those.

*Why (record only)*: Acquire/undo sequences are hard to follow and add paths where locks leak, are released twice or are briefly inconsistent.

<sub>v3 · minor severity · area distributed · 1 comments from 1 PRs</sub>

### v0019c1-010

**When** A change adds state other modules access directly or existing components hold, generalizes vendor-specific or experimental logic (e.g. CUDA-only optimizations), or rewrites working code into a more complex form.

**Expect** Flag each, even if it removes duplication: drop the state, keep that logic concrete until stable, reuse existing functions unchanged (import, duplicate or move to utils): duplicate first, refactor later.

*Why (record only)*: Abstractions designed before the code stabilizes lock in the wrong shape and add complexity. Duplicating first and refactoring later is cheaper and safer than rewriting working code.

<sub>v3 · major severity · area overall · 4 comments from 1 PRs</sub>

### v0020c1-001

**When** A change adds definitions to a new module, or to a module or class whose existing definitions already follow the layout below, and places them out of that order (e.g. a private helper between public methods of a class that keeps private methods last).

**Expect** Ask (nit) to move them into this order: imports; private `_` helpers and classes; public classes (`__init__`, public methods, private `_` methods last); public module-level functions used by other modules. Do not flag additions to a file or class that does not already follow this order.

*Why (record only)*: A consistent layout makes the public surface easy to find. Imposing it on files organized differently is noise.

<sub>v4 · nit severity · area distributed,platform · 2 comments from 2 PRs</sub>

### v0021c1-001

**When** A diff edits text in a hard-wrapped doc paragraph, leaving any edited line noticeably shorter or longer than the file's wrap width, or whitespace damage (trailing, doubled, broken indentation).

**Expect** Check every edited paragraph; ask, as a nit, to fix the whitespace damage and reflow it to the file's wrap width.

*Why (record only)*: Ragged or damaged wrapping left behind by a rewording makes doc sources inconsistent and harder to read. It also makes later diffs noisy.

<sub>v2 · nit severity · area docs · 1 comments from 1 PRs</sub>

### v0023c1-002

**When** A change adds a user-visible feature, component or data format, or changes behavior users observe or docs describe (protocol, recovery, on-disk format).

**Expect** Ask to update every doc describing it, not just one (design docs, configuration reference); add a usage page for a new feature, and a design doc under docs/design per CLAUDE.md and CONTRIBUTING.md for a new component, algorithm or format. Ask separately for each consequence users hit: timing bounds via their controlling setting, state lost and rebuilt after recovery, migration steps like clearing old data.

*Why (record only)*: Features and behavior changes without docs cannot be used, operated or maintained correctly, and existing docs go stale.

<sub>v3 · minor severity · area distributed,docs,overall · 7 comments from 5 PRs</sub>

### v0023c1-006

**When** A change puts a once-per-deployment action (starting a shared server, global setup) in a path that runs in every worker or rank.

**Expect** Ask to move it to a single-instance role, such as the scheduler, or an elected rank.

*Why (record only)*: Running a singleton action in every replica starts duplicates, races on ports and shared resources, or wastes work.

<sub>v3 · major severity · area vllm-integration · 1 comments from 1 PRs</sub>

### v0023c1-008

**When** A change adds behavior that exists only when the real engine launches several processes or ranks, such as which process or rank performs an action, or what is spawned or bootstrapped. The behavior is covered only by mocks, or untested.

**Expect** Ask for a case in the existing multi-process end-to-end suite that launches the real engine that way and asserts the outcome. Do not ask for it when tests can drive the logic in-process by building its inputs (rank-carrying keys, mocked peer replies, stubbed configs), even if other processes produce those inputs in production.

*Why (record only)*: Only a real launch shows which process runs what. Logic driven by inputs is covered by cheaper in-process tests.

<sub>v3 · major severity · area overall · 1 comments from 1 PRs</sub>

### v0023c1-010

**When** Code writes in place into a tensor derived from the destination by a transform that may copy (reshape, flatten, permute, contiguous).

**Expect** Ask to write directly into the destination with explicit indices, as sibling branches do, and for a test asserting the destination changed, with every merged dimension >1.

*Why (record only)*: A write into a hidden copy silently leaves the real buffer unchanged, and tests with degenerate shapes still pass.

<sub>v3 · blocker severity · area overall,platform · 3 comments from 1 PRs</sub>

### v0023c1-013

**When** A diff adds or changes a function whose return type is a tuple or record with a component beyond the main result. One sign is a parameter's type reappearing in the returned tuple.

**Expect** Check each extra component against the parameters and the callers. If the component returns a parameter back (even normalized or defaulted), or callers ignore it or already hold it, ask to drop it. Ask to update the return type and every caller's unpacking.

*Why (record only)*: Echoed or unused return components complicate every caller.

<sub>v7 · minor severity · area gpu-connector · 1 comments from 1 PRs</sub>

### v0023c1-014

**When** A diff adds or fixes, or the review finds, a deterministic boundary or error-path defect that no test in the diff forces. Typical cases: a name, path or buffer built by adding to an input (suffix, prefix, header), so that a valid input can cross a system limit; cleanup in finally/except whose own call can raise; a branch relying on an optional argument that callers may omit.

**Expect** For each such defect, raise a separate point in the same review asking for a focused regression test. The test must force exactly that condition (valid input at the limit plus the addition; the cleanup call made to raise; the argument omitted) and must fail without the fix. Never report the bug or accept its fix without also asking for its test.

*Why (record only)*: Edge-case and error-path fixes regress silently unless a test pins the exact triggering condition.

<sub>v5 · minor severity · area overall · 1 comments from 1 PRs</sub>

### v0024c1-002

**When** A branch reads a public optional parameter whose default (0, None) is invalid there (division, shape), though validation or the reference requires it only for other branches.

**Expect** Ask to derive the value without that parameter, keeping reference parity, and for a test omitting it.

*Why (record only)*: A documented default that works on the reference path becomes a crash on the new branch, which breaks parity for callers that follow the public contract.

<sub>v4 · blocker severity · area overall,platform · 3 comments from 1 PRs</sub>

### v0026c1-012

**When** Code on a per-request hot path (retrieve, store, transfer) allocates a fresh buffer or tensor every call, e.g. concatenating or stacking results.

**Expect** Ask, as a nit, for a comment there noting the per-call allocation and the reuse option, e.g. a preallocated buffer of maximum size.

*Why (record only)*: Hidden per-call allocations add latency and memory churn, and without a note they are never revisited.

<sub>v2 · nit severity · area core-other · 1 comments from 1 PRs</sub>

### v0031c1-002

**When** A reset, clear, shutdown or teardown frees resources or drops state that in-flight work, possibly in other participants, may still hold.

**Expect** Ask how it ensures quiescence: drain or reject work across all participants, or keep locked entries and return failure, and never force-free resources in use. If a drain bounded by a timeout ends with work still active, teardown must stay blocked or fail closed instead of logging and proceeding.

*Why (record only)*: Freeing resources under running work corrupts or crashes in-flight transfers.

<sub>v1 · blocker severity · area mp,vllm-integration · 2 comments from 2 PRs</sub>

### v0033c1-001

**When** A change adds or renames a setting or parameter whose name admits more than one quantity, e.g. the threshold that triggers an action versus how much the action handles.

**Expect** Raise it as its own point and spell out both readings. Ask to rename it to the quantity meant, and to add a separate setting when both quantities are needed.

*Why (record only)*: Operators misconfigure a knob whose meaning they have to guess.

<sub>v1 · minor severity · area mp · 1 comments from 1 PRs</sub>

### v0033c1-002

**When** Newly added code computes a derived value (a count, range, window, mask) with logic that an existing function elsewhere already performs on the same inputs, even when that function is outside the diff.

**Expect** Raise it at the new code and name the existing function. Ask to reuse it or to extract one shared helper that both call. If the author defers, ask for TODOs at both sites that reference each other.

*Why (record only)*: Two copies of one computation drift apart.

<sub>v1 · minor severity · area mp · 1 comments from 1 PRs</sub>

### v0033c1-003

**When** A diff deletes or shortens a docstring, a section of one, or a comment, on any function, while the code it describes still behaves that way.

**Expect** Raise a separate point at each deletion, quote the removed text, and ask to keep it. If part of the text became false, ask to correct that part instead of deleting the whole.

*Why (record only)*: Accurate documentation removed in passing is rarely rewritten.

<sub>v1 · minor severity · area core-other,distributed · 3 comments from 1 PRs</sub>

### v0033c1-005

**When** A doc lists APIs that an implementer must provide as bare names, several on one line, or without their arguments.

**Expect** Ask to list each required API on its own line with its full signature, arguments included, grouped under category headings. Propose the grouping.

*Why (record only)*: Implementers need an exact checklist of what to provide, organized by purpose.

<sub>v1 · minor severity · area docs · 1 comments from 1 PRs</sub>

### v0033c1-007

**When** A change adds entries to a long-lived pending or in-flight container (keyed tasks, requests, sizes, handles) whose removal depends on another thread, a callback, or an error path running correctly, so a missed removal would grow it silently for the life of the process.

**Expect** Raise the leak risk as its own point and ask for a way to make a stuck or growing container detectable or impossible — such as observability of its size, a bound or expiry, removal guaranteed on every completion and error path, or a test showing entries are removed when work fails or is abandoned. Point out other containers in the same component that follow the same add-here/remove-elsewhere pattern; covering them may be a follow-up.

*Why (record only)*: Entries removed across threads and paths leak silently unless their count is observable.

<sub>v1 · minor severity · area distributed · 1 comments from 1 PRs</sub>

### v0033c1-008

**When** A change adds or alters how a client recovers from a peer's or server's failure or restart (reconnect, re-register, reload).

**Expect** Even when other doc updates are already requested, ask as a separate point that user docs state:
- what recovery does not restore and must be rebuilt (state held by the old process, in-flight work);
- how long detection can take, in terms of its controlling setting.

*Why (record only)*: Users otherwise assume recovery is lossless and immediate.

<sub>v1 · minor severity · area docs · 1 comments from 1 PRs</sub>

### v0034c1-003

**When** A change edits shared test data (a fixture or config file several tests load) for one mode or variant, or changes the externally visible value of a field or output (normalized, defaulted, reformatted, removed). Existing tests, possibly outside the diff, load that data or assert the old value.

**Expect** Name each existing test that breaks. Ask to restore what the other consumers need or to split the fixture per variant. Ask to assert the new value, or to keep the original value if the change is not meant to be externally visible.

*Why (record only)*: Edits made for one mode silently break tests that share the data or rely on the old contract, on paths the author did not run.

<sub>v1 · major severity · area overall · 2 comments from 1 PRs</sub>

### v0034c1-004

**When** A change whose purpose is performance replaces a slow path (per-item calls, extra copies, round trips) with a faster one, and its tests would still pass if the code fell back to the slow path.

**Expect** Ask for a small regression test asserting that the fast path is taken and the slow one is not, e.g. a spy or call count showing the per-item operation is never invoked.

*Why (record only)*: A silent fallback keeps results correct while losing the optimization, so only a test that asserts which path runs catches it.

<sub>v1 · minor severity · area overall · 1 comments from 1 PRs</sub>

### v0034c1-005

**When** Code infers a shared item's state from an earlier operation's result, error code or check (e.g. 'cannot lock for write' taken to mean 'present'). It then acts on that inference in a separate, later operation, while concurrent actors (eviction, other requests, threads) can change the item in between.

**Expect** Raise the race as its own point, naming both operations and what can intervene. Ask to close the gap (one atomic operation, or a hold kept across both). Otherwise, ask that a failure of the later operation take the path used when the inferred state is false (e.g. reload from the backing tier). A failure branch that only skips the item or logs does not count as handling it.

*Why (record only)*: State inferred from an earlier outcome can be invalidated before it is acted on. Silently dropping the item turns a hit into a miss or lost work.

<sub>v2 · major severity · area distributed · 1 comments from 1 PRs</sub>

### v0034c1-006

**When** A doc, docstring or help text states a default: what happens 'by default', a default value, mode or backend, or a fallback that applies when nothing is configured.

**Expect** Look up the actual default where the code sets it (config or enum default, selection or routing logic). If the text differs, raise it as its own point, even when other points on the same text are raised. Ask to state the actual default and, if it is an automatic selector, what it resolves to in each case.

*Why (record only)*: Users rely on documented defaults. A wrong default misleads them about behavior they never chose.

<sub>v1 · minor severity · area docs · 1 comments from 1 PRs</sub>

### v0034c1-007

**When** A change adds a boolean field or parameter that selects one variant of a concept (a layout, format or mode) that has, or foreseeably will have, more than two variants.

**Expect** Ask to replace the flag with a single field whose values name each variant explicitly (a closed set of named choices), covering the foreseeable variants the boolean cannot express, so that supporting a new variant means adding a value to that field rather than adding another flag.

*Why (record only)*: Boolean flags multiply and combine ambiguously as variants are added; a named variant field extends cleanly.

<sub>v1 · minor severity · area gpu-connector · 1 comments from 1 PRs</sub>

### v0034c1-008

**When** Code hands another process or an asynchronous consumer a handle to a local object (IPC handle, pointer, exported event). It keeps the object only in a slot a later operation can overwrite or drop, or releases it before the consumer finishes.

**Expect** Ask to tie the object's lifetime to the in-flight operation, retaining it on that operation's future or handle until completion. As a separate point, ask for a test issuing two operations that reuse the slot, asserting the first object stays alive while its operation is in flight.

*Why (record only)*: A consumer that uses a handle to a freed or overwritten object reads or signals invalid memory.

<sub>v1 · major severity · area mp · 2 comments from 1 PRs</sub>

### v0035c1-003

**When** Code exports a handle to a local object to another process or an asynchronous consumer. The change keeps the in-flight operation alive (its future, task or request), but the exported object itself is held only where a later operation can overwrite or drop it.

**Expect** Raise as its own point that retaining the operation does not keep the exported object alive. Ask to attach the object to the retained operation's future or handle until that operation completes. Raise this even when the diff's purpose is fixing the operation's own lifetime.

*Why (record only)*: The consumer uses the exported object through its handle. Retaining the future alone lets an overwrite of the slot free that object mid-operation.

<sub>v1 · major severity · area mp · 1 comments from 1 PRs</sub>

### v0035c1-004

**When** A change adds or fixes the lifetime of a local object whose handle another process or asynchronous consumer uses while an operation is in flight. The object lives in a slot that a later operation for the same key can reuse.

**Expect** Ask, as its own point, for a test that issues two operations reusing the same slot while the first is still in flight. The test must assert that the first operation's exported object itself, not only its future, stays alive and unreleased until that operation completes. A test with one operation, or one checking only futures, does not count.

*Why (record only)*: Only a same-slot overlap reproduces the overwrite. A test that checks futures passes with the bug present.

<sub>v1 · minor severity · area mp · 1 comments from 1 PRs</sub>

### v0038c1-003

**When** A test gates, skips or reroutes cases on device, platform or capability in a way that does not match what the implementation under test itself requires. One case is gating on what another implementation supports. The other is an ad-hoc or generic condition where the implementation needs a specific device.

**Expect** Ask to gate on exactly that requirement. Remove unneeded gating and its comments, and run those cases unconditionally. Express a real device requirement with the repository's device marker instead of an ad-hoc skip condition.

*Why (record only)*: Gating that misstates the requirement either hides coverage or obscures why a test is skipped.

<sub>v1 · minor severity · area tests · 2 comments from 2 PRs</sub>

### v0038c1-004

**When** A change gives a batched or multi-step operation all-or-nothing or rollback semantics, and its tests inject failure only before the operation starts or only check part of the state.

**Expect** Ask for a test where a fake dependency fails after accepting part of the batch. The test must assert that all state returns to its pre-call value, including in-process bookkeeping (maps, counters, locks, allocations), not only the backing writes.

*Why (record only)*: Partial completion is the case that exercises rollback. A failure before the batch begins tests nothing.

<sub>v1 · major severity · area overall · 1 comments from 1 PRs</sub>

### v0038c1-007

**When** A change handles a failure or fallback in a per-item state machine whose methods a caller may invoke repeatedly. It does so by clearing or resetting the item's state, or by inferring the condition from other fields, instead of recording it.

**Expect** Ask for an explicit named failed or bypass state that the item enters on the failure. That state must return the same fallback answer on every later call until a defined end of the item's lifecycle, instead of returning to a state that re-triggers the operation.

*Why (record only)*: Resetting or inferring the failure lets a repeated call redo lookups or take resources again after the failure.

<sub>v1 · major severity · area overall · 1 comments from 1 PRs</sub>

### v0039c1-002

**When** A change alters what a method returns or does for an item, and an external driver (scheduler, engine, poller, retrying caller) may call that method again for the same item before the companion call that advances the item's state, for example after a failure, fallback or deferral.

**Expect** As its own point, ask for a regression test that calls the method twice in a row for the same item, with no companion call between them. The test asserts that the second call gives the same answer and repeats no side effects, such as a lookup, a lock acquire or release, or a load submission.

*Why (record only)*: Drivers may re-query before advancing state. Tests that cover only the normal call sequence miss re-lookup, double-release and stale-state bugs.

<sub>v1 · minor severity · area overall · 1 comments from 1 PRs</sub>

### v0043c1-002

**When** A change adds, or adds a safeguard to, one pending or in-flight container whose entries are removed elsewhere (another thread, a callback, an error path). Other containers in the same component, possibly untouched by the diff, are filled and drained the same way.

**Expect** Raise a separate point naming each such other container and stating that it has the same silent-growth risk. Ask for the same safeguard on it (size observability, a bound or expiry, removal on every completion and error path). Accept deferring this to a follow-up issue.

*Why (record only)*: A leak pattern found in one container usually recurs in its siblings. Reviewing only the touched container leaves the others unmonitored.

<sub>v1 · minor severity · area distributed · 1 comments from 1 PRs</sub>

### v0045c1-002

**When** A change puts logic into one specialization (a backend, adapter or vendor binding) that is not specific to it and that sibling specializations would equally need, such as parsing or validating settings every sibling could have.

**Expect** Ask whether it is exclusive to that specialization. If not, ask to move it to the shared base class or common module, leaving in the specialization only what is truly specific to it, such as a thin conversion into its native binding.

*Why (record only)*: Generic logic inside one backend gets copied by every sibling backend that needs it.

<sub>v1 · minor severity · area distributed,kernels · 4 comments from 1 PRs</sub>

### v0045c1-003

**When** A diff changes a line or hunk unrelated to the PR's purpose without changing what it does: whitespace or newline only, reformatting, or a line removed and re-added unchanged.

**Expect** Ask, as a nit, to revert each such hunk so the diff contains only intended changes.

*Why (record only)*: No-op edits add review noise, blame churn and merge conflicts.

<sub>v1 · nit severity · area vllm-integration · 1 comments from 1 PRs</sub>

### v0045c1-006

**When** A change adds or documents a metric that reports a point-in-time level (usage ratio, occupancy, queue or container size) as a histogram or counter, sampled per tick or per event.

**Expect** Ask to make it a gauge reporting the current value, registered through the project's gauge registration helper, and to update the metric's documented type.

*Why (record only)*: A histogram of level samples hides the current value and depends on the sampling rate.

<sub>v1 · minor severity · area docs · 1 comments from 1 PRs</sub>

### v0045c1-007

**When** An interface takes a full sequence that it uses to derive keys, chunk boundaries or positions, together with per-position data, and requires or silently assumes that the data covers the whole sequence from its first position. Signs: the data's size is validated against the full sequence's length (even when that check looks correct), or the data's first row is implicitly treated as the sequence's first position. Incremental producers usually hold data only for the newly computed part of the sequence, while the earlier part is already stored or cached.

**Expect** Raise it as its own point and propose a concrete way to accept partial data, not only the observation that full coverage is required. Any good fix must let a caller state which part of the sequence the supplied data covers, validate the data's size against that covered part rather than the full sequence, and map each data row to its true position when building keys or chunks; existing full-coverage callers must keep working unchanged. Ask to document which positions the data is expected to cover. State the cost of leaving it as is: callers must pad or recompute data for positions that are already stored.

*Why (record only)*: Incremental producers hold only the suffix data; requiring the full prefix forces them to zero-pad or recompute rows that are already cached just to pass validation.

<sub>v3 · major severity · area core-other · 1 comments from 1 PRs</sub>

### v0045c1-008

**When** A PR claims to fix an off-by-one, a skipped first or last step, or a similar fencepost defect in existing counter-, index- or generator-driven logic, and changes a bound, comparison or step count to do so.

**Expect** Before accepting the claim, simulate the ORIGINAL code from its initial state, reading code outside the diff. Note the steps done before the first call (preload, prefetch, priming next()) and each counter's starting value, then list which item each call handles through the last. If the original already handles every item, raise as its own point that the claimed defect does not occur, citing those initial-state facts. Ask to drop the change, or to reduce it to the step that is actually missing, and to hold off on fixes to deprecated code whose existing logic works. Ask for a test that fails on the unmodified code. A test whose step count mirrors the new code proves nothing, and a plausible PR description does not count as verification.

*Why (record only)*: Fixes for bugs that do not exist change working control flow and can introduce the off-by-one they claim to remove.

<sub>v1 · major severity · area overall · 1 comments from 1 PRs</sub>

### v0048c1-001

**When** Code shared by all variants (devices, vendors, engines, backends, subcommands) gains something not every variant needs. The shared code may be a generic layer, base type, common service, package entry file or integration serving all variants. What it gains may be a branch, flag or import specific to one variant; one variant's code or options; text naming one vendor or engine; a base member some subclasses don't use; or a parallel structure for one variant beside an existing one doing the same job.

**Expect** Ask to move the variant-specific part behind an abstraction (platform layer, engine integration layer) or into the variant's own module, folder or subclass. Ask that one neutrally named structure serve all variants. Ask that generic code, names and messages not name a vendor or engine.

*Why (record only)*: Shared code that knows about its variants grows a branch per variant and couples every variant to the others.

<sub>v1 · major severity · area cli,mp,platform,vllm-integration · 12 comments from 7 PRs</sub>

### v0048c1-002

**When** A change adds or documents a lossy feature (quantization, compression, approximate reuse) whose evaluation shows only low-level fidelity numbers, such as reconstruction error, cosine similarity or compression ratio.

**Expect** Ask for end-to-end task-accuracy results on a real model for each offered configuration, compared against the lossless baseline. The results should use standard evaluation tasks, including long-context retrieval, and should go in the feature's docs.

*Why (record only)*: Small reconstruction errors do not tell users how much model output quality they lose.

<sub>v1 · minor severity · area docs · 1 comments from 1 PRs</sub>

### v0048c1-003

**When** A change adds or documents a user-facing setting (config field, CLI flag, plugin option) that users must set or that usage examples show, though its value could be derived from the data or model the code handles, or a value exists that works for the common case.

**Expect** Ask to infer the value at runtime where possible. Otherwise ask for a documented default that works for the common case, with the setting optional and left out of minimal usage examples.

*Why (record only)*: Every required setting is a chance to misconfigure the feature and raises the barrier to trying it.

<sub>v1 · minor severity · area docs · 2 comments from 1 PRs</sub>

### v0049c1-006

**When** Code catches an exception and continues without logging it, for example with pass, a default value or a skip. This includes handlers that a comment or docstring calls intentional or best-effort.

**Expect** Raise each such handler as its own point. Ask for a warning log in the handler that names the operation skipped and the exception, so that failures and backend mismatches stay visible.

*Why (record only)*: A silent handler hides real failures and backend mismatches.

<sub>v1 · minor severity · area gpu-connector · 1 comments from 1 PRs</sub>

### v0050c1-002

**When** A PR's title or description claims support for a new target, such as a device, platform, engine, mode or backend. For that target, the diff mainly adds stand-ins that let it import, start or be selected: a stub or stand-in runtime object, a fallback when detection fails, a layout or config override, or a guard. It is often verified by a single smoke run.

**Expect** Treat the claim as unproven. List every component the claimed path uses at runtime, such as memory sharing or IPC, server-side context and data transfer. For each one, point to code in the diff or in existing code that implements it for the new target. These do not count: a stub, a fallback, another target's implementation, a run that bypasses the component, or the absence of a visible gap. If any component is missing, raise a PR-level point. Ask the author to narrow the title and scope to what is delivered, or to implement the missing pieces before merging. Before calling a claimed value or step missing, trace the value actually used to its definition. Do not flag one that already computes what the PR claims.

*Why (record only)*: A title claiming support that stand-ins cannot deliver misleads users and hides unimplemented work. A value under another name may already deliver the claim.

<sub>v2 · major severity · area overall · 1 comments from 1 PRs</sub>

### v0051c1-001

**When** A diff adds or keeps a name or label (function, identifier, file, setting, enum value) that does not say exactly what the thing does or holds. It may be too generic, narrower than the behavior, or contain a misleading word. It may lack the codebase's qualifier, be named after a different kind than its type, or be readable as two quantities. Other cases: a function not named verb + noun, a test file named after an entry point, or another feature's label reused.

**Expect** Ask for a concrete rename: verb + noun for functions, the type's name, the unit tested, or the codebase's qualified term. Drop misleading words. Rename companion types consistently. Split a setting that mixes trigger and amount, and add a dedicated label for new data.

*Why (record only)*: Imprecise or misleading names make readers and maintainers guess what code does.

<sub>v1 · minor severity · area ci-build,core-other,docs,gpu-connector,mp,overall,vllm-integration · 15 comments from 12 PRs</sub>

### v0051c1-003

**When** A comment or docstring (in code, scripts or config) is long for what it annotates. It narrates internals, history or rationale, repeats an explanation given elsewhere, or has no clear purpose there. This includes a single parameter or field entry that explains behavior beyond what the parameter is.

**Expect** Ask, as a nit, to cut docstrings to caller-facing behavior and delete other narration. Keep each parameter entry to a short definition, and move behavior that readers need into a Note section of the docstring. A fact needed at a call site becomes a short inline NOTE. Propose the wording.

*Why (record only)*: Long narration buries the contract and goes stale.

<sub>v1 · nit severity · area ci-build,mp,vllm-integration · 9 comments from 3 PRs</sub>

### v0051c1-005

**When** A diff adds or keeps a public function, method, class or attribute (no leading underscore) that nothing outside its own module or class uses.

**Expect** Search for users outside the module, including integrations that import it. If none are visible, ask to make it private with a leading underscore so the public interface stays minimal. If usage is unclear, ask the author whether other modules use it.

*Why (record only)*: Every public name is surface that others may come to depend on, and complexity grows fast when interfaces are not kept minimal, especially in AI-maintained code.

<sub>v1 · minor severity · area mp,vllm-integration · 2 comments from 2 PRs</sub>

### v0051c1-006

**When** A client recovers from a peer's or server's restart (reconnect, re-register, reload), and its original setup negotiated or agreed values with that peer, which its components cached. A fresh peer reverts those values to its own configuration.

**Expect** Ask that recovery redo every negotiation step of the initial setup, not only registration. Before re-registering state or marking the connection healthy, recovery must verify that the renegotiated values match the client's cached ones. On a mismatch it must fail or reconfigure, not continue.

*Why (record only)*: A restarted peer silently reverts negotiated state, so re-registering alone leaves both sides running with mismatched parameters.

<sub>v1 · major severity · area vllm-integration · 1 comments from 1 PRs</sub>

### v0052c1-001

**When** A docstring or comment on code that validates, rejects or guards against cases describes those cases by a bad outcome (silently wrong results, corruption, 'would fail', 'rather than fail'). The same sentence does not say that this code raises, returns or blocks for them. Conditional wording ('would', 'the others') does not make it clear. Neither does a Raises section or other text that matches the code.

**Expect** Raise it as its own point. Quote the sentence and ask the reader's question: does this code produce that outcome, or does it raise? Ask for a statement of what the code does for each rejected case: which error it raises, or what it returns, and under which condition. Ask that the bad outcome appear only as the reason ('without this check, ...') or be dropped. Propose the wording.

*Why (record only)*: A reader can take a described failure mode as the function's own behavior and misjudge whether the function fails loudly.

<sub>v2 · minor severity · area vllm-integration · 1 comments from 1 PRs</sub>

### v0052c1-002

**When** A new or edited docstring or comment relies on a term that is neither a codebase identifier nor a standard term, defined only in an aside or not at all. Often it is an everyday word given a special meaning.

**Expect** Check every such term in each touched docstring; flagging one does not cover the others. For each, quote it and ask what it means. Ask to rewrite the text without it, using codebase identifiers or standard terms, or to define it before its first use. Ask for the same fix in sibling docstrings that reuse it.

*Why (record only)*: Ad-hoc jargon makes a docstring unreadable to anyone but its author.

<sub>v1 · minor severity · area mp · 1 comments from 1 PRs</sub>

### v0054c1-001

**When** A diff names a value that exists at more than one scope (cluster-wide vs per-node or local), on more than one side of an interface, or in more than one unit, and the name does not say which. The name may be bare, or may use a vague contrast such as 'actual', 'sub' or 'logical'/'physical'.

**Expect** Raise each such name as its own point, even when other naming points are raised, and ask which one it is. Ask to rename it with an explicit qualifier for its scope, owning side or counted unit. Apply it consistently to its counterparts and to what callees expect. Deferring the rename to a follow-up is acceptable.

*Why (record only)*: Values that look alike but differ in scope or side get mixed up silently, for example a per-node value passed where a global one is expected.

<sub>v1 · minor severity · area core-other,kernels,vllm-integration · 4 comments from 3 PRs</sub>

### v0054c1-002

**When** A new or extended payload, record or table holds several fields whose meaning depends on order or column position. Examples are a message payload given as a list or tuple of primitive types, and table or macro rows of unlabeled booleans or numbers.

**Expect** Ask for named fields. For a payload, ask for a dataclass or equivalent typed named-field type, sent and handled instead of an ordered list. For a table, ask for a separate definition per entry with a short comment on what it is for, and for its facts written as an explicit list set by field name.

*Why (record only)*: Position-dependent encodings are unreadable and break silently when a field is added or reordered.

<sub>v1 · minor severity · area kernels,mp · 2 comments from 2 PRs</sub>

### v0054c1-003

**When** A diff removes or replaces a use of a function, method, class or setting defined elsewhere, possibly outside the diff. Or it adds or keeps a family of similar definitions, such as predicates, accessors or bindings. Either way, some definitions may have no user.

**Expect** Search for users of each one. Unless a user is visible, raise it as its own point and name the definitions. Ask the author to check for callers and to delete those with none, along with code only they serve, in the same PR. For a large family, a follow-up is acceptable. Ask even without proof that a definition is unused.

*Why (record only)*: Unused definitions are API surface that must be kept working and that misleads readers about what is supported.

<sub>v1 · minor severity · area distributed,overall · 2 comments from 2 PRs</sub>

### v0054c1-004

**When** A class, type, module, file or message is named after one platform or device, but it serves, or is meant to serve, other platforms too. Or what defines it is a role, such as where the work runs or how data moves, rather than the platform.

**Expect** Raise each such name as its own point, even when the name matches the current mechanism or other vendor-wording points are raised. Ask to rename it after its role, or after the full set of platforms it serves. Ask to rename companion types, messages and files consistently.

*Why (record only)*: A platform name misleads as soon as another device reuses the component, and it hides what the component actually does.

<sub>v1 · minor severity · area mp · 3 comments from 1 PRs</sub>

### v0054c1-005

**When** Code introduces several terse local or loop-carried state variables that together track an in-progress operation, such as a pending run, batch, window or segment. A reader cannot tell from the names what each one holds.

**Expect** Ask, as a nit, for a short comment at their declaration defining each variable. It should say what the variable holds, in which unit, and which item, segment or resource it refers to. Alternatively, ask for names that say this.

*Why (record only)*: Accumulator state in coalescing loops is hard to follow unless each variable's meaning is stated.

<sub>v1 · nit severity · area kernels · 1 comments from 1 PRs</sub>

### v0054c1-006

**When** Code exposes, re-exports, imports or constructs one variant's concrete implementation, such as one device's, backend's or engine's class. An existing factory or dispatcher already selects among the variants.

**Expect** Ask to expose or call that factory instead and to drop the direct reference to the variant. Variant selection then stays in one place, and callers need not know which variant is active.

*Why (record only)*: Exposing one variant beside a factory creates a second dispatch path that callers must keep in sync, and it bypasses the factory for new variants.

<sub>v1 · nit severity · area platform · 1 comments from 1 PRs</sub>

### v0054c1-007

**When** A C++ struct or class adds or keeps data members of built-in type, such as bool, integer, enum or raw pointer, without default member initializers.

**Expect** Ask to give every such member a default value (e.g. `bool is_mla = false;`), so that no construction path leaves a member uninitialized.

*Why (record only)*: Reading an uninitialized built-in member is undefined behavior, and what it holds varies by compiler and construction path.

<sub>v1 · minor severity · area kernels · 1 comments from 1 PRs</sub>

### v0055c1-001

**When** Callers of a shared routine or accessor family do part of its job. This can be a step that must accompany every call (release, reclaim, teardown), added at several call sites or stated as a caller obligation. It can also be preparation of the input at the call site that depends on what selects the case (format, mode, index).

**Expect** Ask to move that work inside the routine or routines. Callers should pass the raw input plus whatever selects the case. Ask to remove the per-site code and the caller obligation. If a constraint prevents this, ask for a single helper in one place, with the constraint stated there.

*Why (record only)*: Work done at call sites breaks the routine's encapsulation, and callers can forget or duplicate it.

<sub>v1 · major severity · area core-other,overall · 2 comments from 2 PRs</sub>

### v0055c1-002

**When** A docstring or comment describes how behavior differs across several cases (formats, modes, variants, input kinds) as consecutive run-on sentences in one paragraph.

**Expect** Ask, as a nit, to put each case on its own line or bullet, starting with the case's name, so each case's behavior can be read on its own.

*Why (record only)*: Dense multi-case paragraphs hide where one case ends and the next begins, which makes it hard to find and check one case.

<sub>v1 · nit severity · area gpu-connector · 1 comments from 1 PRs</sub>

### v0055c1-004

**When** A function takes, returns or re-views tensors, structured values, or strings or enums with a fixed set of valid values, and its docstring describes them, or the transformation between input and output, in prose.

**Expect** Ask the docstring to state, for each argument and for the return value:
- the concrete type;
- the shape, with named dimensions;
- the stride, where the function relies on or changes the memory layout;
- the allowed string or enum values;
- which format or enum value is returned.

Ask to replace the prose narration with these statements. This applies to private helpers too.

*Why (record only)*: Inputs and outputs stated directly can be checked, and the text is shorter than narration the reader has to simulate.

<sub>v1 · minor severity · area gpu-connector,vllm-integration · 3 comments from 1 PRs</sub>

### v0055c1-005

**When** A diff adds to, edits or reworks a family of many similar small definitions that follow a shared naming pattern, such as boolean predicates, accessors, per-variant facts or properties, or the language bindings that expose them.

**Expect** Raise one PR-level point about the whole family, including members that existed before the PR. Ask the author to check how many members are actually used, counting both native and Python callers outside the defining file, and to remove or stop exposing the ones that are not. A follow-up is acceptable. Raise it even when every member looks plausibly useful. A point about a few individual new fields or members does not replace this audit.

*Why (record only)*: Large helper families accumulate dead API surface that nobody prunes one member at a time.

<sub>v1 · minor severity · area overall · 1 comments from 1 PRs</sub>

### v0057c2-001

**When** A change relies on code to handle inputs it was not tested with. One case is an existing component given a new kind of input. The other is new code that converts, slices or reassembles data whose layout differs across the supported formats or variants, even when its tests cover many configurations of the code itself.

**Expect** Raise it as its own point. Ask for a test that feeds exactly each such case. For converting code, list every currently supported data format and ask for an end-to-end test parametrized over all of them. The test runs each format through the full path, across the configurations it converts between, and asserts the data comes back intact. A format the code must not accept needs a test showing it is rejected with an error. Breadth over the code's own parameters with one format does not count, and neither do upstream exclusions.

*Why (record only)*: Layout-dependent code silently corrupts the formats its tests never ran.

<sub>v2 · major severity · area mp,overall · 2 comments from 2 PRs</sub>

### v0058c3-002

**When** A PR contains a part that could land and be reverted on its own. This may be an independent fix, feature or optimization, or logic unrelated to the stated topic. It may also be a supporting change the main change motivates, such as a fallback, a workaround for a limit the main change runs into, or a prerequisite fix, especially one that takes a noticeable share of the diff.

**Expect** Raise a PR-level point naming each separable part and its rough share of the diff. Ask to move each part into its own PR, landed first if the main change depends on it. That the main change needs the part, or that someone asked for it, is a reason to land it first, not to keep it bundled. When the PR claims a performance gain, ask for measurements of each part alone, with the others disabled.

*Why (record only)*: Focused PRs are easier to review, land and revert. A bundled supporting part hides the main change.

<sub>v2 · major severity · area distributed,overall · 3 comments from 3 PRs</sub>

### v0058c3-005

**When** A change enables a performance feature by default, or justifies it with benchmarks, measured only in an emulated, compatibility or fallback mode rather than the real hardware or production path the default will run on.

**Expect** Ask for a benchmark run in the real production mode before the feature is on by default, and to keep it off by default until that run exists.

*Why (record only)*: Compatibility modes have different bottlenecks than the real data path, so their gains may not carry over.

<sub>v1 · major severity · area overall · 1 comments from 1 PRs</sub>

### v0058c3-006

**When** A change fixes or replaces a rule or condition, and its tests would still pass under a plausible wrong version: the old rule, an alternative rule, or the change dropped at a real call site or in another mode. Typical causes: degenerate inputs on which the alternatives agree, and tests that call a helper directly instead of the real entry paths.

**Expect** Name each surviving wrong version. Ask for inputs on which the intended rule and each alternative give different results, and for a test through every real path the change touches (each caller and mode), so that reverting any single part fails a test.

*Why (record only)*: Tests that cannot tell the change from its reversal or alternatives do not protect it.

<sub>v1 · major severity · area mp · 2 comments from 1 PRs</sub>

### v0060c1-001

**When** Code slices, indexes or reinterprets stored data by offsets computed from an assumed layout property, such as equal-width units laid out back to back, an innermost axis, or contiguity. Not every supported or foreseeable format has that property, and the registration or slicing code does not check it.

**Expect** Raise it as its own point, separate from points about which producer or topology made the data. Ask what guarantees the property, and name the formats that break it. Ask to refuse those formats where data is registered, or to document the assumption and fail loudly at the slicing site. An exclusion keyed on something else counts only if it is shown to exclude every breaking format.

*Why (record only)*: Offset math applied to a layout it does not fit returns wrong data with no error.

<sub>v1 · major severity · area mp · 1 comments from 1 PRs</sub>

### v0060c1-002

**When** New code converts, slices, reshards or reassembles stored data between configurations, such as different parallel sizes or shard counts. The data's layout differs across the formats the system supports.

**Expect** Raise it as its own point. Name every currently supported data format. Ask for one end-to-end test parametrized over all of them, running the full write -> transform -> read path across configuration pairs. The test asserts a bit-exact round trip, or that a format the code cannot handle is refused with an error. Coverage of the code's own parameters or internal descriptors with one format does not count, and neither does arguing that a format is excluded upstream.

*Why (record only)*: Transform math that is right for one format silently corrupts the others. Only a per-format round trip catches this.

<sub>v1 · major severity · area mp · 1 comments from 1 PRs</sub>

## Knowledge (15)

### v0011c1-003

**When** One MP-engine module calls, holds or receives a sibling module.

**Expect** MPEngineContext owns all submodules and the storage manager. Submodules include the management module, the GPU/CPU transfer modules, blend modules and others. Each module holds a reference only to the context and cannot see its siblings. Ask to call `self._ctx.<method>` instead, letting the context dispatch to the correct module.

*Why (record only)*: Only the context knows which sibling, for example which transfer module, is active. Wiring siblings to each other bypasses the ownership tree and couples the modules.

<sub>v3 · major severity · area docs · 1 comments from 1 PRs</sub>

### v0019c1-009

**When** Transfer code needs KV group geometry or block IDs, or adds types holding it.

**Expect** KVLayerGroupsManager (lmcache/v1/kv_layer_groups.py) holds all kernel-group and object-group information for a registered KV cache. It is built during register_kv_cache in a transfer-mode-agnostic way. Require each path to build it and parse block IDs per KV layer group; remove types that re-derive it.

*Why (record only)*: A second representation of group geometry duplicates the source of truth and drifts from it, and paths that do not use KVLayerGroupsManager lack hybrid-model support.

<sub>v3 · major severity · area overall · 3 comments from 1 PRs</sub>

### v0023c1-004

**When** A diff keeps an old public name after a rename, or adds or edits a base class with many methods.

**Expect** LMCache provides `@lmcache_deprecate` in `lmcache.utils`. MP-mode code: lmcache/v1/multiprocess/**, lmcache_mp_connector.py, vllm_multi_process_adapter.py. Keep an old name as a `def` wrapper with it, not an alias. Ask base-class docstrings to mark which methods MP mode uses and which only non-MP mode does.

*Why (record only)*: Non-MP mode is deprecated. Its code must warn users and be clearly separable from the MP path so it can be removed later; readers of shared bases must be able to tell which methods the MP path depends on.

<sub>v5 · minor severity · area gpu-connector,mp · 3 comments from 2 PRs</sub>

### v0023c1-009

**When** Code stores engine KV cache tensors or views on `self` (any class, however short-lived), a closure or a cache.

**Expect** Every reference LMCache holds to the engine's GPU KV tensors must be dropped when the serving engine disconnects or unregisters its KV cache. Ask to keep only derived metadata or pass tensors per call.

*Why (record only)*: Hidden references to GPU KV tensors keep engine memory alive after the engine disconnects.

<sub>v5 · major severity · area gpu-connector · 1 comments from 1 PRs</sub>

### v0026c1-007

**When** A change adds an MP-server message-queue handler or client call that only returns information, not a KV-cache operation.

**Expect** In the MP server, the message-queue path is reserved for KV-cache operations and their lifecycle, plus liveness checks of that path. Informational queries belong on the server's HTTP endpoints. Ask to serve it over HTTP.

*Why (record only)*: This keeps the KV-cache message path focused on cache traffic and uses HTTP for ad-hoc information queries.

<sub>v2 · major severity · area mp · 1 comments from 1 PRs</sub>

### v0026c1-011

**When** Code updates recency (LRU touch, eviction order) for a sequence of chunks, on a hit or store.

**Expect** LMCache convention: touch or insert one sequence's chunks in reverse order, last chunk first, so suffixes are evicted before prefixes. Flag forward-order updates; ask to follow the existing LRU update code.

*Why (record only)*: Evicting a prefix chunk makes every later chunk of that sequence unusable, so suffixes must be evicted first.

<sub>v2 · minor severity · area core-other · 1 comments from 1 PRs</sub>

### v0037c1-001

**When** A diff adds or edits tests, as a new file or as cases in an existing file, in a location that does not match their scope. One case is a test folder outside the top-level tests tree, such as one inside the package. Another is platform- or vendor-specific cases in a shared, platform-neutral test file or folder.

**Expect** LMCache keeps all tests under the top-level tests/ tree, mirroring the source path, with platform-specific tests under tests/v1/platform/<device>/. Ask to move the new cases, or the touched file, there. Raise this even when the file or folder existed before the PR, or when sibling cases for other devices follow the same pattern. Deferring the move to a follow-up PR is acceptable.

*Why (record only)*: Tests in stray folders or mixed into shared files are hard to find and to run per platform. An existing misplacement is not a precedent.

<sub>v1 · minor severity · area tests · 2 comments from 2 PRs</sub>

### v0039c1-001

**When** An added or edited line uses a vendor device namespace such as `torch.cuda` directly (a call, a constructor, a type annotation) outside the platform code that implements the device abstraction. This includes engine integration modules and files that already use CUDA.

**Expect** LMCache code reaches device APIs only through the torch_dev device abstraction, which keeps it device-agnostic, and a CQ check enforces this. Flag each direct use and ask for the torch_dev equivalent. Do not exempt a module because it already uses CUDA or targets one engine.

*Why (record only)*: Direct torch.cuda use breaks non-CUDA devices and fails the CQ check that enforces the device abstraction.

<sub>v1 · major severity · area vllm-integration · 1 comments from 1 PRs</sub>

### v0040c1-003

**When** A test replaces a method on an object or class by plain attribute assignment (e.g. `obj.method = MagicMock(...)`).

**Expect** LMCache's mypy check covers tests and rejects assignment to a method with `Cannot assign to a method [method-assign]`. Flag each such assignment. Ask to use `unittest.mock.patch.object(obj, 'method', ...)` instead, as a context manager, decorator or fixture.

*Why (record only)*: Direct method assignment fails the repository's mypy CQ check.

<sub>v1 · minor severity · area tests · 1 comments from 1 PRs</sub>

### v0042c1-001

**When** A PR adds or changes code, tests or docs used only by LMCache's in-process (non-MP) mode, with no MP-mode counterpart. This covers a fix, feature, unit test or deployment guide.

**Expect** In-process mode is deprecated. New implementation work there is not accepted, and MP mode is the recommended default. Raise it as a PR-level point. Ask to port the work to MP mode, rewrite docs for MP mode, and drop new tests of in-process-only code. A PR entirely in that scope should be closed or redirected to MP, migration/removal or docs work. Do not flag code shared with MP mode. In-process code: lmcache/inprocess/, LMCacheConnectorV1, in-process GPU connectors, cache engine, storage backends, lookup clients, layerwise loading. MP code: lmcache/v1/multiprocess/, lmcache_mp_connector.py, vllm_multi_process_adapter.py.

*Why (record only)*: Maintainers no longer accept new work on in-process mode, whatever its technical correctness, and recommend MP mode for production.

<sub>v1 · blocker severity · area overall,tests · 8 comments from 7 PRs</sub>

### v0045c1-005

**When** Code validates that a configured device or resource path is the specific kind a feature requires, using only a broad check (it exists, it is a character or block device, it is a file) that other, incompatible kinds of device or resource would also pass.

**Expect** Ask that the validation also check a property that actually identifies the required kind, such as a stable kernel naming convention, a device class or driver attribute, or a capability query, so that a path of the wrong kind is rejected at configuration time rather than failing obscurely at I/O time. The error raised should name what kind of device was expected and, where there is one, the expected form of the path.

*Why (record only)*: A character-device check alone accepts non-NVMe devices, which then fail later and less clearly inside the I/O path.

<sub>v1 · minor severity · area storage · 1 comments from 1 PRs</sub>

### v0048c1-004

**When** A change adds, renames or documents a command or subcommand of the `lmcache` CLI.

**Expect** LMCache maintainers prefer CLI command and subcommand names without '-'. Ask to rename a hyphenated command to a single word, and to update its help text and docs to match. Option flags are not affected.

*Why (record only)*: This is the maintainers' stated naming convention for the lmcache CLI.

<sub>v1 · minor severity · area docs · 1 comments from 1 PRs</sub>

### v0049c1-001

**When** Code re-implements what the standard library or LMCache already provides, even when the existing function or class is outside the diff. This covers manual grouping, counting or deduplicating loops, and logic repeating another function's, including hand-written tensor view, permute or stride manipulation. It also covers a whole result, stats or report type rebuilt beside an existing class, and an LMCache capability rebuilt or reached through another channel.

**Expect** Raise each re-implementation as its own point. Name the library function or existing code and ask to reuse it. When a whole type duplicates an existing class, name that class, not only smaller helpers inside the new type. Known locations:
- eviction policies: lmcache/v1/distributed/eviction_policy/
- MP server health checks and communication: the ZMQ MessageQueueClient, as in the health-monitoring thread in vllm_multi_process_adapter.py
- re-viewing a strided or permuted tensor in memory order: attempt_permute_to_contiguous_view in lmcache/v1/gpu_connector/kv_format/contiguity.py
- benchmark result statistics (durations, percentiles, throughput, ops/s): the existing `Metrics` class

*Why (record only)*: Duplicated functionality drifts from the original and adds maintenance.

<sub>v1 · major severity · area cli,distributed,docs,mp,vllm-integration · 7 comments from 5 PRs</sub>

### v0056c1-001

**When** Code determines, detects, validates or explains (in an error message or doc) which KV cache layout the engine uses. This includes code that already reads vLLM's resolved layout, its env var or its layout getter.

**Expect** vLLM resolves the layout in this order: attention-backend requirement, then VLLM_KV_CACHE_LAYOUT, then the KV connector's declared preference (get_required_kvcache_layout), then the default. Raise as its own point, even when the resolved value is read. Ask that layout logic, fallbacks and messages also check the connector's declared preference. Messages must not name only the env var as the way to select the layout.

*Why (record only)*: Skipping the connector's declared preference can make LMCache's inferred layout, or the guidance it gives users, differ from the layout vLLM actually allocates.

<sub>v1 · minor severity · area vllm-integration · 1 comments from 1 PRs</sub>

### v0058c3-004

**When** A diff adds `from __future__ import annotations` to a Python module, new or existing.

**Expect** LMCache convention is to quote forward references (e.g. `-> "Foo"`) instead of enabling postponed annotations. Ask (nit) to remove the import and quote the forward references that need it. Raise it for every module in the PR that adds the import, not only the first.

*Why (record only)*: Keeps annotation style and runtime annotation behavior consistent across the codebase.

<sub>v1 · nit severity · area vllm-integration · 1 comments from 1 PRs</sub>

## Retired (83)

- cx05k1-002: regrouped
- cx05k1-004: regrouped
- cx05k1-005: regrouped
- cx05k1-012: regrouped
- cx06k1-001: regrouped
- cx06k1-002: regrouped
- cx06k1-004: regrouped
- cx07k1-010: regrouped
- cx08k1-001: regrouped
- cx08k1-002: regrouped
- cx11k1-001: regrouped
- v0003c1-001: Group sibling implementations and shared base abstractions into their own subpackage folders
- v0003c1-003: Workers-to-coordinator events carry monotonic sequence numbers
- v0003c1-004: Reuse existing eviction policy implementations instead of writing new ones
- v0003c1-005: Unambiguous config names; separate trigger threshold from action amount
- v0003c1-007: Keep docstrings and comments to the contract; no implementation narration
- v0003c1-008: Public interface methods need docstrings and precise types
- v0003c1-009: Make needed parameters required rather than Optional with None default
- v0003c1-010: Source file ordering convention
- v0003c1-011: Renamed public APIs keep the old name as a deprecated wrapper
- v0004c1-001: Comments must be self-contained, with no PR-local planning labels
- v0006c1-004: Base types hold only inherent/used capabilities; others go in subclasses or opt-in interfaces
- v0008c1-001: Atomic file writes via a temporary file and rename
- v0008c1-002: Reset/clear must not free or discard state that in-flight work still holds
- v0008c1-003: Regression test for reset/clear while work is active
- v0009c5-004: diagram instead of prose for control flow across components
- v0009c5-005: no fallback path for a dependency that is always present where the code runs
- v0009c5-006: extension guides state concrete steps and complete, grouped API signatures
- v0009c5-007: documentation claims must match the current code and describe one mode
- v0009c5-008: vendor-neutral, capability-based framing of device-generic concepts
- v0009c5-009: extension guides: minimal basic path plus a separate opt-in advanced section
- v0010c1-001: names must match the actual scope, action and owner of what they name
- v0011c1-001: regression test for a value changing between observation and use
- v0011c1-004: narrow standalone file in a general-purpose folder
- v0011c1-005: precise, verified scope for claims about hardware/backend behavior
- v0011c1-006: capture change-detection baseline when the dependent state is established
- v0011c1-007: every client path must complete a new lifecycle/release step
- v0011c1-008: concurrent-consumer test for lazy one-time processing
- v0013c2-001: consolidated
- v0014c1-001: consolidated
- v0015c1-004: minimal tests for straightforward functions, in the category's shared test file
- v0015c1-005: user-facing docs for new user-visible support
- v0015c1-006: observability for leak-prone pending-work containers
- v0015c1-007: don't duplicate config validation the owning engine already performs
- v0017c2-001: docs for new or changed user-visible behavior and its consequences
- v0017c2-002: method contracts: docstrings with parameters and return values, precise types on interfaces
- v0017c2-003: reject old-format persisted entries instead of defaulting missing fields
- v0017c2-005: redundant logging and the bookkeeping that serves it
- v0017c2-006: invalidate a handle before or regardless of a failing release
- v0019c1-004: no async or thread offloading for non-blocking calls
- v0019c1-005: status-query API instead of a polling loop
- v0019c1-007: keep still-accurate docstrings
- v0020c1-002: no silent fallbacks; fail clearly
- v0020c1-003: uniform representation instead of special-casing the trivial case
- v0020c1-004: use library utilities instead of hand-written equivalents
- v0022c1-001: tests that pin one implementation gate cases on unrelated device or backend availability
- v0023c1-001: names must state exactly what the thing is, without clashing or breaking sibling conventions
- v0023c1-003: reuse LMCache's existing shared implementation or channel instead of a parallel one
- v0023c1-007: new code duplicates logic already present in another function
- v0023c1-012: imports of native modules removed by the refactor
- v0024c1-001: explicit ownership of heap objects passed as raw owning pointers in C/C++
- v0026c1-002: no vendor or engine specialization inside the generic layer
- v0026c1-004: 'physical'/'logical' qualifies block or chunk size, never the block itself
- v0026c1-005: Shared files reached by path across separate directory trees
- v0026c1-006: Remove configuration knobs never set to a non-default value
- v0026c1-008: grouped or sharded processing must preserve request order in outputs
- v0026c1-009: sharded work must run concurrently
- v0026c1-010: dedicated enum or format value for a new kind of data
- v0026c1-013: merge redundant overlapping CI or end-to-end test variants
- v0027c1-001: Keep vendor/engine specifics out of the generic layer, in code and in its text
- v0027c1-002: Cut wordy or unclear comments and docstrings to the contract or a one-line NOTE
- v0031c1-003: deferred work must stay bound to the registration it captured
- v0032c1-001: deferred work re-resolving a reusable key: bind to the captured entry, fail directly, test re-registration on every path
- v0033c1-009: concrete argument and return shapes and values in docstrings
- v0035c1-001: reuse existing stdlib/LMCache code instead of re-implementing it
- v0036c2-003: test that an existing component supports the input case a change now relies on
- v0038c1-005: perform a required step once in the shared path, not at call sites
- v0038c1-006: AMD/HIP CI result on the exact head for HIP-built code
- v0040c1-002: CI evidence for changed paths that only a specific lane, or no lane, exercises
- v0041c1-001: removing a call or use may orphan its definition; ask to check and delete it
- v0045c1-001: specialization leaking into shared code
- v0045c1-004: positional primitive payloads
- v0046c1-001: Reuse the existing structure for a new variant instead of adding a parallel per-variant one
