"""Turn the user guide (GUIDE.md) into HTML for the live dashboard.

The renderer reads only the small Markdown subset that GUIDE.md uses: headings, paragraphs,
lists, tables, fenced code, block quotes, inline code, bold text and links. It escapes all
text, so the guide cannot add markup to the dashboard. See docs/adr/0021-user-guide.md.
"""
from __future__ import annotations

from html import escape
from pathlib import Path
import re

GUIDE_NAME = "GUIDE.md"
GUIDE_URL = "https://github.com/kogolar/agent-relay/blob/main/skills/agent-relay/GUIDE.md"
MISSING_GUIDE = (f'<p class="empty">This runner has no user guide. Read the guide on '
                 f'<a href="{GUIDE_URL}" target="_blank" rel="noopener noreferrer">GitHub</a>.</p>')

_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_ORDERED = re.compile(r"\d+\. ")
_TABLE_RULE = re.compile(r"\|[\s:|-]+\|")


def guide_path(scripts_dir: Path) -> Path | None:
    """The bundled runner keeps the guide next to the scripts. A skill install keeps it one folder up."""
    for candidate in (scripts_dir / GUIDE_NAME, scripts_dir.parent / GUIDE_NAME):
        if candidate.is_file():
            return candidate
    return None


def slug(title: str) -> str:
    """The anchor that GitHub makes for a heading, so one link works on GitHub and in the dashboard."""
    return re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-")


def _link(match: re.Match[str]) -> str:
    label, target = match[1], match[2]
    if target.startswith("#"):
        return f'<a href="{target}">{label}</a>'
    if target.startswith("https://"):
        return f'<a href="{target}" target="_blank" rel="noopener noreferrer">{label}</a>'
    # A relative link works only on GitHub, so the dashboard shows its text.
    return label


def inline(text: str) -> str:
    parts = text.split("`")
    if len(parts) % 2 == 0:
        # An unmatched backtick stays as text.
        parts[-2:] = ["`".join(parts[-2:])]
    rendered = []
    for index, part in enumerate(parts):
        if index % 2:
            rendered.append(f"<code>{escape(part)}</code>")
        else:
            rendered.append(_BOLD.sub(r"<strong>\1</strong>", _LINK.sub(_link, escape(part))))
    return "".join(rendered)


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _starts_block(line: str) -> bool:
    return not line or line.startswith(("#", "```", "|", ">", "- ")) or bool(_ORDERED.match(line))


def render(markdown: str) -> tuple[str, list[dict[str, str | int]]]:
    """Return the guide HTML and its table of contents (level 2 and level 3 headings)."""
    lines = markdown.splitlines()
    html: list[str] = []
    toc: list[dict[str, str | int]] = []
    used: dict[str, int] = {}
    index = 0
    while index < len(lines):
        stripped = lines[index].strip()
        if not stripped:
            index += 1
            continue
        if stripped.startswith("```"):
            end = index + 1
            while end < len(lines) and not lines[end].strip().startswith("```"):
                end += 1
            code = escape("\n".join(lines[index + 1:end]))
            html.append(f'<pre class="guide-code"><code>{code}</code></pre>')
            index = end + 1
            continue
        heading = re.fullmatch(r"(#{1,4}) (.+)", stripped)
        if heading:
            level, title = len(heading[1]), heading[2].strip()
            anchor = slug(title)
            count = used.get(anchor, 0)
            used[anchor] = count + 1
            if count:
                anchor = f"{anchor}-{count}"
            if level in (2, 3):
                toc.append({"level": level, "id": anchor, "title": title.replace("`", "")})
            html.append(f'<h{level} id="{escape(anchor)}">{inline(title)}</h{level}>')
            index += 1
            continue
        if (stripped.startswith("|") and index + 1 < len(lines)
                and _TABLE_RULE.fullmatch(lines[index + 1].strip())):
            head = "".join(f'<th scope="col">{inline(cell)}</th>' for cell in _cells(stripped))
            rows = []
            index += 2
            while index < len(lines) and lines[index].strip().startswith("|"):
                rows.append("<tr>" + "".join(f"<td>{inline(cell)}</td>" for cell in _cells(lines[index])) + "</tr>")
                index += 1
            html.append(f'<div class="table-wrap"><table><thead><tr>{head}</tr></thead>'
                        f'<tbody>{"".join(rows)}</tbody></table></div>')
            continue
        if stripped.startswith(">"):
            quoted = []
            while index < len(lines) and lines[index].strip().startswith(">"):
                quoted.append(lines[index].strip()[1:].strip())
                index += 1
            html.append(f"<blockquote><p>{inline(' '.join(part for part in quoted if part))}</p></blockquote>")
            continue
        ordered = bool(_ORDERED.match(stripped))
        if ordered or stripped.startswith("- "):
            items: list[str] = []
            while index < len(lines):
                current = lines[index].strip()
                if _ORDERED.match(current) if ordered else current.startswith("- "):
                    items.append(current.split(" ", 1)[1])
                elif current and lines[index].startswith("  ") and items:
                    items[-1] += " " + current
                else:
                    break
                index += 1
            tag = "ol" if ordered else "ul"
            html.append(f"<{tag}>" + "".join(f"<li>{inline(item)}</li>" for item in items) + f"</{tag}>")
            continue
        paragraph = []
        while index < len(lines) and not _starts_block(lines[index].strip()):
            paragraph.append(lines[index].strip())
            index += 1
        html.append(f"<p>{inline(' '.join(paragraph))}</p>")
    return "\n".join(html), toc


def page_html(scripts_dir: Path) -> str:
    """The guide article and its contents list, ready to put into the dashboard page."""
    path = guide_path(scripts_dir)
    if path is None:
        return MISSING_GUIDE
    body, toc = render(path.read_text(encoding="utf-8"))
    links = "".join(
        f'<li data-level="{entry["level"]}"><a href="#{escape(str(entry["id"]))}">{escape(str(entry["title"]))}</a></li>'
        for entry in toc)
    return (f'<nav class="guide-toc" aria-label="Guide contents"><h2>Contents</h2><ol>{links}</ol></nav>'
            f'<article class="guide-body">{body}</article>')
