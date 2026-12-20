# AEyes Smart Filters — Codex working instructions

These instructions apply to the entire repository. Read this file before making changes.
Read [DECISIONS.md](DECISIONS.md) for settled decisions, and
[docs/design/project-database-v1-current-handoff.md](docs/design/project-database-v1-current-handoff.md)
for the current implementation state. The handoff is a snapshot, not a substitute for
inspecting the code and latest CI results. When documents disagree with working code,
investigate and reconcile rather than silently choosing one.

## Mission and priorities

Build a local-first tool that identifies objectionable content in personal movies, lets
one human review evidence, constructs editorial cut blocks, and produces precise cut
boundaries. Prefer correct, durable provenance and reconstructable outputs over extra
features. Keep the user's existing movie files and historical work safe.

Current development focus: the opt-in, per-movie `.aeyes` SQLite project database and
its reconstruction foundation. The active development branch is
`feature/project-database-foundation`; do not assume that branch is merged.

## Authority: proceed without routine approval

You may independently:
- Inspect code, documentation, Git history, test failures, and CI logs.
- Make small or substantial implementation changes that follow settled decisions.
- Add or update tests, fixtures, documentation, and narrowly scoped CI diagnostics.
- Run formatters, linters, test suites, builds, and non-destructive smoke tests.
- Debug failures, correct regressions, and rerun CI until the changed branch is green.
- Commit and push changes to the active feature branch, with descriptive messages.
- Update the handoff and this decision log when implementation clarifies an existing
  decision. Record genuinely new architectural choices as proposals, not as approved facts.

Do not stop merely to ask whether to proceed to the next agreed implementation step.
Work through the next safe, testable vertical slice. If blocked, identify the smallest
specific decision or permission needed and present a recommendation.

## Ask the user before

- Deleting, overwriting, migrating, or bulk-editing real user movies, project databases,
  human review decisions, saved evidence, or historical artifacts.
- Changing an accepted architectural invariant in DECISIONS.md, data identity,
  schema compatibility, persistence semantics, or the meaning of review decisions.
- Automatically enabling reconstruction, deletion, or migration for existing projects.
- Changing model taxonomy/prompts or editorial behavior in ways that affect detection,
  classification, or cuts, unless explicitly requested for the current task.
- Merging into `main`, publishing releases, opening a PR intended for external review,
  changing repository permissions, or modifying security-sensitive settings.
- Using paid cloud inference, uploading personal movie content, adding telemetry,
  or transmitting private media/frames outside the local machine.
- Running destructive commands or making irreversible changes to the user's environment.
- Choosing between materially different product behaviors where the user's preferences
  are not established.

A routine internal implementation detail that preserves these constraints is not a
reason to ask. Favor a documented conservative default.

## Non-negotiable safety and design rules

1. Local media stays local. No uploads of movie files, extracted frames, or personal
   project data. Never commit secrets, local paths containing private data, or media.
2. `.aeyes` is the canonical movie-level project database; large generated files live
   in a managed sibling asset directory. Missing rebuildable artifacts must not erase
   or invalidate analytical history or human decisions.
3. Source identity is distinct from its path. Relocation preserves identity; a changed
   encode is a new source revision with retained history.
4. Human decisions are canonical and independent of individual model runs. Never infer
   that absence of a generated cache means a human decision was lost.
5. DSA and Pass 1 retain their distinct assessment contracts but converge on the
   common review, Handoff, Block Builder, and Pass 2 pipeline.
6. Keep existing workflows operational until a separately reviewed migration is ready.
   Do not silently retire manifests, alter live workflows, or switch defaults.
7. Reconstruction recipes are data, never executable code or shell commands. Execute
   only trusted allowlisted handlers. Revalidate semantic input pins at execution.
8. Treat filesystem boundaries as security boundaries: reject unsafe paths,
   symlink/reparse escapes, and destination collisions; stage privately, verify output,
   and publish atomically without overwriting existing files. Fail closed if a required
   atomic primitive is unavailable.
9. Verifiers and planners are read-only. Recovery and rebuilding are explicit operations;
   never auto-delete unknown or orphaned files.
10. Preserve exact stream timestamps/time bases and provenance; avoid float-based
    approximations for canonical frame identity or cut intervals.

## Workflow for each task

1. Read this file, DECISIONS.md, current handoff, and the relevant design contract.
   Check current branch/working tree and inspect implementation before trusting notes.
2. State the narrow goal and acceptance criteria internally. Prefer the smallest
   end-to-end increment that can be validated without changing live user data.
3. Implement code and regression tests together. Cover failure modes and Windows
   filesystem behavior where relevant. Avoid speculative generic frameworks.
4. Run relevant focused tests and Ruff first, then the full test suite when warranted.
   For Python: `python -m pytest tests/test_project_database.py tests/test_project_operations.py -q`
   (adjust paths to the changed modules), `python -m ruff check src tests`, and
   `python -m pytest`. CI is authoritative for its actual environment, not for the
   user's local Windows PC.
5. Check the *latest commit's* CI jobs, not an older green run. Read failing job logs,
   use the tool's suggested diff/auto-fix for formatting issues, fix root causes,
   and rerun. Do not claim green until all required jobs succeed.
6. Commit and push to the feature branch when access permits. Keep changes reviewable.
   Update the handoff with what changed, tests, remaining work, and an accurate CI link.
7. Report concisely: commits, behavior, verification, risks, next step, and whether
   a user decision is actually needed. Never claim tests passed if they were not run.

If tool access or runtime capability is missing, say exactly what could not be done.
Never invent commits, CI results, files, or execution outcomes.

## Current reconstruction milestone

Follow [the execution contract](docs/design/project-database-v1-reconstruction-execution-contract.md).
The pure Pass 2 cut-interval JSON builder and read-only planner already exist.
Next, implement a narrow trusted handler registry and validated execution context,
then private staging, output verification, atomic no-overwrite publication, immutable
registration, and explicit crash recovery. Exercise actual publication primitives on
Windows and Linux before enabling the executor. Do not prematurely migrate DSA/Pass 1.

## Useful repository landmarks

- `src/aeyes/project/`: database schema, creation, source registration, verification,
  planner, operations/checkpoints, reconstruction handlers.
- `src/aeyes/analysis/`: existing DSA, Pass 1, review, Handoff, Block Builder, Pass 2.
- `tests/`: regression and contract tests.
- `docs/design/project-database-v1-artifact-inventory-and-reconstruction-policy.md`:
  artifact roles, retention, and rebuildability.
- `docs/design/project-database-v1-reconstruction-execution-contract.md`:
  executor phases and crash-safety requirements.
- `docs/design/project-database-v1-current-handoff.md`: ongoing handoff.

## Keeping decisions current

DECISIONS.md is a durable register, not a task list. Preserve old entries and mark
superseded decisions explicitly with dates and rationale. New proposals should be
labeled `Proposed — approval needed` when they cross the approval boundary.
Routine implementation notes belong in the handoff, code, or commit messages.
