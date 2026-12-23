"""Flask web UI for session-control."""

from __future__ import annotations

import contextlib
import hmac
import ipaddress
import logging
import re
import secrets
import ssl
import threading
import time
from collections import Counter
from datetime import UTC, datetime
from http import HTTPStatus
from urllib.parse import urlparse

from flask import (
    Flask,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.serving import WSGIRequestHandler

from session_control.actions import SessionActionError, SessionActionService
from session_control.claude_status import ClaudeStatusPoller
from session_control.codex_permissions import (
    CODEX_PERMISSION_PRESET_CHOICES,
    normalize_codex_permission_preset,
)
from session_control.config import AppConfig
from session_control.connection_monitor import ConnectionMonitor, targets_from_config
from session_control.ecu_status import read_status as read_ecu_status
from session_control.federation import build_inventory, load_inventories, store_inventory
from session_control.handoff import handoff_targets_for
from session_control.markdown_safe import render_markdown
from session_control.memory import MemoryStore
from session_control.model_choice import (
    MODEL_PROVIDERS,
    ModelDefaults,
    ModelError,
    model_suggestions,
    resume_model,
    with_model,
)
from session_control.models import ScanReport, SessionRecord
from session_control.scanner import PROVIDERS, SessionScanner


def _portfolio_site():
    """Where the portfolio theme files come from (resolved per request, so a new link is seen)."""
    from pathlib import Path

    from session_control.portfolio import site

    here = Path(__file__).resolve()
    return site.resolve(here.parents[2], vendored=here.parent / "portfolio")


CLAUDE_TOKEN_FIELDS = (
    "input_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
    "output_tokens",
)

# The page is cached with this in place of the viewer's CSRF token (a visitor without a cookie gets
# a new token on every request, so the token cannot be part of the cache key).
_CSRF_PLACEHOLDER = "csrf-placeholder-7f3a9c1e5b"

logger = logging.getLogger(__name__)


def _update_rate(config: AppConfig) -> dict:
    """How old the index page's session list can be, in words and as the settings behind it."""
    ttl = config.scan_cache_ttl_seconds
    if ttl <= 0:
        summary = "sessions scanned on every load"
    else:
        # A report is reused inside the TTL even when stale serving is off.
        summary = f"sessions ≤ {max(ttl, config.scan_max_stale_seconds):g} s old"
        if config.scan_keepwarm_seconds > 0:
            summary += f" · rescanned every {config.scan_keepwarm_seconds:g} s"
    if config.render_cache_seconds > 0:
        summary += f" · page reused {config.render_cache_seconds:g} s"
    return {
        "summary": summary,
        "settings": {
            "SESSION_CONTROL_SCAN_CACHE_TTL": ttl,
            "SESSION_CONTROL_SCAN_MAX_STALE": config.scan_max_stale_seconds,
            "SESSION_CONTROL_SCAN_KEEPWARM": config.scan_keepwarm_seconds,
            "SESSION_CONTROL_RENDER_CACHE_TTL": config.render_cache_seconds,
        },
    }


class QuietRequestHandler(WSGIRequestHandler):
    """Leave successful requests out of the log unless the service runs at DEBUG.

    Pages here are polled, and one INFO line per request was most of the journal. Client and
    server errors are still logged.
    """

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        succeeded = str(code).isdigit() and int(code) < HTTPStatus.BAD_REQUEST
        if succeeded and not logging.getLogger().isEnabledFor(logging.DEBUG):
            return
        super().log_request(code, size)


def create_app(
    config: AppConfig | None = None,
    scanner: SessionScanner | None = None,
    actions: SessionActionService | None = None,
    claude_status_poller: ClaudeStatusPoller | None = None,
    connection_monitor: ConnectionMonitor | None = None,
    ecu_reader=None,
) -> Flask:
    app_config = config or AppConfig.from_env()
    app_scanner = scanner or SessionScanner(app_config)
    app_actions = actions or SessionActionService(app_config, app_scanner, background_condense=True)
    app_claude_status = claude_status_poller or _claude_status_poller(app_config)
    if app_claude_status:
        app_claude_status.start()
    app_conn_monitor = connection_monitor or _connection_monitor(app_config)
    if app_conn_monitor:
        app_conn_monitor.start()
    app_ecu_reader = ecu_reader or read_ecu_status
    app_memory = MemoryStore(app_config.resolved_memory_dir)
    app_models = ModelDefaults(app_config.model_defaults_path)
    app = Flask(__name__)
    app.secret_key = app_config.secret_key

    @app.before_request
    def _refuse_unexpected_host() -> None:
        """DNS-rebinding guard: only loopback, this site's registered name or a configured origin.

        Runs first and for every method. A page on an attacker's hostname that resolves to
        this machine sends that hostname as both Host and Origin, so the same-origin check below
        cannot tell it from a real request (and the CSRF token is fetchable once it is "same
        origin"). The Host header must itself be a name this service is reached by.
        """
        configured = [app_config.public_origin or "", *app_config.allowed_origins]
        extra = [urlparse(value).hostname or "" for value in configured if value]
        if not _portfolio_site().host_allowed(request.host, extra=extra):
            logger.warning("rejected request: unexpected Host %.80r", request.host)
            abort(HTTPStatus.FORBIDDEN, description="Unexpected Host header.")

    @app.before_request
    def _protect_state_changing_requests() -> None:
        if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
            return
        if request.path.startswith("/api/federation/v1/inventories/"):
            # The ingestion route has separate bearer-token authentication and
            # is normally reachable only through an mTLS Caddy route.
            return
        if (
            request.path == "/api/benchmark/session-mutation"
            and request.remote_addr
            and ipaddress.ip_address(request.remote_addr).is_loopback
            and hmac.compare_digest(
                request.headers.get("X-Tachometer-Safe-Mutation", ""), "synthetic-v1"
            )
        ):
            # This isolated nonce store cannot read or mutate a real session. Keep the
            # exemption both loopback-only and explicitly opted into by Tachometer.
            return
        source = _request_source(request)
        if source and not _same_origin(source, app_config, request):
            logger.warning("rejected %s %s: cross-origin", request.method, request.path)
            abort(HTTPStatus.FORBIDDEN, description="Cross-origin request blocked.")
        token = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
        if not token or token != session.get("csrf_token"):
            logger.warning(
                "rejected %s %s: missing or invalid CSRF token", request.method, request.path
            )
            abort(HTTPStatus.FORBIDDEN, description="Missing or invalid CSRF token.")

    @app.get("/_portfolio/<name>")
    def portfolio_asset(name: str):
        """The portfolio theme and top bar files, when no Caddy in front answers them."""
        from flask import Response, abort

        asset = _portfolio_site().asset(name)
        if asset is None:
            abort(404)
        return Response(asset[0], content_type=asset[1], headers={"Cache-Control": "no-cache"})

    render_cache: dict[tuple, tuple[float, str, ScanReport]] = {}
    render_lock = threading.Lock()

    @app.get("/")
    def index():
        selected_provider = request.args.get("provider", "").strip()
        selected_origin = request.args.get("origin", "").strip()
        query = request.args.get("q", "").strip()
        providers = (selected_provider,) if selected_provider in PROVIDERS else None
        report = app_scanner.scan(providers=providers, allow_stale=True)
        sessions = _filter_sessions(report.sessions, query, selected_origin)
        noted = app_memory.ids()
        counts = Counter(session.provider for session in report.sessions)
        claude_status = app_claude_status.snapshot() if app_claude_status else None
        csrf_token = _csrf_token()
        defaults = app_models.load()
        # Rendering the 160-row page is ~100 ms of template work, and the page only changes when
        # the scan, the notes, the Claude status or the viewer's token does, so reuse the last few
        # renders for a few seconds instead of redoing it for every load.
        render_key = (
            id(report),
            selected_provider,
            selected_origin,
            query,
            tuple(sorted(noted)),
            repr(claude_status),
            tuple(sorted(defaults.items())),
            request.host,
            request.script_root,
        )
        now = time.monotonic()
        with render_lock:
            hit = render_cache.get(render_key)
            if hit and now - hit[0] < app_config.render_cache_seconds and hit[2] is report:
                return hit[1].replace(_CSRF_PLACEHOLDER, csrf_token)
        # A filtered page still offers every provider as a handoff target.
        everything = app_scanner.scan(allow_stale=True) if providers else report
        html = render_template(
            "index.html",
            sessions=sessions,
            errors=report.errors,
            providers=PROVIDERS,
            counts=counts,
            selected_provider=selected_provider,
            selected_origin=selected_origin,
            query=query,
            memory_ids=noted,
            codex_usage=_codex_usage_summary(report.sessions),
            claude_usage=_claude_usage_summary(report.sessions),
            claude_status=claude_status,
            csrf_token=_CSRF_PLACEHOLDER,
            webterm_url=app_config.webterm_url,
            codex_permission_presets=CODEX_PERMISSION_PRESET_CHOICES,
            codex_permission_default=app_config.codex_permission_preset,
            model_defaults=defaults,
            model_suggestions=model_suggestions(everything.sessions, defaults),
        )
        with render_lock:
            if len(render_cache) >= 8:
                render_cache.pop(next(iter(render_cache)))
            render_cache[render_key] = (now, html, report)
        return html.replace(_CSRF_PLACEHOLDER, csrf_token)

    @app.get("/sessions/<public_id>")
    def detail(public_id: str):
        report = app_scanner.scan()
        session_record = _find_session(report.sessions, public_id)
        if not session_record:
            abort(HTTPStatus.NOT_FOUND)
        defaults = app_models.load()
        return render_template(
            "detail.html",
            model_defaults=defaults,
            model_suggestions=model_suggestions(report.sessions, defaults),
            session=session_record,
            csrf_token=_csrf_token(),
            webterm_url=app_config.webterm_url,
            codex_permission_presets=CODEX_PERMISSION_PRESET_CHOICES,
            codex_permission_default=app_config.codex_permission_preset,
            handoff_targets=handoff_targets_for(session_record.provider),
            memory_entry_id=_memory_id(session_record, app_memory),
        )

    app.jinja_env.globals["handoff_targets_for"] = handoff_targets_for
    app.jinja_env.globals["model_providers"] = MODEL_PROVIDERS

    def _resume_command_with_default(item: SessionRecord, defaults: dict[str, str]) -> str:
        """The command shown and copied: what Open runs when no model is typed."""
        return with_model(item.resume_command, item.workspace, resume_model(item, "", defaults))

    app.jinja_env.globals["resume_command_for"] = _resume_command_with_default
    app.jinja_env.filters["markdown_safe"] = render_markdown

    @app.get("/models")
    def models():
        report = app_scanner.scan(allow_stale=True)
        defaults = app_models.load()
        return render_template(
            "models.html",
            model_defaults=defaults,
            model_suggestions=model_suggestions(report.sessions, defaults),
            csrf_token=_csrf_token(),
        )

    @app.post("/models")
    def save_models():
        changes = {
            provider: request.form[provider]
            for provider in MODEL_PROVIDERS
            if provider in request.form
        }
        try:
            app_models.update(changes)
        except ModelError as exc:
            if request.headers.get("X-Requested-With") == "fetch":
                return jsonify({"ok": False, "error": str(exc)}), HTTPStatus.BAD_REQUEST
            flash(str(exc), "error")
        else:
            if request.headers.get("X-Requested-With") == "fetch":
                return jsonify(
                    {
                        "ok": True,
                        "message": "Default models saved.",
                        "defaults": app_models.load(),
                    }
                )
            flash("Default models saved.", "success")
        return redirect(url_for("models"))

    @app.get("/api/sessions")
    def api_sessions():
        report = app_scanner.scan()
        return jsonify(report.to_dict())

    @app.get("/api/federation/v1/inventory")
    def federation_inventory():
        return jsonify(_local_inventory(app_scanner, app_config))

    @app.post("/api/federation/v1/inventories/<node_id>")
    def federation_ingest(node_id: str):
        if app_config.federation_store_dir is None:
            abort(HTTPStatus.NOT_FOUND)
        expected_token = app_config.federation_tokens.get(node_id.lower())
        supplied = request.headers.get("Authorization", "")
        if not expected_token or not supplied.startswith("Bearer "):
            abort(HTTPStatus.UNAUTHORIZED)
        if not hmac.compare_digest(supplied.removeprefix("Bearer "), expected_token):
            abort(HTTPStatus.UNAUTHORIZED)
        try:
            inventory = store_inventory(
                app_config.federation_store_dir,
                request.get_json(force=False, silent=False),
                expected_node_id=node_id,
            )
        except (OSError, ValueError):
            abort(HTTPStatus.BAD_REQUEST, description="Invalid federation inventory.")
        return (
            jsonify(
                {
                    "ok": True,
                    "node": inventory["node"],
                    "session_count": len(inventory["sessions"]),
                }
            ),
            HTTPStatus.CREATED,
        )

    @app.get("/federation")
    def federation():
        remote_inventories, inventory_errors = load_inventories(app_config.federation_store_dir)
        return render_template(
            "federation.html",
            local_inventory=_local_inventory(app_scanner, app_config),
            remote_inventories=remote_inventories,
            inventory_errors=inventory_errors,
        )

    @app.get("/api/claude/status")
    def api_claude_status():
        if not app_claude_status:
            return jsonify(
                {
                    "enabled": False,
                    "message": "Claude status polling is disabled.",
                }
            )
        return jsonify(
            {
                "enabled": True,
                "status": app_claude_status.snapshot(),
            }
        )

    @app.get("/api/update-rate")
    def api_update_rate():
        """The index page's effective update rate, for tachometer's latency page."""
        response = jsonify(_update_rate(app_config))
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/healthz")
    def healthz():
        return jsonify({"ok": True})

    @app.get("/connections")
    def connections():
        data = (
            app_conn_monitor.snapshot()
            if app_conn_monitor
            else {"targets": [], "events": [], "interval_seconds": 0}
        )
        return render_template(
            "connections.html",
            initial_data=data,
            monitor_enabled=app_conn_monitor is not None,
        )

    @app.get("/ecu")
    def ecu():
        document, error = app_ecu_reader()
        return render_template("ecu.html", document=document, error=error)

    @app.get("/api/ecu")
    def api_ecu():
        document, error = app_ecu_reader()
        if document is None:
            return jsonify({"error": error}), HTTPStatus.SERVICE_UNAVAILABLE
        return jsonify(document)

    @app.get("/memory")
    def memory():
        query = request.args.get("q", "").strip()
        if query:
            entries = [entry for _score, entry in app_memory.search(query, limit=100)]
        else:
            entries = app_memory.entries()
        return render_template("memory.html", entries=entries, query=query, snippet=_memory_snippet)

    @app.get("/memory/<entry_id>")
    def memory_entry(entry_id: str):
        entry = app_memory.get(entry_id)
        if entry is None:
            abort(HTTPStatus.NOT_FOUND)
        return render_template("memory_entry.html", entry=entry, csrf_token=_csrf_token())

    @app.post("/memory/<entry_id>/delete")
    def delete_memory_entry(entry_id: str):
        if app_memory.delete(entry_id):
            flash("Deleted the memory note.", "success")
        else:
            flash("Memory note not found.", "error")
        return redirect(url_for("memory"))

    @app.get("/api/memory")
    def api_memory():
        query = request.args.get("q", "").strip()
        if query:
            entries = [entry for _score, entry in app_memory.search(query, limit=100)]
        else:
            entries = app_memory.entries()
        return jsonify([entry.to_dict() for entry in entries])

    @app.post("/sessions/<public_id>/condense")
    def condense_session(public_id: str):
        try:
            entry = app_actions.condense(public_id)
        except SessionActionError as exc:
            flash(str(exc), "error")
            return redirect(request.referrer or url_for("index"))
        flash("Saved a memory note for this session.", "success")
        return redirect(url_for("memory_entry", entry_id=entry.entry_id))

    @app.get("/coverage")
    def coverage():
        return render_template("coverage.html", coverage=app_actions.digest_store.coverage())

    @app.get("/api/connections")
    def api_connections():
        if not app_conn_monitor:
            return jsonify({"enabled": False, "targets": [], "events": [], "interval_seconds": 0})
        return jsonify({"enabled": True, **app_conn_monitor.snapshot()})

    @app.post("/sessions/<public_id>/open")
    def open_session(public_id: str):
        if not app_config.webterm_url:
            flash("Web terminal URL is not configured (SESSION_CONTROL_WEBTERM_URL).", "error")
            return redirect(request.referrer or url_for("index"))
        posted_codex_permission_preset = request.form.get("codex_permission_preset")
        codex_permission_preset = (
            normalize_codex_permission_preset(posted_codex_permission_preset)
            if posted_codex_permission_preset is not None
            else app_config.codex_permission_preset
        )
        try:
            result = app_actions.open_in_webterm(
                public_id,
                codex_permission_preset=codex_permission_preset,
                model=request.form.get("model", ""),
            )
        except SessionActionError as exc:
            flash(str(exc), "error")
            return redirect(request.referrer or url_for("index"))
        return redirect(_term_url(app_config.webterm_url, getattr(result, "window_index", None)))

    @app.post("/sessions/<public_id>/handoff")
    def handoff_session(public_id: str):
        if not app_config.webterm_url:
            flash("Web terminal URL is not configured (SESSION_CONTROL_WEBTERM_URL).", "error")
            return redirect(request.referrer or url_for("index"))
        try:
            result = app_actions.handoff_in_webterm(
                public_id, request.form.get("target", ""), request.form.get("model", "")
            )
        except SessionActionError as exc:
            flash(str(exc), "error")
            return redirect(request.referrer or url_for("index"))
        return redirect(_term_url(app_config.webterm_url, getattr(result, "window_index", None)))

    @app.post("/sessions/bulk/open")
    def bulk_open_sessions():
        if not app_config.webterm_url:
            flash("Web terminal URL is not configured (SESSION_CONTROL_WEBTERM_URL).", "error")
            return redirect(request.referrer or url_for("index"))
        public_ids = _posted_session_ids()
        if not public_ids:
            flash("Select at least one session to open.", "error")
            return redirect(request.referrer or url_for("index"))
        posted_codex_permission_preset = request.form.get("codex_permission_preset")
        codex_permission_preset = (
            normalize_codex_permission_preset(posted_codex_permission_preset)
            if posted_codex_permission_preset is not None
            else app_config.codex_permission_preset
        )
        result = app_actions.open_many_in_webterm(
            public_ids,
            codex_permission_preset=codex_permission_preset,
        )
        if result.opened:
            flash(f"Opened {len(result.opened)} selected session(s).", "success")
        if request.headers.get("X-Requested-With") != "fetch":
            for error in result.errors:
                flash(error, "error")
        if result.opened:
            last_index = result.opened[-1].window_index if result.opened else None
            return redirect(_term_url(app_config.webterm_url, last_index))
        return redirect(request.referrer or url_for("index"))

    @app.post("/sessions/<public_id>/delete")
    def delete_session(public_id: str):
        try:
            result = app_actions.delete(public_id)
        except SessionActionError as exc:
            if request.headers.get("X-Requested-With") == "fetch":
                return jsonify({"ok": False, "error": str(exc)}), HTTPStatus.CONFLICT
            flash(str(exc), "error")
            return redirect(request.referrer or url_for("index"))
        message = (
            f"Deleted {result.moved_count} item(s) for {result.session.provider} session "
            f"{result.session.session_id}."
        )
        if request.headers.get("X-Requested-With") == "fetch":
            return jsonify({"ok": True, "deleted_ids": [public_id], "message": message})
        flash(message, "success")
        return redirect(url_for("index"))

    @app.post("/sessions/bulk/delete")
    def bulk_delete_sessions():
        public_ids = _posted_session_ids()
        if not public_ids:
            if request.headers.get("X-Requested-With") == "fetch":
                return (
                    jsonify({"ok": False, "error": "Select at least one session to delete."}),
                    HTTPStatus.BAD_REQUEST,
                )
            flash("Select at least one session to delete.", "error")
            return redirect(request.referrer or url_for("index"))
        result = app_actions.delete_many(public_ids)
        message = ""
        if result.deleted:
            moved_count = sum(getattr(item, "moved_count", 1) for item in result.deleted)
            message = (
                f"Deleted {len(result.deleted)} selected session(s), moving "
                f"{moved_count} item(s) to trash."
            )
            if request.headers.get("X-Requested-With") != "fetch":
                flash(message, "success")
        if request.headers.get("X-Requested-With") == "fetch":
            deleted_ids = [
                getattr(getattr(item, "session", None), "public_id", None) or public_ids[index]
                for index, item in enumerate(result.deleted)
            ]
            return jsonify(
                {
                    "ok": not result.errors,
                    "deleted_ids": deleted_ids,
                    "message": message,
                    "errors": list(result.errors),
                }
            )
        for error in result.errors:
            flash(error, "error")
        return redirect(url_for("index"))

    @app.post("/api/benchmark/session-mutation")
    def benchmark_session_mutation():
        """Safe synthetic canonical-state target for Tachometer; never touches sessions."""
        payload = request.get_json(silent=True) or {}
        nonce = str(payload.get("nonce") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", nonce):
            return jsonify({"ok": False, "error": "valid nonce required"}), HTTPStatus.BAD_REQUEST
        state = app.config.setdefault("SESSION_MUTATION_BENCHMARK_STATE", {})
        state[nonce] = {"public_id": nonce, "deleted": True}
        while len(state) > 100:
            state.pop(next(iter(state)))
        return jsonify({"ok": True, "session": state[nonce]}), HTTPStatus.ACCEPTED

    @app.get("/api/benchmark/session-mutation/<nonce>")
    def benchmark_session_mutation_state(nonce: str):
        item = app.config.setdefault("SESSION_MUTATION_BENCHMARK_STATE", {}).get(nonce)
        if item is None:
            return jsonify({"ok": False, "error": "nonce not found"}), HTTPStatus.NOT_FOUND
        return jsonify({"ok": True, "session": item})

    @app.template_filter("datetime")
    def _datetime_filter(value: str) -> str:
        if not value:
            return "unknown"
        parsed = _parse_datetime(value)
        if not parsed:
            return value
        try:
            return parsed.astimezone().strftime("%Y-%m-%d %H:%M")
        except (OverflowError, OSError, ValueError):
            return value

    @app.template_filter("age")
    def _age_filter(value: str) -> str:
        parsed = _parse_datetime(value)
        if not parsed:
            return "unknown"
        try:
            delta = datetime.now(UTC) - parsed.astimezone(UTC)
        except (OverflowError, OSError, ValueError):
            return "unknown"
        days = delta.days
        if days >= 365:
            return f"{days // 365}y"
        if days >= 30:
            return f"{days // 30}mo"
        if days >= 1:
            return f"{days}d"
        hours = max(0, delta.seconds // 3600)
        if hours:
            return f"{hours}h"
        return "now"

    @app.template_filter("bytes")
    def _bytes_filter(value: int) -> str:
        amount = float(value or 0)
        for unit in ("B", "KB", "MB", "GB"):
            if amount < 1024 or unit == "GB":
                return f"{amount:.1f} {unit}" if unit != "B" else f"{int(amount)} B"
            amount /= 1024
        return f"{amount:.1f} GB"

    @app.template_filter("integer")
    def _integer_filter(value: int | None) -> str:
        if value is None:
            return "unknown"
        return f"{int(value):,}"

    @app.template_filter("token_total")
    def _token_total_filter(value: object) -> str:
        if not isinstance(value, dict):
            return ""
        total = 0
        for field in CLAUDE_TOKEN_FIELDS:
            with contextlib.suppress(TypeError, ValueError):
                total += int(value.get(field) or 0)
        return f"{total:,}" if total else ""

    @app.template_filter("percent")
    def _percent_filter(value: float | None) -> str:
        if value is None:
            return "unknown"
        return f"{float(value):.0f}%"

    return app


def _memory_id(session: SessionRecord, store: MemoryStore) -> str | None:
    entry_id = f"{session.provider}-{session.public_id}"
    return entry_id if entry_id in store.ids() else None


def _memory_snippet(entry) -> str:
    """First line of a note's summary, for list rows."""
    _head, _sep, rest = entry.body.partition("## Summary")
    text = " ".join((rest or entry.body).split())
    return text[:220] + (" …" if len(text) > 220 else "")


def _local_inventory(scanner: SessionScanner, config: AppConfig) -> dict:
    return build_inventory(
        scanner.scan(),
        node_id=config.federation_node_id,
        node_label=config.federation_node_label,
    )


def _filter_sessions(
    sessions: tuple[SessionRecord, ...], query: str, origin: str = ""
) -> list[SessionRecord]:
    needle = query.lower()
    return [
        item
        for item in sessions
        if (
            origin not in {"subagent", "short_subagent", "other"}
            or (origin == "subagent" and item.is_subagent)
            or (origin == "short_subagent" and item.is_short_subagent)
            or (origin == "other" and not item.is_subagent)
        )
        and (
            not needle
            or needle in item.title.lower()
            or needle in item.workspace.lower()
            or needle in item.preview.lower()
            or needle in item.session_id.lower()
        )
    ]


def _find_session(sessions: tuple[SessionRecord, ...], public_id: str) -> SessionRecord | None:
    return next((item for item in sessions if item.public_id == public_id), None)


def _posted_session_ids() -> tuple[str, ...]:
    return tuple(dict.fromkeys(value for value in request.form.getlist("session_id") if value))


def _connection_monitor(config: AppConfig) -> ConnectionMonitor | None:
    targets = targets_from_config(config)
    if not targets:
        return None
    ssl_context = _webterm_monitor_ssl_context(config)
    return ConnectionMonitor(
        targets,
        interval_seconds=config.monitor_interval_seconds,
        webterm_url=config.webterm_url,
        webterm_ssl_context=ssl_context,
    )


def _webterm_monitor_ssl_context(config: AppConfig) -> ssl.SSLContext | None:
    cert_path = config.monitor_webterm_client_cert
    key_path = config.monitor_webterm_client_key
    ca_path = config.monitor_webterm_ca_cert

    if (cert_path is None) != (key_path is None):
        raise ValueError(
            "SESSION_CONTROL_MONITOR_WEBTERM_CLIENT_CERT and "
            "SESSION_CONTROL_MONITOR_WEBTERM_CLIENT_KEY must be set together."
        )
    if cert_path is None and ca_path is None:
        return None
    if not config.webterm_url or urlparse(config.webterm_url).scheme.lower() != "https":
        raise ValueError(
            "SESSION_CONTROL_MONITOR_WEBTERM_* TLS settings require an HTTPS "
            "SESSION_CONTROL_WEBTERM_URL."
        )

    context = ssl.create_default_context()
    if ca_path is not None:
        context.load_verify_locations(cafile=str(ca_path))
        # The wiring-harness CA is an existing CA:TRUE root without keyUsage;
        # Python's strict X.509 mode rejects it. Keep chain and hostname checks.
        context.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)
    if cert_path is not None and key_path is not None:
        context.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
    return context


def _claude_status_poller(config: AppConfig) -> ClaudeStatusPoller | None:
    if not config.claude_status_poll_enabled:
        return None
    return ClaudeStatusPoller(
        command=config.claude_status_command,
        interval_seconds=config.claude_status_poll_interval_seconds,
        timeout_seconds=config.claude_status_timeout_seconds,
    )


def _codex_usage_summary(sessions: tuple[SessionRecord, ...]) -> dict | None:
    latest: tuple[datetime, dict] | None = None
    for session_record in sessions:
        if session_record.provider != "codex":
            continue
        usage = session_record.metadata.get("token_usage")
        if not isinstance(usage, dict):
            continue
        parsed = _parse_datetime(str(usage.get("updated_at") or session_record.updated_at))
        if not parsed:
            continue
        rate_limits = session_record.metadata.get("rate_limits")
        summary = {
            "updated_at": usage.get("updated_at") or session_record.updated_at,
            "last_total_tokens": _nested_int(usage, "last", "total_tokens"),
            "session_total_tokens": _nested_int(usage, "total", "total_tokens"),
            "context_window": usage.get("model_context_window"),
            "plan_type": rate_limits.get("plan_type") if isinstance(rate_limits, dict) else "",
            "primary_used_percent": _nested_value(rate_limits, "primary", "used_percent"),
            "primary_resets_at": _nested_value(rate_limits, "primary", "resets_at"),
            "secondary_used_percent": _nested_value(rate_limits, "secondary", "used_percent"),
            "secondary_resets_at": _nested_value(rate_limits, "secondary", "resets_at"),
        }
        if latest is None or parsed > latest[0]:
            latest = (parsed, summary)
    return latest[1] if latest else None


def _claude_usage_summary(sessions: tuple[SessionRecord, ...]) -> dict | None:
    latest: tuple[datetime, dict] | None = None
    for session_record in sessions:
        if session_record.provider != "claude":
            continue
        usage = session_record.metadata.get("token_usage")
        if not isinstance(usage, dict):
            continue
        parsed = _parse_datetime(str(usage.get("updated_at") or session_record.updated_at))
        if not parsed:
            continue
        summary = {
            "updated_at": usage.get("updated_at") or session_record.updated_at,
            "last_total_tokens": _token_total(usage.get("last")),
            "session_total_tokens": _token_total(usage.get("total")),
            "input_tokens": _nested_int(usage, "total", "input_tokens"),
            "cache_creation_input_tokens": _nested_int(
                usage, "total", "cache_creation_input_tokens"
            ),
            "cache_read_input_tokens": _nested_int(usage, "total", "cache_read_input_tokens"),
            "output_tokens": _nested_int(usage, "total", "output_tokens"),
            "model": usage.get("model") or session_record.metadata.get("model") or "",
            "service_tier": usage.get("service_tier") or "",
            "speed": usage.get("speed") or "",
            "limits_note": usage.get("limits_note") or "Claude limits are not recorded locally.",
        }
        if latest is None or parsed > latest[0]:
            latest = (parsed, summary)
    return latest[1] if latest else None


def _token_total(value: object) -> int | None:
    if not isinstance(value, dict):
        return None
    total = 0
    found = False
    for field in CLAUDE_TOKEN_FIELDS:
        amount = value.get(field)
        if amount is None:
            continue
        try:
            total += int(amount)
        except (TypeError, ValueError):
            continue
        found = True
    return total if found else None


def _nested_int(value: object, first: str, second: str) -> int | None:
    nested = _nested_value(value, first, second)
    if nested is None:
        return None
    try:
        return int(nested)
    except (TypeError, ValueError):
        return None


def _nested_value(value: object, first: str, second: str) -> object | None:
    if not isinstance(value, dict):
        return None
    nested = value.get(first)
    if not isinstance(nested, dict):
        return None
    return nested.get(second)


def _csrf_token() -> str:
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return str(token)


def _same_origin(origin_or_referrer: str, config: AppConfig, flask_request) -> bool:
    source = _normalize_origin(origin_or_referrer)
    if not source:
        return False
    allowed = {
        origin
        for origin in (
            _normalize_origin(flask_request.host_url),
            _normalize_origin(config.public_origin or ""),
            *(_normalize_origin(value) for value in config.allowed_origins),
        )
        if origin
    }
    forwarded_host = flask_request.headers.get("X-Forwarded-Host", "").split(",", 1)[0].strip()
    forwarded_proto = flask_request.headers.get("X-Forwarded-Proto", "").split(",", 1)[0].strip()
    if forwarded_host:
        forwarded_scheme = forwarded_proto or flask_request.scheme
        allowed.add(_normalize_origin(f"{forwarded_scheme}://{forwarded_host}"))
    allowed.update(_loopback_alias_origins(flask_request))
    return source in allowed


def _request_source(flask_request) -> str:
    origin = str(flask_request.headers.get("Origin") or "").strip()
    if origin and origin.lower() != "null":
        return origin
    return str(flask_request.headers.get("Referer") or "").strip()


def _loopback_alias_origins(flask_request) -> set[str]:
    parsed = urlparse(flask_request.host_url)
    scheme = parsed.scheme.lower()
    host = parsed.hostname or ""
    port = parsed.port
    if not _is_loopback_host(host):
        return set()
    suffix = f":{port}" if port else ""
    return {
        _normalize_origin(f"{scheme}://127.0.0.1{suffix}"),
        _normalize_origin(f"{scheme}://localhost{suffix}"),
        _normalize_origin(f"{scheme}://[::1]{suffix}"),
    }


def _is_loopback_host(host: str) -> bool:
    candidate = host.strip().strip("[]")
    if candidate.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(candidate).is_loopback
    except ValueError:
        return False


def _term_url(webterm_url: str, window_index: int | None = None) -> str:
    base = webterm_url.rstrip("/") + "/term"
    if window_index is not None:
        return f"{base}?window={window_index}"
    return base


def _normalize_origin(value: str) -> str:
    parsed = urlparse(value)
    if not parsed.scheme or not parsed.netloc:
        return ""
    scheme = parsed.scheme.lower()
    hostname = (parsed.hostname or "").lower()
    if not hostname:
        return ""
    port = parsed.port
    default_port = 443 if scheme == "https" else 80 if scheme == "http" else None
    if port and port != default_port:
        return f"{scheme}://{hostname}:{port}"
    return f"{scheme}://{hostname}"


def _parse_datetime(value: str) -> datetime | None:
    if not value:
        return None
    candidate = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed
