"""Cross-provider handoff: brief contents, launch command and web route."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest import mock

import pytest

from session_control import handoff
from session_control.actions import SessionActionError, SessionActionService
from session_control.scanner import SessionScanner
from session_control.web import create_app
from tests.helpers import seed_claude, seed_codex, write_jsonl


def _sessions(app_config):
    return {s.provider: s for s in SessionScanner(app_config).scan().sessions}


def test_targets_exclude_the_sessions_own_provider():
    everywhere = {"claude", "codex", "grok", "continue", "copilot", "agy"}
    assert set(handoff.HANDOFF_TARGETS) == everywhere
    for provider in everywhere:
        assert set(handoff.handoff_targets_for(provider)) == everywhere - {provider}


@pytest.mark.parametrize(
    ("target", "prefix"),
    [
        ("claude", "claude "),
        ("grok", "grok "),
        ("continue", "cn "),
        ("copilot", "copilot -i "),
        ("agy", "agy -i "),
    ],
)
def test_every_target_gets_its_own_launch_syntax(app_config, tmp_path, target, prefix):
    seed_codex(app_config.codex_root)
    session = _sessions(app_config)["codex"]
    command = handoff.handoff_command(session, target, tmp_path / "b.md")
    assert command.startswith(f"cd /workspace/example-project && {prefix}'Read ")


def test_claude_brief_has_conversation_and_skips_tool_parts(app_config):
    path = seed_claude(app_config.claude_root)
    write_jsonl(
        path,
        [
            {
                "type": "user",
                "sessionId": "c7df09f0-b9f2-4563-853e-f64fd095128f",
                "cwd": "/workspace/crew-chief",
                "message": {"role": "user", "content": "Build the service"},
            },
            {
                "type": "assistant",
                "sessionId": "c7df09f0-b9f2-4563-853e-f64fd095128f",
                "cwd": "/workspace/crew-chief",
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "tool_use", "name": "Bash", "input": {"command": "secret"}},
                        {"type": "text", "text": "Service built"},
                    ],
                },
            },
        ],
    )
    session = _sessions(app_config)["claude"]
    turns = handoff.recent_turns(session)
    assert [t.role for t in turns] == ["User", "Assistant"]
    brief = handoff.build_brief(session, turns)
    assert "Build the service" in brief and "Service built" in brief
    assert "secret" not in brief


def test_codex_brief_skips_bootstrap_text(app_config):
    path = seed_codex(app_config.codex_root)
    rows = [
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [
                    {"type": "input_text", "text": "<environment_context>x</environment_context>"}
                ],
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "Fixed the downloader"}],
            },
        },
    ]
    write_jsonl(path, rows)
    turns = handoff.recent_turns(_sessions(app_config)["codex"])
    assert [t.text for t in turns] == ["Fixed the downloader"]


def test_unreadable_format_falls_back_to_the_opening_message(app_config):
    session = _sessions_with_preview(app_config)
    brief = handoff.build_brief(session, handoff.recent_turns(session))
    assert "Opening message" in brief and "not readable" in brief


def _sessions_with_preview(app_config):
    seed_codex(app_config.codex_root)
    session = _sessions(app_config)["codex"]
    from dataclasses import replace

    return replace(session, provider="grok", preview="hello there")


def test_brief_is_private_and_truncated(app_config, tmp_path):
    seed_codex(app_config.codex_root)
    session = _sessions(app_config)["codex"]
    big = [handoff.Turn("User", "x" * 5000)] * 40
    brief = handoff.build_brief(session, big)
    assert len(brief) <= handoff.MAX_BRIEF_CHARS + 40
    path = handoff.write_brief(tmp_path / "h", session, brief)
    assert path.stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "h").stat().st_mode & 0o777 == 0o700


def test_command_rejects_same_provider_and_unknown_target(app_config, tmp_path):
    seed_codex(app_config.codex_root)
    session = _sessions(app_config)["codex"]
    with pytest.raises(handoff.HandoffError):
        handoff.handoff_command(session, "codex", tmp_path / "b.md")
    with pytest.raises(handoff.HandoffError):
        handoff.handoff_command(session, "nonsense", tmp_path / "b.md")
    command = handoff.handoff_command(session, "claude", tmp_path / "b.md")
    assert command.startswith("cd /workspace/example-project && claude ")
    assert str(tmp_path / "b.md") in command


def test_service_prepares_a_handoff_and_reports_bad_targets(app_config):
    seed_codex(app_config.codex_root)
    service = SessionActionService(app_config)
    session = _sessions(app_config)["codex"]
    _s, path, command = service.prepare_handoff(session.public_id, "claude")
    assert path.exists() and "claude" in command
    with pytest.raises(SessionActionError):
        service.prepare_handoff(session.public_id, "codex")


def test_web_route_launches_the_target_window(app_config):
    seed_codex(app_config.codex_root)
    config = app_config.__class__(**{**app_config.__dict__, "webterm_url": "https://term.example/"})
    app = create_app(config)
    session = _sessions(config)["codex"]
    with app.test_client() as client:
        client.get("/")
        with client.session_transaction() as flask_session:
            token = flask_session.get("csrf_token")
        with mock.patch.object(
            SessionActionService,
            "handoff_in_webterm",
            return_value=SimpleNamespace(window_index=3),
        ) as launch:
            response = client.post(
                f"/sessions/{session.public_id}/handoff",
                data={"target": "claude", "csrf_token": token},
                headers={"Origin": "http://localhost"},
            )
    assert response.status_code == 302
    launch.assert_called_once_with(session.public_id, "claude", "")


def test_cli_handoff_prints_the_brief_and_command(app_config, monkeypatch, capsys):
    from session_control import cli

    seed_codex(app_config.codex_root)
    session = _sessions(app_config)["codex"]
    monkeypatch.setattr(cli.AppConfig, "from_env", classmethod(lambda cls: app_config))
    assert cli.main(["handoff", session.public_id, "--to", "claude"]) == 0
    out = capsys.readouterr().out
    assert "Brief:" in out and "Run: cd /workspace/example-project && claude " in out
    assert cli.main(["handoff", session.public_id, "--to", "codex"]) == 1
    assert "already a codex session" in capsys.readouterr().err


def test_list_page_offers_a_handoff_on_every_row(app_config):
    seed_codex(app_config.codex_root)
    seed_claude(app_config.claude_root)
    sessions = _sessions(app_config)
    page = create_app(app_config).test_client().get("/").get_data(as_text=True)
    for provider, session in sessions.items():
        assert f'action="/sessions/{session.public_id}/handoff"' in page
        row = page.split(f'action="/sessions/{session.public_id}/handoff"')[1].split("</form>")[0]
        assert f'<option value="{provider}" ' not in row
        assert '<option value="grok" ' in row


def _grok_event(kind: str, **update):
    return {
        "method": "session/update",
        "params": {"sessionId": "s", "update": {"sessionUpdate": kind, **update}},
    }


def _grok_text(kind: str, text: str):
    return _grok_event(kind, content={"type": "text", "text": text})


def test_grok_brief_merges_streamed_chunks_and_skips_tool_noise(app_config):
    from tests.helpers import seed_grok

    session_dir = seed_grok(app_config.grok_root)
    write_jsonl(
        session_dir / "updates.jsonl",
        [
            _grok_text("user_message_chunk", "Repair the "),
            _grok_text("user_message_chunk", "Grok integration"),
            _grok_text("agent_thought_chunk", "private reasoning that must not leak"),
            _grok_text("agent_message_chunk", "Reading the code."),
            _grok_event("tool_call", toolCallId="t1", title="Read", rawInput={"path": "x"}),
            _grok_event("tool_call_update", toolCallId="t1", title="Read"),
            _grok_text("agent_message_chunk", "Fixed the bug."),
            _grok_event("turn_completed", stop_reason="end_turn"),
            _grok_text("user_message_chunk", "Thanks, now add tests"),
        ],
    )
    session = _sessions(app_config)["grok"]
    turns = handoff.recent_turns(session)
    assert [(t.role, t.text) for t in turns] == [
        ("User", "Repair the Grok integration"),
        ("Assistant", "Reading the code.\n\nFixed the bug."),
        ("User", "Thanks, now add tests"),
    ]
    brief = handoff.build_brief(session, turns)
    assert "Recent conversation" in brief and "private reasoning" not in brief


def test_continue_brief_reads_history_and_skips_other_roles(app_config):
    from tests.helpers import seed_continue, write_json

    path = seed_continue(app_config.continue_root)
    write_json(
        path,
        {
            "sessionId": path.stem,
            "title": "Continue repo summary",
            "workspaceDirectory": "/workspace/shock-relay",
            "history": [
                {"message": {"role": "system", "content": "hidden system prompt"}},
                {
                    "message": {
                        "role": "user",
                        "content": [{"type": "text", "text": "Summarize this repository"}],
                    }
                },
                {"message": {"role": "tool", "content": "tool output that must not leak"}},
                {"message": {"role": "assistant", "content": "The repo relays messages."}},
            ],
        },
    )
    session = _sessions(app_config)["continue"]
    turns = handoff.recent_turns(session)
    assert [(turn.role, turn.text) for turn in turns] == [
        ("User", "Summarize this repository"),
        ("Assistant", "The repo relays messages."),
    ]
    brief = handoff.build_brief(session, turns)
    assert "Recent conversation" in brief
    assert "hidden system prompt" not in brief
    assert "must not leak" not in brief


def test_copilot_brief_reads_messages_and_skips_tool_events(app_config):
    from tests.helpers import seed_copilot, write_jsonl

    session_dir = seed_copilot(app_config.copilot_root)
    write_jsonl(
        session_dir / "events.jsonl",
        [
            {"type": "session.start", "data": {"context": {"cwd": "/workspace"}}},
            {"type": "user.message", "data": {"content": "Compress the tool with tar gz"}},
            {
                "type": "assistant.message",
                "data": {"content": "", "toolRequests": [{"name": "bash"}]},
            },
            {"type": "tool.execution_complete", "data": {"content": "secret tool log"}},
            {"type": "assistant.message", "data": {"content": "Created archive.tar.gz."}},
        ],
    )
    session = _sessions(app_config)["copilot"]
    turns = handoff.recent_turns(session)
    assert [(turn.role, turn.text) for turn in turns] == [
        ("User", "Compress the tool with tar gz"),
        ("Assistant", "Created archive.tar.gz."),
    ]
    brief = handoff.build_brief(session, turns)
    assert "Recent conversation" in brief and "secret tool log" not in brief


def test_agy_brief_slices_fts_bodies_by_byte_offset(app_config):
    import sqlite3

    from tests.helpers import seed_agy

    conversation = seed_agy(app_config.agy_root)
    agent_body = "Index built."
    # Agent steps are single-byte slices of one reply, matching the live index.
    # Their step indexes sit between the two user steps so the reply stays one turn.
    agent_offsets = [[1 + byte * 2, byte] for byte in range(len(agent_body.encode()))]
    # "é" is two UTF-8 bytes; the second user step starts on a character boundary.
    user_body = "Build the indéxNow add tests"
    split = len("Build the indéx".encode())
    with sqlite3.connect(app_config.agy_root / "conversation_summaries.db") as connection:
        connection.execute(
            """
            INSERT INTO conversations_fts (
                conversation_id, chunk_index, user_body, agent_body,
                user_step_byte_offsets, agent_step_byte_offsets
            ) VALUES (?, 0, ?, ?, ?, ?)
            """,
            (
                conversation.stem,
                user_body,
                agent_body,
                json.dumps([[0, 0], [100, split]]),
                json.dumps(agent_offsets),
            ),
        )
        connection.execute(
            """
            INSERT INTO conversations_fts (
                conversation_id, chunk_index, user_body, agent_body,
                user_step_byte_offsets, agent_step_byte_offsets
            ) VALUES (?, -1, ?, '', ?, NULL)
            """,
            (conversation.stem, "drop this chunk", "[[0, 0]]"),
        )
    session = _sessions(app_config)["agy"]
    turns = handoff.recent_turns(session)
    assert [(turn.role, turn.text) for turn in turns] == [
        ("User", "Build the indéx"),
        ("Assistant", "Index built."),
        ("User", "Now add tests"),
    ]
    brief = handoff.build_brief(session, turns)
    assert "Recent conversation" in brief and "drop this chunk" not in brief


def test_agy_turns_tolerate_a_missing_or_garbled_index(tmp_path):
    assert handoff._agy_turns(tmp_path / "conversations" / "missing.db") == []
    index = tmp_path / "conversation_summaries.db"
    conversation = tmp_path / "conversations" / "sess.db"
    conversation.parent.mkdir(parents=True)
    conversation.write_text("", encoding="utf-8")
    import sqlite3

    with sqlite3.connect(index) as connection:
        connection.execute(
            "CREATE TABLE conversations_fts (conversation_id TEXT, chunk_index INT, note TEXT)"
        )
    assert handoff._agy_turns(conversation) == []


def test_grok_turns_tolerate_missing_or_garbled_transcripts(app_config, tmp_path):
    assert handoff._grok_turns(tmp_path / "absent.jsonl") == []
    broken = tmp_path / "updates.jsonl"
    broken.write_text(
        'not json message_chunk\n{"params": 1, "x": "message_chunk"}\n'
        '{"params": {"update": {"sessionUpdate": "user_message_chunk", "content": 7}}}\n',
        encoding="utf-8",
    )
    assert handoff._grok_turns(broken) == []
