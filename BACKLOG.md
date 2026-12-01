# BACKLOG.md

Portfolio backlog for this repository. Pending items are candidates for
execution manually or via crew-chief. Entries sourced from archility audit are
tagged `[archility:YYYY-MM-DD]`; manual entries use `[manual:YYYY-MM-DD]`.

The archility twice-weekly job populates this file automatically via
`archility audit --write-backlog`. To execute a backlog item with crew-chief:
`crew-chief agent "Work on item: <item text>"`. Mark items `[x]` when complete
and move them to Done.

## Pending

- [ ] [bug-sweep:2026-11-29] **High — redact quoted/multiword named secrets before persisting handoffs and memory.**
  `_NAMED_SECRET` stops at whitespace, so values such as `password="two words here"` mask only the first word and leave
  the rest of the secret in generated handoffs/condensed notes (`src/session_control/redaction.py:59-65`). Extend the parser for quoted and
  line-delimited values without swallowing adjacent prose, and add synthetic multiword password/token tests.
- [ ] [bug-sweep:2026-11-29] **Medium — refuse to append over a corrupt cold-memory bundle.**
  `read_bundle` returns partial/empty data on archive corruption and `append` then rewrites the target from that result,
  silently discarding older notes (`src/session_control/memory_cold.py:37-75`). Distinguish a valid empty archive from a
  failed read and preserve/quarantine the original; test a truncated existing bundle followed by append.
- [ ] [bug-sweep:2026-11-29] **Medium — fence in-flight scan refreshes when invalidating after a session action.**
  `invalidate()` only clears `_cache`; a background `_refresh()` that started earlier can write its stale report afterward,
  temporarily resurrecting deleted or moved sessions (`src/session_control/scanner.py:95-102,181-184`). Add an invalidation
  generation checked before cache publication and a deterministic event-ordered race test.
- [ ] [codecov:2026-11-25] **Raise patch coverage on PR #74: 91.3043% patched, 2 changed lines have no test coverage.** Files: src/session_control/scanner.py (2 missing, 90.47%). Add tests for the uncovered lines. (codecov-pr:74, https://github.com/casonk/session-control/pull/74#issuecomment-7155537290)
- [ ] [codecov:2026-11-20] **Raise patch coverage on PR #68: 98.1132% patched, 1 changed lines have no test coverage.** Files: src/session_control/memory.py (1 missing, 83.33%). Add tests for the uncovered lines. (codecov-pr:68, https://github.com/casonk/session-control/pull/68#issuecomment-7048965325)
- [ ] [manual:2026-11-13] Degrade the `werkzeug` request log (one INFO line per
  request, including polled pages) to WARNING, or DEBUG for polled endpoints,
  per the portfolio logging convention. Do it once the journal volume is known.

## In Progress

## Done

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
