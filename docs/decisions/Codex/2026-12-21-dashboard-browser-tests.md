# Test live dashboard controls in a browser (#18)

## Context

The Python tests check that the dashboard source contains specific JavaScript strings. They cannot prove that a link opens the correct job or that a button is visible.

## Decision

Use Playwright with the Node test runner for one live dashboard test. Start the Python dashboard with temporary job records. Test the real browser DOM and the local HTTP API. Pin Playwright as a development dependency.

## Alternatives rejected

- Keep source-text assertions. They can pass when the behavior fails.
- Build a mock browser DOM. This would add a second implementation of DOM behavior that must also be maintained.
- Add a second test framework. The extension already uses the Node test runner.

## Why

The browser test checks the actual link, commit titles and recovery buttons. It uses no model requests and no user job records.

## Consequences

CI installs the Chromium headless shell for this test. The runner and the extension have no new runtime dependency.
