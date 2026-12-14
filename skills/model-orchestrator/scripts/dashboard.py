"""Local read-only terminal and HTML views of foreground jobs."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from typing import Any

from job_state import ACTIVE
from performance import recent_jobs


def snapshot(limit: int, cooldowns: dict[str, dict[str, Any]]) -> dict[str, Any]:
    jobs = recent_jobs()
    counts: Counter[str] = Counter()
    providers: Counter[str] = Counter()
    rows = []
    now = datetime.now(timezone.utc)
    for job in jobs:
        state = job["status"]
        group = ("Active" if state in ACTIVE else "For review" if state == "awaiting_acceptance"
                 else "Accepted" if state == "completed" else "Stopped")
        counts[group] += 1
        provider = job.get("provider", "pending")
        providers[provider] += 1
        seconds = job.get("elapsed_seconds", 0)
        if state in ACTIVE:
            seconds = (now - datetime.fromisoformat(job["started_at"])).total_seconds()
        rows.append((job["job_id"], job.get("task", "—"), job.get("model", "—"),
                     job.get("effort", "—"), state, str(len(job.get("attempts", []))),
                     f"{max(seconds, 0):.1f}s", job.get("stop_reason") or "—"))
    return {"stamp": now.strftime("%Y-%m-%d %H:%M UTC"), "total": len(jobs),
            "counts": {name: counts[name] for name in ("Active", "For review", "Accepted", "Stopped")},
            "providers": dict(providers), "cooldowns": sorted(cooldowns), "rows": rows[:limit]}


HEADERS = ("Job", "Task", "Model", "Effort", "Status", "Attempts", "Elapsed", "Reason")


def terminal(view: dict[str, Any]) -> str:
    lines = ["MODEL ORCHESTRATOR    " + view["stamp"],
             "   ".join(f"{label} {count}" for label, count in view["counts"].items()),
             "Providers on cooldown    " + (", ".join(view["cooldowns"]) or "none"),
             f"Recent jobs    {len(view['rows'])} of {view['total']}"]
    rows = [HEADERS, *view["rows"]]
    widths = [max(len(value) for value in column) for column in zip(*rows)]
    for row in rows:
        lines.append("  ".join(value.ljust(width) for value, width in zip(row, widths)).rstrip())
    return "\n".join(lines)


def html_report(view: dict[str, Any]) -> str:
    cards = "".join(f"<article>{label}<strong>{count}</strong></article>"
                    for label, count in view["counts"].items())
    providers = "".join(f'<li>{escape(name)} <meter min="0" max="{view["total"]}" value="{count}"></meter> '
                        f'{count}</li>' for name, count in sorted(view["providers"].items()))
    headers = "".join(f'<th scope="col">{label}</th>' for label in HEADERS)
    body = []
    for row in view["rows"]:
        cells = "".join(f'<td data-label="{label}">{escape(value)}</td>' for label, value in zip(HEADERS, row))
        body.append("<tr>" + cells + "</tr>")
    return """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Model Orchestrator · Jobs</title><link rel="icon" href="data:,">
<style>
*{box-sizing:border-box}body{margin:0;background:#f3f5f4;color:#172c30;font:15px/1.5 system-ui,sans-serif}
main{width:min(1360px,94%);margin:38px auto}header,section,ul{display:flex;align-items:center;
gap:16px;flex-wrap:wrap}header,section{justify-content:space-between}small{color:#496261}
h1,h2{line-height:1.2;letter-spacing:-.035em;margin:8px 0 16px}h1{font-size:clamp(28px,5vw,44px)}
h2{font-size:22px}header b{font:600 12px monospace;letter-spacing:.14em;color:#116958}
.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:18px 0}
article,.table{border:1px solid #d5dfdc;background:white;border-radius:14px;overflow:auto}
article{padding:18px;color:#425853}article:first-child{background:#12483e;color:white}
strong{font-size:34px;display:block;font-variant-numeric:tabular-nums}ul{padding:0;list-style:none}
meter{accent-color:#147857;margin:0 6px}section{margin-top:30px}
input{background:white;border:1px solid #b5c8c0;border-radius:8px;padding:10px;font:inherit;width:min(100%,260px)}
table{border-collapse:collapse;width:100%;text-align:left;white-space:nowrap}td,th{padding:14px 16px;
border-bottom:1px solid #e6ece9}th{font-size:12px;background:#e6eeeb}td:first-child{font:12px monospace;
max-width:16ch;overflow:hidden;text-overflow:ellipsis}td:first-child:hover,td:first-child:focus{max-width:none}
td:nth-child(5){color:#146257;font-weight:600}tr:hover{background:#f4faf7}
@media(max-width:850px){
.grid{grid-template-columns:1fr 1fr}main{margin:20px auto}article{padding:12px}
table,tbody,tr:not([hidden]){display:block}thead{position:absolute;clip-path:inset(100%)}
tr{padding:10px 0;border-bottom:3px solid #d5dfdc}td,td:first-child{display:grid;grid-template-columns:6rem 1fr;
align-items:center;padding:5px 12px;max-width:none;white-space:normal;overflow-wrap:anywhere;border:0}
td:before{content:attr(data-label);font:500 13px system-ui;color:#496261}
td:first-child{background:#e6eeeb;margin-bottom:8px}input{width:100%}section{gap:0}
}
</style></head><body><main>""" + f"""
<header><div><b>MODEL ORCHESTRATOR</b><h1>Job overview</h1></div><small>Local snapshot · {view['stamp']}</small></header>
<div class="grid">{cards}</div>
<ul>{providers}</ul>
<p>Providers on cooldown · {escape(', '.join(view['cooldowns']) or 'none')}</p>
<section><h2>Recent jobs</h2><input id="filter" type="search" aria-label="Filter jobs" placeholder="Filter by model, ID or status"></section>
<p id="count" aria-live="polite">{len(body)} of {view['total']} jobs</p>
<div class="table" tabindex="0"><table><thead><tr>{headers}</tr></thead><tbody>{''.join(body)}</tbody></table></div>
""" + """</main><script>
const search=document.querySelector('#filter'),rows=[...document.querySelectorAll('tbody tr')];
for(const row of rows) row.cells[0].tabIndex=0;
search.oninput=()=>{
 const q=search.value.toLowerCase().trim();
 for(const row of rows) row.hidden=!row.textContent.toLowerCase().includes(q);
 const n=rows.filter(r=>!r.hidden).length;
 document.querySelector('#count').textContent=n+(n===1?' matching job':' matching jobs');
};
</script></body></html>"""


def export(view: dict[str, Any], path: Path) -> None:
    if path.suffix.lower() != ".html":
        raise ValueError("Choose a new .html file for the dashboard.")
    with path.open("x", encoding="utf-8") as file:
        file.write(html_report(view))
