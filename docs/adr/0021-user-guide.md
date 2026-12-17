# ADR-0021 One user guide for GitHub and the dashboard

- **Date** 2026-12-17
- **Status** Accepted
- **Decider** User

## Context

The user documentation was in three places: the main README, the extension README, and short help texts in the dashboard and in `package.json`. No single page explained every setting, and no page explained which setting wins when the extension, the dashboard, and the environment disagree. The user asked for one complete guide that users can read on GitHub and in a dashboard tab.

The dashboard must run without dependencies, and its Content Security Policy permits no external scripts or styles. The guide must also reach every install: the Antigravity plugin copy, the Claude Code and Codex skill installs, and the runner that the extension bundles.

## Decision

1. The guide is `skills/agent-relay/GUIDE.md`. `install.sh` copies the `skills/` folder, so every skill install holds the guide. `vscode-extension/scripts/bundle-runner.js` copies it into `bundled-runner/`. The bundle step fails if the file is missing.
2. `guide_page.py` turns the guide into HTML when `dashboard --live` starts. It reads only a small Markdown subset: headings, paragraphs, flat lists, tables, fenced code, block quotes, inline code, bold text, and links. It escapes all text. It makes a link only for `#anchor` and `https://` targets. A relative link shows as text, because it works only on GitHub.
3. Heading anchors use the GitHub rules, so one link works on GitHub and in the dashboard. A test checks that every internal link in the guide names a heading.
4. The dashboard looks for the guide next to the scripts (bundled runner) and then one folder up (skill install). If there is no guide, the tab shows a link to the guide on GitHub.
5. The guide is written in ASD-STE100 Simplified Technical English.

## Alternatives rejected

- **Render Markdown in the browser with a library**: It adds a dependency, and the Content Security Policy blocks external scripts.
- **Keep the guide in `docs/`**: `install.sh` and the extension bundle do not copy `docs/`, so the dashboard could not show it.
- **A second copy of the guide in HTML**: The two copies drift apart.

## Consequences

- A change to the guide needs no code change. A new Markdown feature in the guide needs a change in `guide_page.py`.
- The extension package holds one more file. `scripts/check-package.js` permits it through `runnerFiles()`.
