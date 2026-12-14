"""Discover skills and build worker prompts."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

CLAUDE_ONLY_SKILL_NAMES = {
    "claude-code-expert",
    "claude-code-guide",
    "claude-in-chrome-troubleshooting",
    "claude-monitor",
    "claude-settings-audit",
    "claude-speed-reader",
}

CLAUDE_ONLY_CONTENT_MARKERS = (
    "mcp__claude-in-chrome__",
    "~/.claude/settings.json",
    ".claude/settings.json",
    "claude_job.py",
    "claude-code-hooks",
)

CONTAINER_SYMLINK_SKIP = {"claude-local", "claude-synced", "claude-marketplaces"}


# On-demand shared skill discovery & injection

def parse_skill_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Split optional YAML frontmatter from a SKILL.md document."""
    if not text.startswith("---"):
        return {}, text
    lines = text.splitlines()
    end_idx = None
    for idx in range(1, min(len(lines), 80)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return {}, text

    meta: dict[str, str] = {}
    current_key: str | None = None
    for line in lines[1:end_idx]:
        if ":" in line and not line.startswith((" ", "\t")):
            key, val = line.split(":", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if val in (">-", ">", "|", "|-"):
                val = ""
            meta[key] = val
            current_key = key
        elif current_key and line.startswith((" ", "\t")):
            meta[current_key] = (meta[current_key] + " " + line.strip()).strip()
    body = "\n".join(lines[end_idx + 1 :]).strip()
    return meta, body


def classify_skill_compatibility(name: str, text: str) -> str:
    """Tag a skill as `claude-only` or `all` (portable across Gemini, Claude, Codex)."""
    lowered_name = name.strip().lower()
    if lowered_name in CLAUDE_ONLY_SKILL_NAMES:
        return "claude-only"
    lowered_text = text.lower()
    if any(marker in lowered_text for marker in CLAUDE_ONLY_CONTENT_MARKERS):
        return "claude-only"
    return "all"


def get_skill_search_roots() -> list[tuple[str, Path, bool]]:
    """Return ordered (source_label, directory, recursive_marketplace) tuples."""
    override = os.environ.get("AGY_ORCHESTRATOR_SKILL_ROOTS")
    if override:
        roots: list[tuple[str, Path, bool]] = []
        for idx, raw in enumerate(override.split(os.pathsep)):
            if raw.strip():
                roots.append((f"custom-{idx}", Path(raw.strip()).expanduser(), False))
        return roots

    home = Path.home()
    return [
        ("agents", home / ".agents" / "skills", False),
        ("claude", home / ".claude" / "skills", False),
        ("gemini", home / ".gemini" / "config" / "skills", False),
        ("gemini-plugins", home / ".gemini" / "config" / "plugins", True),
        ("claude-marketplaces", home / ".claude" / "plugins" / "marketplaces", True),
    ]


def _scan_direct_skill_dir(root: Path, source: str, seen: dict[str, dict[str, Any]]) -> None:
    if not root.is_dir():
        return
    try:
        children = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return
    for child in children:
        if child.name.startswith(".") or child.name in CONTAINER_SYMLINK_SKIP:
            continue
        # Guard against broken or self-referential symlinks
        try:
            if not child.exists() or not child.is_dir():
                continue
        except OSError:
            continue
        skill_md = child / "SKILL.md"
        if not skill_md.is_file():
            continue
        try:
            content = skill_md.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        meta, _ = parse_skill_frontmatter(content)
        skill_name = (meta.get("name") or child.name).strip()
        key = skill_name.lower()
        if key in seen:
            continue
        seen[key] = {
            "name": skill_name,
            "dir_name": child.name,
            "source": source,
            "path": str(skill_md.resolve()),
            "description": (meta.get("description") or "")[:200],
            "compatibility": classify_skill_compatibility(skill_name, content),
        }


def _scan_recursive_skills(
    root: Path, source: str, seen: dict[str, dict[str, Any]], *, max_depth: int = 5
) -> None:
    if not root.is_dir():
        return
    base_parts = len(root.parts)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        depth = len(current.parts) - base_parts
        dirnames[:] = [
            d for d in sorted(dirnames) if not d.startswith(".") and d not in ("node_modules", "__pycache__")
        ]
        if depth >= max_depth:
            dirnames[:] = []
        if "SKILL.md" not in filenames:
            continue
        skill_md = current / "SKILL.md"
        try:
            content = skill_md.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        meta, _ = parse_skill_frontmatter(content)
        skill_name = (meta.get("name") or current.name).strip()
        key = skill_name.lower()
        if key in seen:
            continue
        seen[key] = {
            "name": skill_name,
            "dir_name": current.name,
            "source": source,
            "path": str(skill_md.resolve()),
            "description": (meta.get("description") or "")[:200],
            "compatibility": classify_skill_compatibility(skill_name, content),
        }


def discover_skills(*, include_marketplaces: bool = False) -> list[dict[str, Any]]:
    """Discover deduplicated skills across local roots."""
    seen: dict[str, dict[str, Any]] = {}
    for source, root, is_recursive in get_skill_search_roots():
        if source == "claude-marketplaces" and not include_marketplaces:
            continue
        if is_recursive:
            max_depth = 4 if source == "gemini-plugins" else 5
            _scan_recursive_skills(root, source, seen, max_depth=max_depth)
        else:
            _scan_direct_skill_dir(root, source, seen)
    return sorted(seen.values(), key=lambda item: item["name"].lower())


def resolve_skills_for_injection(
    skill_names: list[str],
    *,
    provider: str,
    allow_claude_only: bool = False,
    max_chars_per_skill: int = 24000,
) -> tuple[str, list[dict[str, Any]], list[str]]:
    """Resolve requested skills by name and build a compact prompt injection block."""
    if not skill_names:
        return "", [], []

    catalog = {s["name"].lower(): s for s in discover_skills(include_marketplaces=False)}
    by_dir = {s["dir_name"].lower(): s for s in catalog.values()}

    missing = [
        name for name in skill_names if name.strip().lower() not in catalog and name.strip().lower() not in by_dir
    ]
    if missing:
        # Lazily scan marketplaces only when a requested skill is not in primary roots
        full = discover_skills(include_marketplaces=True)
        catalog = {s["name"].lower(): s for s in full}
        by_dir = {s["dir_name"].lower(): s for s in full}

    blocks: list[str] = []
    attached: list[dict[str, Any]] = []
    warnings: list[str] = []
    for raw_name in skill_names:
        lookup = raw_name.strip().lower()
        entry = catalog.get(lookup) or by_dir.get(lookup)
        if not entry:
            raise FileNotFoundError(
                f"Skill '{raw_name}' was not found in local skill roots. "
                "Run `orchestrator_job.py skills search <query>` to check available skill names."
            )
        if entry["compatibility"] == "claude-only" and provider != "claude":
            if not allow_claude_only:
                raise ValueError(
                    f"Skill '{entry['name']}' is tagged 'claude-only' and incompatible with provider '{provider}'. "
                    "Pass --allow-claude-only-skill to force injection."
                )
            warnings.append(
                f"Injected claude-only skill '{entry['name']}' into provider '{provider}'."
            )

        raw_text = Path(entry["path"]).read_text(encoding="utf-8", errors="replace")
        _, body = parse_skill_frontmatter(raw_text)
        truncated = False
        if len(body) > max_chars_per_skill:
            body = body[:max_chars_per_skill] + "\n...[truncated by orchestrator_job.py]..."
            truncated = True
        blocks.append(
            f'<attached_skill name="{entry["name"]}" source="{entry["source"]}" path="{entry["path"]}">\n'
            f"{body}\n"
            "</attached_skill>"
        )
        attached.append(
            {
                "name": entry["name"],
                "source": entry["source"],
                "path": entry["path"],
                "compatibility": entry["compatibility"],
                "truncated": truncated,
            }
        )

    header = (
        "The orchestrator attached the following skill instructions on demand. "
        "Follow them where they apply to this task:\n\n"
    )
    return header + "\n\n".join(blocks), attached, warnings
