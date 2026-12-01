# LESSONSLEARNED.md

Tracked durable lessons for `session-control`.
Unlike `CHATHISTORY.md`, this file should keep only reusable lessons that should
change how future sessions work in this repo.

## How To Use

- Read this file after `AGENTS.md` and before `CHATHISTORY.md` when resuming work.
- Add lessons that generalize beyond a single session.
- Keep entries concise and action-oriented.
- Do not use this file for transient status updates or full session logs.

## Lessons

- Antigravity conversation text for a handoff comes from `conversations_fts` in
  `conversation_summaries.db`, not the protobuf `steps` table in the per-session
  database. Slice `user_body` and `agent_body` with `[step_index, byte_offset]`
  pairs (byte offsets into the UTF-8 body; a slice ends at the next offset for
  that speaker). Concatenate consecutive slices from one speaker before making
  a turn: agent steps are often a single byte. Skip rows with `chunk_index < 0`.
- A process started from the web service lives in that service's cgroup, so
  `systemctl --user restart session-control-web.service` kills it. A tmux
  server first created by the Open action took every web-terminal window (and
  any agent shell running in one) down on a redeploy. Start such long-lived
  children in their own transient scope (`systemd-run --user --scope`), fall
  back to plain start when there is no user manager, and check
  `/proc/<pid>/cgroup` before assuming a restart is safe.
- Condensing a session must never lose data silently: write the memory note
  before any file moves, refuse the removal if the note cannot be written, and
  redact every string (including model output) before it reaches disk. Only
  send transcript text to a loopback model, and drop `<think>` reasoning blocks
  from model replies before storing them.
- Reusing a CSS card class means reusing its structure: `.session` is a
  three-column grid, so children placed straight into it spread across the
  columns. Wrap content in `.session-main` or give the variant its own
  `grid-template-columns`.
- `git push --force-with-lease` needs an explicit `ref:expected-sha` when
  pushing by URL (no tracking ref), or it reports "stale info".
- Grok accounts are separate `GROK_HOME` directories, the same way AGY accounts
  are separate Gemini directories. The registry stays in the default
  `~/.grok/profiles.json`. Do not point `GROK_HOME` at that file's parent when
  resolving the registry, or a selected account will hide the list of accounts.
- Codex, Claude Code, Continue, and Copilot accounts are separate directories
  too: `CODEX_HOME`, `CLAUDE_CONFIG_DIR`, `CONTINUE_GLOBAL_DIR`, and
  `COPILOT_HOME`. Keep each registry in the default home and do not locate it
  through the CLI's own home variable. The profile launchers drop
  `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`,
  `CONTINUE_API_KEY`, `COPILOT_GITHUB_TOKEN`, `GH_TOKEN`, and `GITHUB_TOKEN`
  for the child process so a token in the parent environment cannot pin every
  profile to one login. Plain `codex`, `claude`, `cn`, and `copilot` still
  inherit those variables.
- Reversible deletion needs locally stored, provider-relative restore metadata;
  a bare filename cannot safely reconstruct nested provider stores. Restore
  must accept only a configured-trash entry, reject traversal and symlink
  escapes, and never overwrite a newly created session path.
- Provider parsers must report an unsupported local schema in the UI while
  continuing to display unaffected providers. Format diagnostics must name
  only a filename or session directory, never a full private path.
- Document the repository around its real execution, curation, or integration flow instead of only the top-level folder list.
- Keep local-only, private, reference-only, or generated boundaries explicit so published or runtime behavior is not confused with offline material or non-committable inputs.
- Keep tracked examples, fixtures, and `.example` templates scrubbed of real paths, usernames, hostnames, account identifiers, or other instance-specific values; real operator data belongs only in gitignored local config.
- If the repo exposes a dashboard or admin surface, keep loopback-safe defaults in the app itself and treat wider network exposure as an explicit trust-boundary decision rather than a documentation assumption.
- Re-run repo-appropriate validation after changing generated artifacts, diagrams, workflows, or other CI-facing files so formatting and compatibility issues are caught before push.
- AI assistant session files may contain secrets, copied logs, personal data, and private paths; tests must use minimized synthetic fixtures rather than copied real transcripts.
- Codex web resume commands should preserve the session's recorded model or use an explicit local fallback, because inheriting the current global Codex default can break old sessions when auth-mode/model availability changes.
- Codex web resume commands should expose permission overrides separately from model selection: Codex config files can set defaults, but session-control launches need per-session `--sandbox` / `--ask-for-approval` choices because old sessions may have been recorded under different trust boundaries.
- Webterm-backed Open actions should create, select, and keep visible the target tmux window; if a launched command exits quickly, leave the error visible instead of letting tmux close the window and dropping the user back on the base shell.
- Webterm-backed Open actions must target the same base tmux session that the deployed WebTerm `ttyd` service and loopback API attach to. If Open appears to create only blank shells, compare `SESSION_CONTROL_TMUX_SESSION` with pit-box `WEBTERM_TMUX_SESSION` and the live `ttyd.service` / `pit-box-api.service` `ExecStart` lines before changing resume-command generation.
- Claude Code local JSONL can expose assistant `message.usage` token counts, model, cache, and service-tier metadata, but not plan limit windows, reset times, or usage percentages; label Claude limits as unavailable rather than estimating them from tokens.
- Claude CLI `auth status --json` is safe for subscription/auth polling but includes account-identifying fields and still does not expose plan limit windows on current releases; sanitize output before caching or rendering and keep the poller opt-in.
- For index-page bulk actions, do not nest selection forms inside per-session Open/Delete forms; keep toolbar-level forms separate and copy selected public ids into hidden inputs at submit time so existing row actions, CSRF checks, and provider-specific launch controls stay intact.
- The `.actions` flex container must use `align-items: flex-end` (not the default `stretch`). Without it, the `.permission-select` label (span + select, ~56px) makes `.open-form` taller than the adjacent Copy/Review/Delete buttons (~42px), causing those buttons to stretch vertically and look malformed. `flex-end` keeps all buttons at their natural height and bottom-aligns them with the Open button.
- `.open-form` must also use `justify-content: flex-end`. When the session card narrows enough for the flex algorithm to shrink `.open-form` below the width needed to keep the permission-select and Open button on one line, the Open button wraps to a new line inside `.open-form`. The default `justify-content: flex-start` then leaves Open left-aligned while Copy/Review/Delete (right-aligned via `.actions`'s `justify-content: flex-end`) sit on the right, creating a large unexplained gap. Adding `justify-content: flex-end` to `.open-form` right-aligns the Open button so it appears adjacent to Copy with only the normal 8px gap.
- For the web service, use `RestartForceExitStatus=SIGTERM` alongside `Restart=on-failure` so an unexpected TERM from outside systemd does not leave the proxy backend dead until manual restart. Caddy/mTLS will otherwise surface connection failures for the configured public origin even though the unit remains enabled.
- Multi-machine session visibility must federate a deliberately limited,
  host-labelled inventory rather than copying provider stores or transcripts.
  Keep session content, absolute paths, resume commands, delete targets, and
  state-changing actions on the owning machine; aggregate only validated
  metadata over an explicitly authenticated mTLS path.
- Background Claude usage probes must never resume user conversations: use
  a fresh print-mode session with `--no-session-persistence`, and fail without
  falling back to a saved session. Poll account limits independently of local
  transcript changes because other sessions can consume the same quota.
- Short-lived child sessions can accumulate while consuming tokens and disk.
  Prefer existing tools or in-process delegation for one-shot checks when a
  persistent child conversation is unnecessary. When a child session is useful,
  tag and track it so cleanup policies can expire them aggressively.
- Antigravity CLI (AGY) sessions are isolated only when `agy` is launched with
  `--gemini_dir <path>`. Setting `GEMINI_DIR` or `ANTIGRAVITY_GEMINI_DIR` does
  not switch the account: `agy` keeps using `~/.gemini` and the account already
  signed in there. Do not copy OAuth files between profile directories. When
  scanning multi-profile environments, the scanner must strictly guard
  against bleeding the operator's real default home profile into isolated test
  environments by comparing resolved root paths.
  retain its result in the parent and review short subagents through the scoped
  dry-run prune before moving them to trash. Recorded event span is a review
  signal, not proof of completion or dispensability.
- A chat-directed self termination must match the exact provider thread ID from
  the environment. Moving a local transcript to trash does not close a hosted
  chat or prevent its process from writing new artifacts. Keep the distinction
  explicit and rotate raw trash separately from metadata-only coverage records.
- After a chat-directed local removal, tell the user plainly to close or delete
  the hosted chat themselves. Do not describe a moved local file or an ended
  agent turn as termination of the hosted conversation.
- Providers that split session payloads from shared SQLite summary/search
  indexes need one reversible delete transaction: preserve validated index rows
  (including encoded binary fields), preflight all restore metadata before
  moving files, and treat unreadable active-session registries conservatively.
- Provider timestamps can be sentinel values: Antigravity (`agy`) sessions may
  report Go's zero time (`0001-01-01T00:00:00Z`). It parses fine but
  `astimezone()` raises `OverflowError`, and an unguarded template filter turns
  that one record into a 500 on the whole index page. Template filters and
  display helpers must never raise on data read from provider storage: catch
  `OverflowError`/`OSError`/`ValueError` and degrade to the raw value or
  "unknown". Reproduce with `session-control scan --json` against real local
  data, and cover sentinel timestamps in `tests/` fixtures.

- Anything copied out of a provider transcript into a new file (a handoff
  brief, an export, a log) must pass through `session_control.redaction.redact`
  first, and redaction must run before truncation. Transcripts contain pasted
  OAuth callback URLs, bearer tokens and `KEY=value` lines, and a brief is read
  and echoed by another assistant. Redaction is pattern-based, so it is a
  safety net and not a guarantee: never rely on it for a secret with no
  recognizable shape or label. Build fake secrets in tests from fragments so
  secret scanners do not flag the fixtures.
