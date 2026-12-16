# ADR-0012 Use the Python CLI for the VS Code extension

- **Date** 2026-12-15
- **Status** Accepted
- **Decider** Codex

## Context

The Python runner already owns routing, provider access, verification, and job state. The live dashboard serves a page that blocks iframe embedding and requires the exact loopback host and origin.

## Decision

Use VS Code's desktop extension APIs and Node's standard library in a separate extension folder. Use JSON from the existing CLI for the Jobs view and use the existing dashboard in the external browser. Launch dispatch in a separate process group so it can continue when the extension host exits. Read its status from the runner's shared cache.

## Alternatives rejected

Embedding the dashboard would require changes to its framing and request rules. A new service would add another job control interface. A TypeScript build would add dependencies for an extension that can run directly as JavaScript.

## Why

One runner applies the same controls to terminal jobs and editor jobs. The extension can use an existing installation and its provider sign-ins.

## Consequences

The extension requires local desktop VS Code on macOS or Linux, Python, an installed runner, and at least one configured provider for dispatch. The extension host must use the same cache as the CLI. Local job records allow the view to recover status after a reload. The terminal and browser remain available if the extension is disabled. To roll back the integration, stop active jobs as needed and disable the extension.
