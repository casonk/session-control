from __future__ import annotations

from dataclasses import replace

from werkzeug.datastructures import MultiDict

from session_control.scanner import SessionScanner
from session_control.web import create_app
from tests.helpers import seed_claude, seed_codex, seed_continue, write_json


class StaticClaudeStatus:
    def __init__(self, status):
        self.status = status
        self.started = False

    def start(self):
        self.started = True

    def snapshot(self):
        return self.status


class CapturingActions:
    def __init__(self):
        self.calls = []
        self.deleted = []

    def open_in_webterm(self, public_id, *, codex_permission_preset=None, model=None):
        self.calls.append((public_id, codex_permission_preset))
        return type("OpenResult", (), {"window_index": None})()

    def open_many_in_webterm(self, public_ids, *, codex_permission_preset=None):
        self.calls.append((public_ids, codex_permission_preset))
        items = tuple(type("OpenResult", (), {"window_index": None})() for _ in public_ids)
        return type("BulkOpen", (), {"opened": items, "errors": ()})()

    def delete_many(self, public_ids):
        self.deleted.append(public_ids)
        return type("BulkDelete", (), {"deleted": tuple(public_ids), "errors": ()})()


def _csrf(client):
    response = client.get("/")
    assert response.status_code == 200
    with client.session_transaction() as session:
        return session["csrf_token"]


def test_index_renders_sessions_and_resume_command(app_config):
    seed_continue(app_config.continue_root)
    app = create_app(app_config)

    response = app.test_client().get("/")
    text = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "Continue repo summary" in text
    assert "cn --fork 9f4b464d-495f-432d-8d16-31aa4e7ac7ea" in text


def test_subagent_badge_and_origin_filter(app_config):
    seed_codex(app_config.codex_root, source={"subAgent": {"thread_spawn": {}}})
    seed_claude(app_config.claude_root)
    client = create_app(app_config).test_client()

    all_sessions = client.get("/").get_data(as_text=True)
    subagents = client.get("/?origin=subagent").get_data(as_text=True)
    short_subagents = client.get("/?origin=short_subagent").get_data(as_text=True)
    others = client.get("/?origin=other").get_data(as_text=True)
    combined = client.get("/?provider=codex&origin=subagent&q=downloader").get_data(as_text=True)

    assert 'class="status subagent">subagent</span>' in all_sessions
    assert "Fix statement downloader" in subagents
    assert 'class="status short-subagent">short: review cleanup</span>' in short_subagents
    assert "Fix statement downloader" in short_subagents
    assert "Create the local LLM service" not in short_subagents
    assert "Create the local LLM service" not in subagents
    assert "Create the local LLM service" in others
    assert "Fix statement downloader" not in others
    assert "Fix statement downloader" in combined
    assert 'value="subagent" selected' in subagents


def test_index_renders_provider_schema_drift_errors(app_config):
    sessions_root = app_config.continue_root / "sessions"
    write_json(sessions_root / "sessions.json", {"schema": "v2"})

    response = create_app(app_config).test_client().get("/")
    text = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "continue: Unsupported Continue session index schema" in text


def test_index_renders_codex_usage_summary(app_config):
    seed_codex(app_config.codex_root, token_count=True)
    app = create_app(app_config)

    response = app.test_client().get("/")
    text = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "Codex last turn" in text
    assert "24,000 / 258,400" in text
    assert "125,000" in text
    assert "33%" in text
    assert "17%" in text


def test_index_renders_codex_permission_controls(app_config):
    seed_codex(
        app_config.codex_root,
        approval_policy="on-request",
        sandbox_mode="workspace-write",
    )
    app = create_app(app_config)

    response = app.test_client().get("/")
    text = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "permissions: workspace-write / on-request" in text
    assert "Launch permissions" in text
    assert "Use Codex config" in text
    assert "Full auto" in text


def test_index_renders_bulk_selection_controls(app_config):
    seed_continue(app_config.continue_root)
    app = create_app(app_config)

    response = app.test_client().get("/")
    text = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "Select all visible" in text
    assert "Open selected" in text
    assert "Delete selected" in text
    assert "data-session-select" in text


def test_open_route_passes_codex_permission_preset(app_config):
    config = replace(app_config, webterm_url="https://webterm.example.local")
    seed_codex(config.codex_root)
    session = SessionScanner(config).scan(providers=("codex",)).sessions[0]
    actions = CapturingActions()
    app = create_app(config, actions=actions)
    client = app.test_client()
    token = _csrf(client)

    response = client.post(
        f"/sessions/{session.public_id}/open",
        data={"csrf_token": token, "codex_permission_preset": "full-auto"},
        headers={"Origin": "http://localhost"},
    )

    assert response.status_code == 302
    assert response.headers["Location"] == "https://webterm.example.local/term"
    assert actions.calls == [(session.public_id, "full-auto")]


def test_bulk_open_route_passes_selected_sessions(app_config):
    config = replace(app_config, webterm_url="https://webterm.example.local")
    seed_continue(config.continue_root)
    seed_codex(config.codex_root)
    sessions = SessionScanner(config).scan().sessions
    selected = tuple(session.public_id for session in sessions[:2])
    actions = CapturingActions()
    app = create_app(config, actions=actions)
    client = app.test_client()
    token = _csrf(client)

    response = client.post(
        "/sessions/bulk/open",
        data=MultiDict(
            [
                ("csrf_token", token),
                ("session_id", selected[0]),
                ("session_id", selected[1]),
                ("codex_permission_preset", "full-auto"),
            ]
        ),
        headers={"Origin": "http://localhost"},
    )

    assert response.status_code == 302
    assert response.headers["Location"] == "https://webterm.example.local/term"
    assert actions.calls == [(selected, "full-auto")]


def test_index_renders_claude_usage_summary_without_limits(app_config):
    seed_claude(app_config.claude_root, token_count=True)
    claude_status = StaticClaudeStatus(
        {
            "ok": True,
            "subscription_type": "pro",
            "limits_available": False,
            "message": "Claude CLI auth status does not expose usage or limit windows.",
        }
    )
    app = create_app(app_config, claude_status_poller=claude_status)

    response = app.test_client().get("/")
    text = response.get_data(as_text=True)

    assert response.status_code == 200
    assert claude_status.started is True
    assert "Claude last turn" in text
    assert "346" in text
    assert "claude-sonnet-4-6" in text
    assert "200 read" in text
    assert "100 created" in text
    assert "Claude limits" in text
    assert "not exposed" in text
    assert "pro" in text


def test_delete_route_requires_csrf(app_config):
    seed_continue(app_config.continue_root)
    app = create_app(app_config)
    session = SessionScanner(app_config).scan(providers=("continue",)).sessions[0]

    response = app.test_client().post(f"/sessions/{session.public_id}/delete")

    assert response.status_code == 403


def test_delete_route_removes_session(app_config):
    seed_continue(app_config.continue_root)
    app = create_app(app_config)
    client = app.test_client()
    token = _csrf(client)
    session = SessionScanner(app_config).scan(providers=("continue",)).sessions[0]

    response = client.post(
        f"/sessions/{session.public_id}/delete",
        data={"csrf_token": token},
        headers={"Origin": "http://localhost"},
    )

    assert response.status_code == 302
    assert not SessionScanner(app_config).scan(providers=("continue",)).sessions


def test_fetch_delete_returns_canonical_deleted_id_without_redirect(app_config):
    seed_continue(app_config.continue_root)
    app = create_app(app_config)
    client = app.test_client()
    token = _csrf(client)
    session = SessionScanner(app_config).scan(providers=("continue",)).sessions[0]

    response = client.post(
        f"/sessions/{session.public_id}/delete",
        data={"csrf_token": token},
        headers={"Origin": "http://localhost", "X-Requested-With": "fetch"},
    )

    assert response.status_code == 200
    assert response.get_json()["deleted_ids"] == [session.public_id]
    assert not SessionScanner(app_config).scan(providers=("continue",)).sessions


def test_delete_redirect_does_not_show_cached_session(app_config):
    seed_continue(app_config.continue_root)
    app = create_app(app_config)
    client = app.test_client()
    token = _csrf(client)
    session = SessionScanner(app_config).scan(providers=("continue",)).sessions[0]
    assert session.public_id in client.get("/").get_data(as_text=True)

    response = client.post(
        f"/sessions/{session.public_id}/delete",
        data={"csrf_token": token},
        headers={"Origin": "http://localhost"},
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert session.public_id not in response.get_data(as_text=True)


def test_bulk_delete_route_removes_selected_sessions(app_config):
    seed_continue(app_config.continue_root)
    seed_codex(app_config.codex_root)
    selected = tuple(session.public_id for session in SessionScanner(app_config).scan().sessions)
    app = create_app(app_config)
    client = app.test_client()
    token = _csrf(client)

    response = client.post(
        "/sessions/bulk/delete",
        data=MultiDict(
            [
                ("csrf_token", token),
                ("session_id", selected[0]),
                ("session_id", selected[1]),
            ]
        ),
        headers={"Origin": "http://localhost"},
    )

    assert response.status_code == 302
    assert SessionScanner(app_config).scan().sessions == ()


def test_index_marks_delete_forms_for_in_place_reconciliation(app_config):
    seed_continue(app_config.continue_root)
    body = create_app(app_config).test_client().get("/").get_data(as_text=True)

    assert "data-session-id=" in body
    assert "data-session-delete" in body
    assert "data-visible-count" in body


def test_session_mutation_benchmark_is_isolated_and_nonce_visible(app_config):
    client = create_app(app_config).test_client()
    nonce = "session-benchmark-12345678"
    headers = {"X-Tachometer-Safe-Mutation": "synthetic-v1"}

    response = client.post(
        "/api/benchmark/session-mutation", json={"nonce": nonce}, headers=headers
    )

    assert response.status_code == 202
    assert response.get_json()["session"] == {"public_id": nonce, "deleted": True}
    visible = client.get(f"/api/benchmark/session-mutation/{nonce}")
    assert visible.status_code == 200
    assert visible.get_json()["session"]["public_id"] == nonce


def test_session_mutation_benchmark_requires_explicit_safe_header(app_config):
    client = create_app(app_config).test_client()

    response = client.post(
        "/api/benchmark/session-mutation", json={"nonce": "session-benchmark-12345678"}
    )

    assert response.status_code == 403


ECU_DOCUMENT = {
    "lease": {
        "command": "serve model",
        "priority": "interactive",
        "mode": "shared",
        "gpu_mib": 9000,
        "pid": 7,
    },
    "gpu": {"total_mib": 24576, "used_mib": 500, "free_mib": 24076, "processes": []},
    "jobs": [
        {
            "unit": "nightly.service",
            "class": "heavy",
            "verdict": "defer",
            "running": False,
            "deferrals": 1,
            "reason": "an ecu lease is active",
        }
    ],
}


def test_ecu_page_and_api_show_the_lease(app_config):
    client = create_app(app_config, ecu_reader=lambda: (ECU_DOCUMENT, "")).test_client()
    body = client.get("/ecu").get_data(as_text=True)
    assert "serve model" in body
    assert "priority interactive" in body
    assert "an ecu lease is active" in body
    assert client.get("/api/ecu").get_json() == ECU_DOCUMENT


def test_ecu_page_explains_when_unavailable(app_config):
    client = create_app(app_config, ecu_reader=lambda: (None, "no ecu here")).test_client()
    response = client.get("/ecu")
    assert response.status_code == 200
    assert "no ecu here" in response.get_data(as_text=True)
    unavailable = client.get("/api/ecu")
    assert unavailable.status_code == 503
    assert unavailable.get_json() == {"error": "no ecu here"}


def test_index_reuses_a_render_until_the_scan_or_viewer_changes(app_config, monkeypatch):
    from session_control import web as web_module
    from session_control.models import ScanReport
    from session_control.web import create_app

    class FixedScanner:
        def __init__(self):
            self.report = ScanReport(sessions=())

        def scan(self, providers=None, *, allow_stale=False):
            return self.report

    scanner = FixedScanner()
    renders = []
    real = web_module.render_template
    monkeypatch.setattr(
        web_module, "render_template", lambda *a, **k: renders.append(1) or real(*a, **k)
    )
    client = create_app(app_config, scanner=scanner).test_client()

    first = client.get("/")
    second = client.get("/")
    assert first.status_code == 200 and first.data == second.data and len(renders) == 1

    assert client.get("/?q=other").status_code == 200  # another query is another page
    assert len(renders) == 2

    scanner.report = ScanReport(sessions=())  # a new scan result invalidates the render
    client.get("/")
    assert len(renders) == 3


def test_cached_index_still_carries_each_viewers_own_csrf_token(app_config):
    from session_control.models import ScanReport
    from session_control.web import create_app

    class FixedScanner:
        report = ScanReport(sessions=())

        def scan(self, providers=None, *, allow_stale=False):
            return self.report

    app = create_app(app_config, scanner=FixedScanner())
    first = app.test_client()  # separate clients have separate cookies, as curl would
    second = app.test_client()
    page_one = first.get("/").get_data(as_text=True)
    page_two = second.get("/").get_data(as_text=True)  # served from the cache
    with first.session_transaction() as one, second.session_transaction() as two:
        token_one, token_two = one["csrf_token"], two["csrf_token"]
    assert token_one != token_two
    assert token_one in page_one and token_two in page_two
    assert token_one not in page_two and "csrf-placeholder" not in page_two


def test_render_cache_seconds_zero_renders_every_load(app_config, monkeypatch):
    from dataclasses import replace

    from session_control import web as web_module
    from session_control.models import ScanReport
    from session_control.web import create_app

    class FixedScanner:
        report = ScanReport(sessions=())

        def scan(self, providers=None, *, allow_stale=False):
            return self.report

    renders = []
    real = web_module.render_template
    monkeypatch.setattr(
        web_module, "render_template", lambda *a, **k: renders.append(1) or real(*a, **k)
    )
    client = create_app(
        replace(app_config, render_cache_seconds=0.0), scanner=FixedScanner()
    ).test_client()
    client.get("/")
    client.get("/")
    assert len(renders) == 2


def test_update_rate_reports_the_values_in_effect(app_config):
    def rate(**changes):
        client = create_app(replace(app_config, **changes)).test_client()
        response = client.get("/api/update-rate")
        assert response.headers["Cache-Control"] == "no-store"
        return response.get_json()

    defaults = rate(
        scan_cache_ttl_seconds=5.0,
        scan_max_stale_seconds=60.0,
        scan_keepwarm_seconds=30.0,
        render_cache_seconds=10.0,
    )
    assert defaults["summary"] == "sessions ≤ 60 s old · rescanned every 30 s · page reused 10 s"
    assert defaults["settings"]["SESSION_CONTROL_SCAN_MAX_STALE"] == 60.0
    # Turning stale serving off still leaves the scan cache TTL.
    strict = rate(
        scan_cache_ttl_seconds=5.0,
        scan_max_stale_seconds=0.0,
        scan_keepwarm_seconds=0.0,
        render_cache_seconds=0.0,
    )
    assert strict["summary"] == "sessions ≤ 5 s old"
    assert rate(scan_cache_ttl_seconds=0.0, render_cache_seconds=0.0)["summary"] == (
        "sessions scanned on every load"
    )


def test_ecu_page_lists_submitted_jobs(app_config):
    job = {"id": "j1", "status": "queued", "priority": "batch", "command": ["make", "bench"]}
    client = create_app(app_config, ecu_reader=lambda: ({"submitted": [job]}, "")).test_client()
    body = client.get("/ecu").get_data(as_text=True)
    assert "make bench" in body
    empty = create_app(app_config, ecu_reader=lambda: ({}, "")).test_client()
    assert "No submitted jobs" in empty.get("/ecu").get_data(as_text=True)
