# Keep the dashboard in the external browser (#8)

## Context

The VS Code extension opens the live dashboard in a browser. The dashboard can start commands and record job decisions. ADR-0014 kept it out of an iframe and left the frame policy open for future review.

## Decision

Keep the dashboard in the system browser. Keep the `frame-ancestors 'none'` policy for all dashboard pages. Close the request for an embedded dashboard.

## Alternatives rejected

- Allow a VS Code iframe. This would add a second trust boundary for job controls.
- Build a separate dashboard webview. This would duplicate the live dashboard UI and its security checks.

## Why

The extension already shows jobs, checks and workflow step decisions. The external dashboard supplies the full command panel and all saved records. The gain from embedding it does not justify the added security and maintenance cost.

## Consequences

The dashboard opens in the browser. The dashboard continues to reject all frames. A future request for a separate, read-only view needs its own design.
