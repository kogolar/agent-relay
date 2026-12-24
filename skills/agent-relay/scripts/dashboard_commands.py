"""Forms and execution policy for the local dashboard command panel."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import threading
from typing import Any
from uuid import uuid4

from host_session import without_host_session
import orchestrator_settings

BROWSER_COMMANDS = {
    "preflight", "route", "plan", "dispatch", "recover", "retry", "capabilities",
    "run", "resume", "review", "skills list", "skills search", "cooldowns list",
    "cooldowns clear", "bg", "unblock", "list", "stop", "accept", "reject", "cancel",
    "approve-step", "reject-step", "quota",
}
TERMINAL_OPTIONS = {
    "--add-dir", "--agents", "--context-file", "--extra-arg", "--full-context",
    "--full-output", "--image", "--mcp-config", "--no-default-guardrails",
    "--output-schema", "--prompt-file", "--allow-nested", "--setting-sources",
    "--skip-git-repo-check",
}
JSON_REPORTS = {"preflight", "route", "plan", "capabilities", "skills list", "skills search",
                "cooldowns list", "cooldowns clear", "list", "quota"}
# ADR-0025: the dashboard can approve or reject a waiting workflow step. It still cannot start parallel.
JOB_ACTIONS = {"accept", "reject", "cancel", "approve-step", "reject-step"}
MAX_ACTIVE_COMMANDS = 4
MAX_COMPLETED_COMMANDS = 24


def command_forms(parser: argparse.ArgumentParser, prefix: tuple[str, ...] = ()):
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, child in action.choices.items():
                yield from command_forms(child, (*prefix, name))
            return
    if prefix:
        yield " ".join(prefix), (prefix, parser)


def command_fields(parser: argparse.ArgumentParser) -> list[dict[str, Any]]:
    result = []
    for option in parser._actions:
        if isinstance(option, argparse._HelpAction) or option.help == argparse.SUPPRESS:
            continue
        flags = option.option_strings
        name = next((flag for flag in flags if flag.startswith("--")), flags[0] if flags else option.dest)
        kind = "text"
        if isinstance(option, argparse.BooleanOptionalAction):
            kind = "toggle"
        elif option.nargs == 0:
            kind = "flag"
        elif option.nargs in ("+", "*") or isinstance(option, argparse._AppendAction):
            kind = "lines"
        choices = option.choices
        if name == "--effort" and choices is None:
            choices = orchestrator_settings.VALID_EFFORTS
        result.append({
            "name": name, "kind": kind, "help": option.help or "", "required": option.required,
            "choices": [str(choice) for choice in choices] if choices and len(choices) <= 30 else [],
        })
    return result


class FormParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # Argparse diagnostics can echo private form values.
        raise ValueError("Check required fields and allowed values for this command.")


def report_summary(command: str, data: Any) -> Any:
    if command == "preflight" and isinstance(data, dict):
        gemini = (data.get("gemini") or {}).get("outside_antigravity") or {}
        return {"ready": data.get("ready"), "gemini_ready": gemini.get("ready"),
                **{name: {key: (data.get(name) or {}).get(key) for key in ("ready", "logged_in")}
                   for name in ("claude", "codex")}}
    if command == "route" and isinstance(data, dict):
        selected = data.get("selected") or {}
        return {"selected": {key: selected.get(key) for key in ("provider", "model", "effort")},
                "reason": data.get("reason"),
                "fallbacks": [{key: value.get(key) for key in ("provider", "model", "effort", "available")}
                              for value in (data.get("fallback_chain") or [])]}
    if command == "plan" and isinstance(data, dict):
        return {key: data.get(key) for key in ("plan", "routing_policy", "risk", "limits", "max_job_seconds")}
    if command == "capabilities" and isinstance(data, dict):
        return {model: {key: entry.get(key) for key in ("provider", "efforts", "features")}
                for model, entry in data.items() if isinstance(entry, dict)}
    if command.startswith("skills ") and isinstance(data, dict):
        return {"count": data.get("count"),
                "skills": [{key: entry.get(key) for key in ("name", "compatibility")}
                           for entry in (data.get("skills") or []) if isinstance(entry, dict)]}
    if command == "list" and isinstance(data, dict):
        data = data.get("sessions") or data.get("agents")
    if command == "list" and isinstance(data, list):
        return [{key: entry.get(key) for key in ("id", "state", "status", "kind", "model")}
                for entry in data if isinstance(entry, dict)]
    if command == "quota" and isinstance(data, dict):
        return {"problems": data.get("problems"),
                "quota": [{key: entry.get(key) for key in ("provider", "at", "status", "windows")}
                          for entry in (data.get("quota") or []) if isinstance(entry, dict)]}
    if command == "cooldowns clear" and isinstance(data, dict):
        return {"cleared": data.get("cleared"), "remaining": sorted(data.get("remaining") or {})}
    if command == "cooldowns list" and isinstance(data, dict):
        return {provider: {key: entry.get(key) for key in
                           ("recorded_at", "reset_at", "reset_in_minutes", "cooldown_expires_in_minutes")}
                for provider, entry in (data.get("active_cooldowns") or {}).items() if isinstance(entry, dict)}
    return None


class CommandPanel:
    def __init__(self, parser: argparse.ArgumentParser) -> None:
        self.parser = parser
        # Workflow plans can supply verifier commands and execution options.
        self.forms = {name: form for name, form in command_forms(parser) if name != "parallel"}
        self.base = [sys.executable, str(Path(__file__).with_name("orchestrator_job.py").resolve())]
        self.lock = threading.Lock()
        self.runs: list[dict[str, Any]] = []

    def catalogue(self) -> list[dict[str, Any]]:
        return [{"name": name, "description": parser.description or "",
                 "fields": command_fields(parser), "browser": name in BROWSER_COMMANDS}
                for name, (_, parser) in self.forms.items()]

    def arguments(self, command: str, values: dict[str, Any]) -> tuple[list[str], bool]:
        if command not in self.forms:
            raise ValueError("Choose a command from the list.")
        prefix, parser = self.forms[command]
        fields = command_fields(parser)
        if set(values) - {field["name"] for field in fields}:
            raise ValueError("The form contains an unknown option.")
        if command in orchestrator_settings.COMMANDS and not values.get("--ignore-settings"):
            defaults = orchestrator_settings.defaults_for(command)
            form_defaults = {name: "\n".join(value) if isinstance(value, list) else str(value)
                             for name, value in defaults.items()}
            values = orchestrator_settings.with_defaults(command, values, form_defaults)
            values["--ignore-settings"] = True
        argv = list(prefix)
        browser = command in BROWSER_COMMANDS
        for field in fields:
            name = field["name"]
            value = values.get(name)
            if value is None or value == "" or value is False:
                continue
            browser = browser and name not in TERMINAL_OPTIONS
            if field["kind"] == "flag":
                if value is not True:
                    raise ValueError("Use a checkbox for flag options.")
                argv.append(name)
                continue
            if field["kind"] == "toggle":
                if value not in ("on", "off"):
                    raise ValueError("Choose On or Off.")
                argv.append(name if value == "on" else "--no-" + name[2:])
                continue
            if not isinstance(value, str) or "\0" in value:
                raise ValueError("Enter text for command values.")
            if name in ("--prompt",) and value.strip() == "-":
                browser = False
            if name == "--format" and value != "json" and command == "list":
                browser = False
            if name == "--sandbox" and value == "danger-full-access":
                browser = False
            if name == "--permission-mode" and value == "bypassPermissions":
                browser = False
            # Repeated options use one attached value per occurrence. Positional
            # and variadic tokens must not introduce additional options.
            option = next(option for option in parser._actions
                          if name in option.option_strings or (not option.option_strings and option.dest == name))
            items = [line.strip() for line in value.splitlines() if line.strip()] if field["kind"] == "lines" else [value]
            if not items:
                continue
            if isinstance(option, argparse._AppendAction):
                argv.extend(name + "=" + item for item in items)
            elif name.startswith("-") and option.nargs not in ("*", "+"):
                argv.append(name + "=" + value)
            else:
                if any(item.startswith("-") for item in items):
                    raise ValueError("An argument cannot start with a command option.")
                if name.startswith("-"):
                    argv.append(name)
                argv.extend(items)
        try:
            self.parser.parse_args(argv)
        except (argparse.ArgumentError, SystemExit) as exc:
            raise ValueError("Check required fields and allowed values for this command.") from exc
        return argv, browser

    def preview(self, command: str, values: dict[str, Any]) -> dict[str, Any]:
        argv, browser = self.arguments(command, values)
        command_line = shlex.join([*self.base, *argv])
        return {"command": command_line, "browser": browser,
                "preview_id": hashlib.sha256(command_line.encode()).hexdigest()}

    def history(self) -> list[dict[str, Any]]:
        with self.lock:
            return [dict(run) for run in self.runs]

    def start(self, command: str, values: dict[str, Any], *, preview_id: str | None = None) -> dict[str, Any]:
        argv, browser = self.arguments(command, values)
        if preview_id is not None:
            current_id = hashlib.sha256(shlex.join([*self.base, *argv]).encode()).hexdigest()
            if preview_id != current_id:
                raise ValueError("The command has changed. Prepare it again before running it.")
        if not browser:
            raise ValueError("Use the prepared terminal command for these options.")
        with self.lock:
            if sum(run["state"] == "running" for run in self.runs) >= MAX_ACTIVE_COMMANDS:
                raise ValueError("Wait for a dashboard command to finish before starting another.")
            capture = command in JSON_REPORTS
            child = subprocess.Popen([*self.base, *argv], stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, start_new_session=True,
                                     env=without_host_session(os.environ),
                                     text=True, errors="replace")
            run = {"id": uuid4().hex, "command": command, "state": "running"}
            self.runs.insert(0, run)
            threading.Thread(target=self.finish, args=(run, child, capture), daemon=True).start()
            return dict(run)

    def finish(self, run: dict[str, Any], child: subprocess.Popen[str], capture: bool) -> None:
        output, _ = child.communicate()
        update: dict[str, Any] = {
            "exit_code": child.returncode,
            "state": "finished" if child.returncode == 0 else "failed",
        }
        if capture and output:
            try:
                update["result"] = report_summary(run["command"], json.loads(output))
            except (TypeError, ValueError, AttributeError):
                update["result_unavailable"] = True
        with self.lock:
            run.update(update)
            completed = [item for item in self.runs if item["state"] != "running"]
            expired = {item["id"] for item in completed[MAX_COMPLETED_COMMANDS:]}
            self.runs[:] = [item for item in self.runs if item["id"] not in expired]
