"""Saved default models and one-off model choices at launch."""

from __future__ import annotations

import shlex
from dataclasses import replace
from types import SimpleNamespace
from unittest import mock

import pytest

from session_control import cli
from session_control.actions import SessionActionError, SessionActionService, _launch_command
from session_control.model_choice import (
    ModelDefaults,
    ModelError,
    model_suggestions,
    resume_model,
    with_model,
)
from session_control.scanner import SessionScanner
from session_control.web import create_app
from tests.helpers import seed_claude, seed_codex


def _sessions(app_config):
    return {s.provider: s for s in SessionScanner(app_config).scan().sessions}


def test_defaults_are_saved_privately_and_cleared(app_config):
    store = ModelDefaults(app_config.model_defaults_path)
    assert store.load() == {}
    store.update({"claude": " opus ", "codex": "gpt-x"})
    assert store.load() == {"claude": "opus", "codex": "gpt-x"}
    assert store.path.stat().st_mode & 0o777 == 0o600
    store.update({"claude": "", "codex": "native"})
    assert store.load() == {}


@pytest.mark.parametrize("changes", [{"claude-web": "opus"}, {"claude": "--yolo"}])
def test_bad_defaults_are_refused(app_config, changes):
    with pytest.raises(ModelError):
        ModelDefaults(app_config.model_defaults_path).update(changes)


def test_a_corrupt_file_is_ignored_at_launch_but_never_overwritten(app_config):
    store = ModelDefaults(app_config.model_defaults_path)
    store.path.parent.mkdir(parents=True, exist_ok=True)
    store.path.write_text("not json", encoding="utf-8")
    assert store.load() == {}
    with pytest.raises(ModelError):
        store.update({"claude": "opus"})
    assert store.path.read_text(encoding="utf-8") == "not json"


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("claude --resume abc", "claude --model m --resume abc"),
        (
            "claude-profile run --profile w --resume abc",
            "claude-profile run --profile w --model m --resume abc",
        ),
        ("codex resume --model old abc", "codex resume --model m abc"),
        (
            "codex-profile run --profile w resume abc",
            "codex-profile run --profile w resume --model m abc",
        ),
        ("grok --resume abc", "grok --model m --resume abc"),
        ("cn --fork abc", "cn --model m --fork abc"),
        ("copilot --resume=abc", "copilot --model m --resume=abc"),
        ("agy --conversation abc", "agy --model m --conversation abc"),
        (
            "crew-chief code --model local --backend ollama -- --resume abc",
            "crew-chief code --model m --backend ollama -- --resume abc",
        ),
    ],
)
def test_the_model_goes_into_every_resume_command(command, expected):
    workspace = "/work/a && b"
    prefix = f"cd {shlex.quote(workspace)} && "
    assert with_model(prefix + command, workspace, "m") == prefix + expected
    assert with_model(command, "", "m") == expected
    assert with_model(command, "", "") == command


def test_a_model_name_with_spaces_stays_one_argument():
    command = with_model("agy --conversation abc", "", "Gemini Flash (High)")
    assert shlex.split(command)[2] == "Gemini Flash (High)"


def test_resume_precedence_and_local_backends(app_config):
    seed_claude(app_config.claude_root)
    session = _sessions(app_config)["claude"]
    defaults = {"claude": "opus"}
    assert resume_model(session, None, defaults) == "opus"
    assert resume_model(session, "haiku", defaults) == "haiku"
    assert resume_model(session, "native", defaults) == ""
    local = replace(session, metadata={"local_backend": {"model": "qwen"}})
    assert resume_model(local, None, defaults) == ""
    assert resume_model(local, "mistral", defaults) == "mistral"
    web = replace(session, provider="claude-web")
    assert resume_model(web, "haiku", defaults) == ""


def test_codex_default_replaces_the_recorded_model(app_config):
    seed_codex(app_config.codex_root)
    session = _sessions(app_config)["codex"]
    session = replace(session, metadata={**session.metadata, "resume_model": "recorded"})
    kept = _launch_command(session, codex_permission_preset="default")
    changed = _launch_command(session, codex_permission_preset="default", model="chosen")
    assert "--model recorded" in kept
    assert "--model chosen" in changed and "recorded" not in changed


def test_open_and_handoff_use_the_default_unless_a_model_is_typed(app_config):
    seed_claude(app_config.claude_root)
    seed_codex(app_config.codex_root)
    sessions = _sessions(app_config)
    service = SessionActionService(app_config)
    service.model_defaults.update({"claude": "opus"})
    codex_id = sessions["codex"].public_id

    assert "claude --model opus " in service.prepare_handoff(codex_id, "claude")[2]
    assert "claude --model haiku " in service.prepare_handoff(codex_id, "claude", "haiku")[2]
    assert "--model" not in service.prepare_handoff(codex_id, "claude", "native")[2]
    assert "copilot -i " in service.prepare_handoff(codex_id, "copilot")[2]
    assert "copilot --model m -i " in service.prepare_handoff(codex_id, "copilot", "m")[2]

    with mock.patch.object(service, "_launch_window") as launch:
        service.open_in_webterm(sessions["claude"].public_id)
        assert "--model opus --resume" in launch.call_args.args[1]
        service.open_in_webterm(sessions["claude"].public_id, model="haiku")
        assert "--model haiku --resume" in launch.call_args.args[1]
        with pytest.raises(SessionActionError):
            service.open_in_webterm(sessions["claude"].public_id, model="-x")
    with pytest.raises(SessionActionError):
        service.prepare_handoff(codex_id, "claude", "$(reboot)")


def test_suggestions_hold_defaults_aliases_and_seen_models(app_config):
    seed_codex(app_config.codex_root)
    session = _sessions(app_config)["codex"]
    seen = replace(session, metadata={"model": "gpt-seen"})
    sub = replace(session, metadata={"model": "gpt-sub", "is_subagent": True})
    found = model_suggestions((seen, sub), {"codex": "gpt-default"})
    assert found["codex"] == ("gpt-default", "gpt-seen")
    assert "opus" in found["claude"]


def test_models_page_saves_defaults_and_the_list_shows_them(app_config):
    seed_claude(app_config.claude_root)
    client = create_app(app_config).test_client()
    assert "Default models" in client.get("/models").get_data(as_text=True)
    with client.session_transaction() as flask_session:
        token = flask_session["csrf_token"]
    headers = {"Origin": "http://localhost"}
    client.get("/")
    saved = client.post(
        "/models",
        data={"claude": "opus", "csrf_token": token},
        headers=headers,
        follow_redirects=True,
    ).get_data(as_text=True)
    assert "Default models saved." in saved and 'value="opus"' in saved
    # The cached list page is rebuilt, and its copy command carries the default.
    page = client.get("/").get_data(as_text=True)
    assert "claude --model opus --resume" in page
    assert 'placeholder="opus"' in page and 'id="models-claude"' in page
    refused = client.post(
        "/models",
        data={"claude": "-bad", "csrf_token": token},
        headers=headers,
        follow_redirects=True,
    ).get_data(as_text=True)
    assert "Model names use" in refused
    assert ModelDefaults(app_config.model_defaults_path).get("claude") == "opus"


def test_fetch_model_save_returns_canonical_defaults(app_config):
    client = create_app(app_config).test_client()
    page = client.get("/models").get_data(as_text=True)
    with client.session_transaction() as flask_session:
        token = flask_session["csrf_token"]

    response = client.post(
        "/models",
        data={"claude": "opus", "csrf_token": token},
        headers={"Origin": "http://localhost", "X-Requested-With": "fetch"},
    )

    assert response.status_code == 200
    assert response.get_json() == {
        "ok": True,
        "message": "Default models saved.",
        "defaults": {"claude": "opus"},
    }
    assert "data-model-defaults" in page and "app.js" in page


def test_models_page_requires_the_csrf_token(app_config):
    client = create_app(app_config).test_client()
    response = client.post("/models", data={"claude": "opus"})
    assert response.status_code in (400, 403)
    assert ModelDefaults(app_config.model_defaults_path).load() == {}


def test_web_open_and_handoff_pass_the_typed_model(app_config):
    seed_codex(app_config.codex_root)
    config = replace(app_config, webterm_url="https://term.example/")
    client = create_app(config).test_client()
    session = _sessions(config)["codex"]
    detail = client.get(f"/sessions/{session.public_id}").get_data(as_text=True)
    assert detail.count('name="model"') == 2
    with client.session_transaction() as flask_session:
        token = flask_session["csrf_token"]
    result = SimpleNamespace(window_index=1)
    headers = {"Origin": "http://localhost"}
    with (
        mock.patch.object(SessionActionService, "open_in_webterm", return_value=result) as opened,
        mock.patch.object(
            SessionActionService, "handoff_in_webterm", return_value=result
        ) as handed,
    ):
        base = f"/sessions/{session.public_id}"
        client.post(f"{base}/open", data={"model": "m1", "csrf_token": token}, headers=headers)
        client.post(
            f"{base}/handoff",
            data={"target": "claude", "model": "m2", "csrf_token": token},
            headers=headers,
        )
    assert opened.call_args.kwargs["model"] == "m1"
    handed.assert_called_once_with(session.public_id, "claude", "m2")


def test_cli_sets_lists_and_overrides_models(app_config, monkeypatch, capsys):
    seed_codex(app_config.codex_root)
    session = _sessions(app_config)["codex"]
    monkeypatch.setattr(cli.AppConfig, "from_env", classmethod(lambda cls: app_config))
    assert cli.main(["models", "set", "claude", "opus"]) == 0
    assert cli.main(["models"]) == 0
    assert "opus" in capsys.readouterr().out
    assert cli.main(["handoff", session.public_id, "--to", "claude"]) == 0
    assert "claude --model opus " in capsys.readouterr().out
    assert cli.main(["handoff", session.public_id, "--to", "claude", "--model", "haiku"]) == 0
    assert "claude --model haiku " in capsys.readouterr().out
    assert cli.main(["models", "unset", "claude"]) == 0
    capsys.readouterr()
    assert cli.main(["models", "list", "--json"]) == 0
    assert capsys.readouterr().out.strip() == "{}"
    assert cli.main(["models", "set", "claude", "bad;name"]) == 1
