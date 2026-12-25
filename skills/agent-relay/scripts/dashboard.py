"""Local terminal, offline HTML and live browser views of foreground jobs."""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from datetime import datetime, timezone
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import secrets
import sys
import threading
from typing import Any
from urllib.parse import parse_qs, urlsplit

import orchestrator_settings
from dashboard_commands import CommandPanel, JOB_ACTIONS
from dashboard_data import (WORKFLOW_ID_FIELDS, fields, host_trace, job_details, job_handoff, job_trace, records,
                            upstream_checks, workflow_budget_fields)
import guide_page
from attention import attention_by_job
from host_session import host_chat_key
from job_state import ACTIVE, STEP_DECISIONS, control, load_job
from performance import recent_jobs
from usage_stats import FILTERS, usage_report
from chat_usage import read_chats

# How often the dashboard looks if a quota check is due. The interval itself is a setting.
QUOTA_TIMER_SECONDS = 15

JOB_EXTRAS = {"trace": job_trace, "handoff": job_handoff, "host-trace": host_trace}


def snapshot(limit: int, cooldowns: dict[str, dict[str, Any]], *, live: bool = False,
             selected: str | None = None) -> dict[str, Any]:
    skipped_records: list[str] = []
    jobs = recent_jobs(skipped_records=skipped_records)
    if live:
        jobs.sort(key=lambda job: job["status"] not in ACTIVE)
    counts: Counter[str] = Counter()
    providers: Counter[str] = Counter()
    rows = []
    now = datetime.now(timezone.utc)
    for job in jobs:
        state = job["status"]
        group = ("Active" if state in ACTIVE else "For review" if state == "awaiting_acceptance"
                 else "Accepted" if state == "completed" else "Stopped")
        counts[group] += 1
        provider = job.get("provider")
        providers[provider if isinstance(provider, str) and provider else "pending"] += 1
        attempts = job.get("attempts")
        rows.append((job["job_id"], cell(job.get("task")), cell(job.get("model")),
                     cell(job.get("effort")), cell(state),
                     str(len(attempts)) if isinstance(attempts, list) else "—",
                     elapsed(job, now), cell(job.get("stop_reason"))))
    stamp = now.strftime("%Y-%m-%d %H:%M:%S UTC" if live else "%Y-%m-%d %H:%M UTC")
    view = {"stamp": stamp, "total": len(jobs),
            "counts": {name: counts[name] for name in ("Active", "For review", "Accepted", "Stopped")},
            "providers": dict(providers), "cooldowns": sorted(cooldowns), "rows": rows[:limit],
            "skipped_records": skipped_records}
    if live:
        view["page_size"] = limit
        attention = attention_by_job(jobs, now)
        view["history"] = [
            {"id": row[0], "task": row[1], "model": row[2], "effort": row[3], "status": row[4],
             "attempts": row[5], "elapsed": row[6], "reason": row[7], "provider": job.get("provider"),
             "started_at": job["started_at"], "active": job["status"] in ACTIVE,
             "host_provider": job.get("host_provider"), "host_chat": host_chat_key(job),
             "attention": attention.get(job["job_id"]),
             **fields(job, ("role", *WORKFLOW_ID_FIELDS))}
            for job, row in zip(jobs, rows)
        ]
        job = next((job for job in jobs if job["job_id"] == selected), None)
        if selected is None and jobs:
            job = jobs[0]
        view["detail"] = {**job_details(job), "activity": activity_events(job)} if job else None
    else:
        view["rows"] = [
            (*row[:-1], cell(job.get("workflow_id"), 8), cell(job.get("step_id")),
             cell_list(job.get("depends_on")), cell(job.get("result_status")),
             cell(job.get("base_commit"), 12), cell(job.get("input_commit"), 12),
             cell(job.get("snapshot_commit"), 12), checks_cell(job), budget_cell(job), row[-1])
            for job, row in zip(jobs, view["rows"])
        ]
    return view


# A user can edit the local job records, so a value of the wrong type shows as a dash instead of a crash.
def cell(value: object, width: int | None = None) -> str:
    if not isinstance(value, str) or not value:
        return "—"
    return value[:width] if width else value


def cell_list(value: object) -> str:
    if not isinstance(value, list):
        return "—"
    return ", ".join(item for item in value if isinstance(item, str) and item) or "—"


def budget_cell(job: dict[str, Any]) -> str:
    fields = workflow_budget_fields(job)
    if "workflow_budget_usd" not in fields:
        return "—"
    limit = fields["workflow_budget_usd"]
    reserved = fields.get("workflow_budget_reservation_usd")
    charged = fields.get("workflow_budget_charge_usd")
    step = f"${charged:.6g} charged" if charged is not None else f"${reserved:.6g} requested" if reserved is not None else "—"
    return f"{step} / ${limit:.6g} workflow"


def checks_cell(job: dict[str, Any]) -> str:
    checks = upstream_checks(job)
    if not checks:
        return "—"
    return ", ".join(
        f"{check['step']} {'passed' if check['passed'] else 'failed'}"
        + (f" (exit {check['exit_code']})" if not check["passed"] and "exit_code" in check else "")
        for check in checks)


def elapsed(job: dict[str, Any], now: datetime) -> str:
    seconds = job.get("elapsed_seconds", 0)
    if job["status"] in ACTIVE:
        try:
            seconds = (now - datetime.fromisoformat(job["started_at"])).total_seconds()
        except (TypeError, ValueError):
            return "—"
    if type(seconds) not in (int, float):
        return "—"
    return f"{max(seconds, 0):.1f}s"


def activity_events(job: dict[str, Any]) -> list[dict[str, Any]]:
    attempts = job.get("attempts")
    events = job.get("activity") or [{
        "at": job.get("updated_at", job["started_at"]), "status": job["status"],
        "phase": job.get("phase"), "model": job.get("model"),
        "attempts": len(attempts) if isinstance(attempts, list) else 0,
    }]
    return [{key: event.get(key) for key in ("at", "status", "phase", "model", "attempts")} for event in events]


HEADERS = ("Job", "Task", "Model", "Effort", "Status", "Attempts", "Elapsed",
           "Workflow", "Step", "Waits for", "Result", "Base commit", "Input commit", "Snapshot", "Earlier checks", "Workflow budget",
           "Reason")


def terminal(view: dict[str, Any]) -> str:
    lines = ["RELAY    " + view["stamp"],
             "   ".join(f"{label} {count}" for label, count in view["counts"].items()),
             "Providers on cooldown    " + (", ".join(view["cooldowns"]) or "none"),
             f"Recent jobs    {len(view['rows'])} of {view['total']}"]
    if view.get("skipped_records"):
        lines.append("Warning: Skipped unreadable or invalid job records: " + ", ".join(view["skipped_records"]))
    rows = [HEADERS, *view["rows"]]
    widths = [max(len(value) for value in column) for column in zip(*rows)]
    for row in rows:
        lines.append("  ".join(value.ljust(width) for value, width in zip(row, widths)).rstrip())
    return "\n".join(lines)


STATUS_NAMES = {
    "planned": "Planned", "running": "Running", "verifying": "Verifying", "retry_pending": "Retry pending",
    "awaiting_step_approval": "Waits for step approval",
    "awaiting_acceptance": "Needs review", "completed": "Approved", "rejected": "Rejected",
    "waiting_for_approval": "Waiting for approval", "authentication_required": "Sign-in required",
    "quota_blocked": "Quota blocked", "budget_blocked": "Budget blocked", "timed_out": "Timed out",
}
# (count key, card title, tone, hint). Titles match the live dashboard wording.
SNAPSHOT_CARDS = (
    ("Active", "Active", "active", "Planned, running, or verifying"),
    ("For review", "Needs review", "review", "Finished and waiting for your decision"),
    ("Accepted", "Approved", "accepted", "Results you approved"),
    ("Stopped", "Stopped", "stopped", "Rejected, blocked, or failed"),
)


def readable(value: str) -> str:
    return STATUS_NAMES.get(value) or value.replace("_", " ").capitalize()


def status_tone(status: str) -> str:
    if status in ACTIVE:
        return "active"
    return {"completed": "accepted", "awaiting_acceptance": "review"}.get(status, "stopped")


def html_report(view: dict[str, Any]) -> str:
    cards = "".join(
        f'<div class="total" data-tone="{tone}"><span class="total-label">{title}</span>'
        f'<strong>{view["counts"][key]}</strong><span class="total-hint">{hint}</span></div>'
        for key, title, tone, hint in SNAPSHOT_CARDS)
    most = max(view["providers"].values(), default=0) or 1
    providers = "".join(
        f'<li><span>{escape(name)}</span><span class="bar" aria-hidden="true">'
        f'<i style="width:{100 * count / most:.1f}%"></i></span><span>{count}</span></li>'
        for name, count in sorted(view["providers"].items())) or '<li class="muted">No jobs yet.</li>'
    cooldowns = "".join(f'<span class="chip">{escape(name)}</span>' for name in view["cooldowns"]) \
        or '<p class="muted">None. Every provider is available.</p>'
    body = []
    for row in view["rows"]:
        cells = []
        for label, value in zip(HEADERS, row):
            if label == "Status":
                content = f'<span class="pill" data-tone="{status_tone(value)}">{escape(readable(value))}</span>'
            elif label in ("Task", "Result"):
                content = escape(readable(value))
            else:
                content = escape(value)
            cells.append(f'<td data-label="{label}">{content}</td>')
        body.append("<tr>" + "".join(cells) + "</tr>")
    skipped = view.get("skipped_records", [])
    warning = ('<p role="status">Warning: Skipped unreadable or invalid job records: '
               + escape(", ".join(skipped)) + "</p>") if skipped else ""
    values = {
        "WARNING": warning,
        "STAMP": escape(view["stamp"]), "TOTAL": str(view["total"]), "SHOWN": str(len(body)),
        "CARDS": cards, "PROVIDERS": providers, "COOLDOWNS": cooldowns,
        "HEADERS": "".join(f'<th scope="col">{label}</th>' for label in HEADERS), "ROWS": "".join(body),
    }
    template = Path(__file__).with_name("dashboard_snapshot.html").read_text(encoding="utf-8")
    # One pass, so placeholder-like text inside job data is never expanded again.
    return re.sub(r"__([A-Z]+)__", lambda match: values[match[1]], template)


def usage_query(path: str) -> dict[str, Any] | None:
    """The arguments of a usage request, or None when the path asks for something else."""
    url = urlsplit(path)
    if url.path != "/api/usage" or url.scheme or url.netloc or len(url.query) > 4096:
        return None
    try:
        values = parse_qs(url.query, keep_blank_values=True, strict_parsing=bool(url.query), max_num_fields=8)
    except ValueError:
        return None
    if set(values) - {"days", *FILTERS} or any(len(items) != 1 or "\0" in items[0] for items in values.values()):
        return None
    days = values.pop("days", ["30"])[0]
    if days != "all" and not re.fullmatch(r"[1-9][0-9]{0,2}", days):
        return None
    return {"days": None if days == "all" else int(days), "filters": {name: items[0] for name, items in values.items()}}


def live_server(limit: int, load_cooldowns: Callable[[], dict[str, dict[str, Any]]],
                commands: CommandPanel | None = None,
                refresh_quota: Callable[[], dict[str, Any]] | None = None) -> ThreadingHTTPServer:
    token = secrets.token_hex(32)
    folder = Path(__file__).parent
    page = (folder / "dashboard_live.html").read_text(encoding="utf-8")
    # The VS Code extension shows the same charts from the same two files.
    page = page.replace("/*__USAGE_CSS__*/", (folder / "usage_view.css").read_text(encoding="utf-8"))
    page = page.replace("/*__USAGE_JS__*/", (folder / "usage_view.js").read_text(encoding="utf-8"))
    page = page.replace("__DASHBOARD_REQUEST_TOKEN__", token)
    # After the token, so guide text that looks like a placeholder stays as text.
    page = page.replace("__GUIDE_HTML__", guide_page.page_html(folder))

    quota_lock = threading.Lock()

    class DashboardHandler(BaseHTTPRequestHandler):
        def setup(self) -> None:
            self.request.settimeout(5)
            super().setup()

        def log_message(self, _format: str, *args: object) -> None:
            # Request paths are untrusted and may contain sensitive text.
            pass

        def respond(self, status: int, content_type: str, body: str) -> None:
            content = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type + "; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                             "img-src data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(content)

        def do_GET(self) -> None:
            port = self.server.server_address[1]
            host = f"127.0.0.1:{port}"
            api = re.fullmatch(r"/api/dashboard(?:\?job=([a-f0-9]{32}))?", self.path)
            is_records = self.path == "/api/records"
            is_settings = self.path == "/api/settings"
            is_command = self.path == "/api/commands" and commands is not None
            usage = usage_query(self.path)
            # Prompts, diffs and tool output: the browser asks for them only when the user opens a section.
            extra = re.fullmatch(r"/api/job-extra\?job=([a-f0-9]{32})&part=(trace|handoff|host-trace)", self.path)
            if (self.headers.get_all("Host") != [host]
                    or self.headers.get("Origin") not in (None, f"http://{host}")
                    or ((api or extra or usage or is_records or is_command or is_settings)
                        and self.headers.get("Sec-Fetch-Site") not in (None, "same-origin"))):
                self.respond(403, "text/plain", "Open the dashboard from the URL printed in your terminal.")
                return
            if self.path != "/" and not (api or extra or usage or is_records or is_command or is_settings):
                self.respond(404, "text/plain", "Dashboard page not found.")
                return
            if extra:
                self.job_extra(extra[1], extra[2])
                return
            if self.path == "/":
                self.respond(200, "text/html", page)
                return
            if is_command and commands is not None:
                self.respond(200, "application/json", json.dumps({
                    "catalogue": commands.catalogue(), "runs": commands.history(),
                    "models": orchestrator_settings.model_options(),
                }, allow_nan=False))
                return
            try:
                if is_settings:
                    view = orchestrator_settings.view()
                elif is_records:
                    view = records(load_cooldowns)
                elif usage:
                    jobs = recent_jobs()
                    view = usage_report(jobs, chats=read_chats(jobs), **usage)
                else:
                    view = snapshot(limit, load_cooldowns(), live=True, selected=api[1] if api else None)
                body = json.dumps(view, allow_nan=False)
            except (OSError, ValueError, KeyError, TypeError, RuntimeError):
                print("Dashboard could not read local job state.", file=sys.stderr)
                self.respond(500, "text/plain", "Could not read local job state.")
                return
            self.respond(200, "application/json", body)

        def job_extra(self, key: str, part: str) -> None:
            try:
                job = load_job(key)
            except FileNotFoundError:
                self.respond(404, "text/plain", "This job record is unavailable.")
                return
            except (OSError, ValueError):
                self.respond(500, "text/plain", "Could not read this job record.")
                return
            try:
                body = json.dumps(JOB_EXTRAS[part](job), allow_nan=False)
            except (OSError, ValueError, KeyError, TypeError):
                print(f"Dashboard could not read the {part} of a job.", file=sys.stderr)
                self.respond(500, "text/plain", f"Could not read the {part} of this job.")
                return
            self.respond(200, "application/json", body)

        def json_response(self, code: int, value: dict[str, Any]) -> None:
            self.respond(code, "application/json", json.dumps(value, allow_nan=False))

        def do_POST(self) -> None:
            host = f"127.0.0.1:{self.server.server_address[1]}"
            submitted = self.headers.get("X-Dashboard-Token", "")
            if (self.headers.get_all("Host") != [host]
                    or self.headers.get_all("Origin") != [f"http://{host}"]
                    or self.headers.get("Sec-Fetch-Site") not in (None, "same-origin")
                    or not submitted.isascii() or not secrets.compare_digest(submitted, token)):
                self.json_response(403, {"error": "Open the dashboard from the URL printed in your terminal."})
                return
            if self.path not in ("/api/job-action", "/api/commands", "/api/settings", "/api/quota", "/api/quota-interval"):
                self.json_response(404, {"error": "Unknown dashboard action."})
                return
            lengths = self.headers.get_all("Content-Length", [])
            if (self.headers.get("Transfer-Encoding") or self.headers.get("Content-Type") != "application/json"
                    or len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,6}", lengths[0])
                    or not 1 <= int(lengths[0]) <= 128_000):
                self.json_response(400, {"error": "Send a JSON request smaller than 128 KB."})
                return
            try:
                payload = json.loads(self.rfile.read(int(lengths[0])))
            except (ValueError, RecursionError, OSError):
                self.json_response(400, {"error": "The dashboard did not receive valid JSON."})
                return
            if not isinstance(payload, dict):
                self.json_response(400, {"error": "The dashboard expected a JSON object."})
                return
            if self.path == "/api/job-action":
                self.change_job(payload)
            elif self.path == "/api/quota":
                self.read_quota()
            elif self.path in ("/api/settings", "/api/quota-interval"):
                try:
                    if self.path == "/api/settings":
                        orchestrator_settings.save(payload)
                    else:
                        orchestrator_settings.save_quota_check_minutes(payload.get("minutes"))
                except ValueError as exc:
                    self.json_response(400, {"error": str(exc)})
                except OSError:
                    self.json_response(500, {"error": "Could not save local settings. Check the cache directory permissions."})
                else:
                    self.json_response(200, orchestrator_settings.view())
            else:
                self.command_request(payload)

        def read_quota(self) -> None:
            if refresh_quota is None or not quota_lock.acquire(blocking=False):
                self.json_response(409, {"error": "The quota check is not available now. Try again in a moment."})
                return
            try:
                report = refresh_quota()
            except (OSError, ValueError, RuntimeError):
                self.json_response(500, {"error": "Could not read the provider quota."})
            else:
                self.json_response(200, report)
            finally:
                quota_lock.release()

        def change_job(self, payload: dict[str, Any]) -> None:
            job_id, action = payload.get("job_id"), payload.get("action")
            if (not isinstance(job_id, str) or not re.fullmatch(r"[a-f0-9]{32}", job_id)
                    or not isinstance(action, str) or action not in JOB_ACTIONS):
                self.json_response(400, {"error": "Select a valid job and action."})
                return
            try:
                reason = payload.get("reason")
                job = control(job_id, action, reason=reason if isinstance(reason, str) else None, source="dashboard")
            except FileNotFoundError:
                self.json_response(404, {"error": "This job is no longer in the local cache."})
            except ValueError as exc:
                # The step decision errors are the runner's own text and tell the user what to change.
                message = str(exc) if action in STEP_DECISIONS else \
                    "The job state changed. Check its current status and try again."
                self.json_response(409, {"error": message})
            except BlockingIOError:
                self.json_response(409, {"error": "The job state changed. Check its current status and try again."})
            except OSError:
                self.json_response(500, {"error": "The runner could not update this job."})
            else:
                self.json_response(200, {"job_id": job_id, "status": job["status"],
                                         "cancel_requested": job.get("cancel_requested", False),
                                         "step_decision": job.get("step_decision")})

        def command_request(self, payload: dict[str, Any]) -> None:
            command, values = payload.get("command"), payload.get("values")
            operation = payload.get("operation")
            if (commands is None or not isinstance(command, str) or not isinstance(values, dict)
                    or operation not in ("preview", "run")):
                self.json_response(400, {"error": "Choose a command and check the form."})
                return
            if operation == "run" and payload.get("confirmed") is not True:
                self.json_response(400, {"error": "Confirm the command before running it."})
                return
            try:
                if operation == "preview":
                    result = commands.preview(command, values)
                elif "preview_id" in payload:
                    preview_id = payload["preview_id"]
                    if not isinstance(preview_id, str) or not re.fullmatch(r"[a-f0-9]{64}", preview_id):
                        raise ValueError("Prepare the command again before running it.")
                    result = commands.start(command, values, preview_id=preview_id)
                else:
                    result = commands.start(command, values)
            except ValueError as exc:
                self.json_response(400, {"error": str(exc)})
                return
            except OSError:
                self.json_response(500, {"error": "The dashboard could not start this command."})
                return
            self.json_response(202 if operation == "run" else 200, result)

    return ThreadingHTTPServer(("127.0.0.1", 0), DashboardHandler)


def quota_timer(stop: threading.Event, check_if_due: Callable[[], object]) -> None:
    """Read the quota at the saved interval until the dashboard stops (ADR-0051)."""
    warned = None
    while True:
        try:
            check_if_due()
            warned = None
        except (OSError, ValueError, RuntimeError) as exc:
            # The same problem returns on each turn, so print it one time.
            if warned != str(exc):
                warned = str(exc)
                print(f"Warning: the regular quota check failed. {exc}", file=sys.stderr)
        if stop.wait(QUOTA_TIMER_SECONDS):
            return


def serve(limit: int, load_cooldowns: Callable[[], dict[str, dict[str, Any]]], commands: CommandPanel,
          refresh_quota: Callable[[], dict[str, Any]], check_if_due: Callable[[], object]) -> None:
    stop = threading.Event()
    with live_server(limit, load_cooldowns, commands, refresh_quota) as server:
        print(f"Live dashboard: http://127.0.0.1:{server.server_port}/  (Ctrl+C to stop)", flush=True)
        # A daemon thread, so Ctrl+C does not wait for a provider.
        threading.Thread(target=quota_timer, args=(stop, check_if_due), daemon=True).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return
        finally:
            stop.set()


def export(view: dict[str, Any], path: Path) -> None:
    if path.suffix.lower() != ".html":
        raise ValueError("Choose a new .html file for the dashboard.")
    with path.open("x", encoding="utf-8") as file:
        file.write(html_report(view))
