# BACKLOG.md

Portfolio backlog for this repository. Pending items are candidates for
execution manually or via crew-chief. Entries sourced from archility audit are
tagged `[archility:YYYY-MM-DD]`; manual entries use `[manual:YYYY-MM-DD]`.

The archility twice-weekly job populates this file automatically via
`archility audit --write-backlog`. To execute a backlog item with crew-chief:
`crew-chief agent "Work on item: <item text>"`. Mark items `[x]` when complete
and move them to Done.

## Pending

## In Progress

## Done

- [x] [codecov:2026-11-25] **Patch coverage on PR #74.** The two uncovered lines in `scanner.py` (a failed
  background refresh) now have a test. (codecov-pr:74; rechecked 2026-12-24: every surviving line
  #74 changed is covered on `main`, so no further test is needed.)
- [x] [codecov:2026-11-20] **Patch coverage on PR #68.** The uncovered fallback line in `memory.py` (a note
  with no usable date) now has a test.
- [x] [manual:2026-11-13] **Quiet the `werkzeug` request log.** Measured over one day, request lines were
  about 96% of the service's journal. Successful requests are now logged only at DEBUG.
- [x] [manual:2026-12-23] **Upload build artifacts from CI.** The `build` job keeps the wheel and sdist for 14 days.
- [x] [manual:2026-12-23] **Run CI jobs only when relevant files change.** Jobs are skipped when a change cannot affect them (rules in `ci.yml`).
- [x] [bug-sweep:2026-11-29] **High — redact quoted/multiword named secrets.** Quoted
  values and multiword env lines are masked whole (unquoted multiword YAML/prose values are not).
- [x] [bug-sweep:2026-11-29] **Medium — refuse to append over a corrupt cold-memory bundle.**
  `append` reads the whole bundle strictly and fails without touching it.
- [x] [bug-sweep:2026-11-29] **Medium — fence in-flight scan refreshes.** An invalidation
  generation is checked before a report is cached.
- [x] [manual:2026-11-30] **Handoff transcript readers for Continue, Copilot and AGY.**
  A handoff brief now carries the recent conversation for those sources. AGY text
  comes from `conversations_fts` bodies sliced by `[step, byte]` offsets. Continue
  and Copilot skip non-chat roles and tool events.
- [x] [manual:2026-11-14] Default memory retention policy (`memory retention`: notes
  180d to a compressed cold store, cold bundles 365d, daily timer step). Revisit the defaults once
  the note count is known to grow.
- [x] [manual:2026-11-14] Merge stale notes per workspace (`memory merge`, rollup
  notes, originals moved to the cold store, daily timer step). Follow-up: an
  LLM-written rollup overview.
- [x] [manual:2026-11-13] Enable the Ollama condenser (`qwen3:14b`) and make
  the web UI non-blocking: removal writes the extractive note, then a worker
  upgrades it. Existing notes upgraded with `condense --all --refresh`.
- [x] [manual:2026-11-13] Daily clockwork timer for `condense --all --stale`
  (`scripts/install_condense_timer.sh`).
- [x] [manual:2026-11-13] Memory retention: `memory prune --older-than
  --max-per-repo [--dry-run]`.
- [x] [manual:2026-11-13] Sanitized markdown rendering in the Memory view.
- [x] [manual:2026-11-13] Promote the service-restart cgroup lesson to
  `traction-control/LESSONSLEARNED.md` (traction-control #141).

- [x] [manual:2026-08-23] Name `CHATHISTORY.md` in `AGENTS.md` as the
  local-only, gitignored session memory, alongside `LESSONSLEARNED.md`; it
  must not contain parsed session contents, credentials, copied logs, or
  private paths. Template: `traction-control/docs/templates/AGENTS.md`.
- [x] [manual:2026-08-27] Add `session-control restore --list` and
  `session-control restore <timestamp/provider/session-id>` for sessions
  newly moved to local trash. Restore metadata preserves provider-relative
  paths; restore refuses traversal and overwrites, and rebuilds the Continue
  index when needed. Sessions trashed before this change remain manual
  recovery cases. [manual:2026-05-03]
- [x] [manual:2026-08-27] Add provider format probes that report unsupported
  session-index, session-file, workspace, and event-log schema drift in the
  web UI without hiding sessions from unaffected providers. [manual:2026-05-03]
