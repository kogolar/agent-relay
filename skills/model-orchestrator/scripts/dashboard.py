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
import sys
from typing import Any

from job_state import ACTIVE
from performance import recent_jobs


def snapshot(limit: int, cooldowns: dict[str, dict[str, Any]], *, live: bool = False,
             selected: str | None = None) -> dict[str, Any]:
    jobs = recent_jobs()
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
        provider = job.get("provider", "pending")
        providers[provider] += 1
        seconds = job.get("elapsed_seconds", 0)
        if state in ACTIVE:
            seconds = (now - datetime.fromisoformat(job["started_at"])).total_seconds()
        rows.append((job["job_id"], job.get("task", "—"), job.get("model", "—"),
                     job.get("effort", "—"), state, str(len(job.get("attempts", []))),
                     f"{max(seconds, 0):.1f}s", job.get("stop_reason") or "—"))
    stamp = now.strftime("%Y-%m-%d %H:%M:%S UTC" if live else "%Y-%m-%d %H:%M UTC")
    view = {"stamp": stamp, "total": len(jobs),
            "counts": {name: counts[name] for name in ("Active", "For review", "Accepted", "Stopped")},
            "providers": dict(providers), "cooldowns": sorted(cooldowns), "rows": rows[:limit]}
    if live:
        view["followed"] = next((row for row in rows[limit:] if row[0] == selected), None)
        view["activity"] = {
            job["job_id"]: activity_events(job) for index, job in enumerate(jobs)
            if index < limit or job["job_id"] == selected
        }
    return view


def activity_events(job: dict[str, Any]) -> list[dict[str, Any]]:
    events = job.get("activity") or [{
        "at": job.get("updated_at", job["started_at"]), "status": job["status"],
        "phase": job.get("phase"), "model": job.get("model"), "attempts": len(job.get("attempts", [])),
    }]
    return [{key: event.get(key) for key in ("at", "status", "phase", "model", "attempts")} for event in events]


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


def html_report(view: dict[str, Any], *, live: bool = False) -> str:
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
input,select{background:white;border:1px solid #b5c8c0;border-radius:8px;padding:10px;font:inherit;width:min(100%,360px)}
.activity{background:white;border:1px solid #d5dfdc;border-radius:14px;padding:18px;margin-top:24px}
.activity h2{margin-top:0}.activity ol{max-height:17rem;overflow:auto;padding-left:28px;overflow-wrap:anywhere}
.activity li{padding:4px 0}.activity label{margin-right:8px}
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
<header><div><b>MODEL ORCHESTRATOR</b><h1>Job overview</h1></div><small id="stamp">{"Live · " if live else "Local snapshot · "}{view['stamp']}</small></header>
<div class="grid">{cards}</div>
<ul id="providers">{providers}</ul>
<p id="cooldowns">Providers on cooldown · {escape(', '.join(view['cooldowns']) or 'none')}</p>
{LIVE_ACTIVITY if live else ""}
<section><h2>{"Active and recent jobs" if live else "Recent jobs"}</h2><input id="filter" type="search" aria-label="Filter jobs" placeholder="Filter by model, ID or status"></section>
<p id="count" aria-live="polite">{len(body)} of {view['total']} jobs</p>
<div class="table" tabindex="0"><table><thead><tr>{headers}</tr></thead><tbody>{''.join(body)}</tbody></table></div>
""" + """</main><script>
const search=document.querySelector('#filter'), table=document.querySelector('tbody');
let rows=[...table.rows], total=Number(document.querySelector('#count').textContent.split(' of ')[1]);
for(const row of rows) row.cells[0].tabIndex=0;
function filterJobs(){
 const q=search.value.toLowerCase().trim();
 for(const row of rows) row.hidden=!row.textContent.toLowerCase().includes(q);
 const n=rows.filter(r=>!r.hidden).length;
 const count=q?n+(n===1?' matching job':' matching jobs'):`${n} of ${total} jobs`;
 const label=document.querySelector('#count');
 if(label.textContent!==count) label.textContent=count;
}
search.addEventListener('input', filterJobs);
""" + (LIVE_SCRIPT if live else "") + "</script></body></html>"


LIVE_ACTIVITY = """<div class="activity">
<h2>Activity log</h2>
<label for="job">Job</label><select id="job" disabled><option value="">Loading jobs…</option></select>
<p id="activity-message" role="status">Connecting to the dashboard…</p>
<ol id="activity"></ol>
</div>"""


LIVE_SCRIPT = """
const jobSelect=document.querySelector('#job');
const activityList=document.querySelector('#activity');
const activityMessage=document.querySelector('#activity-message');
const stamp=document.querySelector('#stamp');
const labels=[...document.querySelectorAll('th')].map(cell=>cell.textContent);
const cards=[...document.querySelectorAll('.grid strong')];
let view, jobOptions='', shownActivity='';

function showActivity(){
 const events=view.activity[jobSelect.value] || [];
 const activity=JSON.stringify(events);
 if(activity!==shownActivity){
  activityList.replaceChildren(...events.map(event=>{
   const entry=document.createElement('li');
   const details=[event.at, event.status.replaceAll('_',' ')];
   if(event.phase && ['running','verifying'].includes(event.status)) details.push(event.phase);
   if(event.model) details.push(event.model);
   if(event.attempts) details.push(`Attempts recorded: ${event.attempts}`);
   entry.textContent=details.join(' · ');
   return entry;
  }));
  activityList.scrollTop=activityList.scrollHeight;
  shownActivity=activity;
 }
 activityMessage.textContent=events.length?'':'No jobs to follow.';
}
jobSelect.addEventListener('change', showActivity);

function showDashboard(next){
 const jobs=next.followed?[...next.rows,next.followed]:next.rows;
 const options=JSON.stringify(jobs.map(([id, task, model])=>[id, task, model]));
 if(options!==jobOptions){
  const selection=jobSelect.value;
  const choices=jobs.map(([id, task, model])=>new Option(`${task} · ${model} · ${id}`, id));
  jobSelect.replaceChildren(...(choices.length?choices:[new Option('No jobs available', '')]));
  if(choices.some(option=>option.value===selection)) jobSelect.value=selection;
  jobSelect.disabled=!choices.length;
  jobOptions=options;
 }
 view=next;
 const previous=new Map(rows.map(row=>[row.cells[0].textContent,row]));
 next.rows.forEach((values,index)=>{
  const row=previous.get(values[0]) || table.insertRow();
  previous.delete(values[0]);
  values.forEach((value,i)=>{
   const cell=row.cells[i] || row.insertCell();
   cell.dataset.label=labels[i];
   if(cell.textContent!==value) cell.textContent=value;
  });
  row.cells[0].tabIndex=0;
  if(table.rows[index]!==row) table.insertBefore(row,table.rows[index]);
 });
 for(const row of previous.values()) row.remove();
 rows=[...table.rows];
 total=next.total;
 Object.values(next.counts).forEach((value,i)=>cards[i].textContent=value);
 const providers=document.querySelector('#providers');
 providers.replaceChildren(...Object.entries(next.providers).sort().map(([name,count])=>{
  const item=document.createElement('li'), meter=document.createElement('meter');
  meter.max=total;
  meter.value=count;
  item.append(name,meter,String(count));
  return item;
 }));
 document.querySelector('#cooldowns').textContent='Providers on cooldown · '+(next.cooldowns.join(', ') || 'none');
 stamp.textContent='Live · '+next.stamp;
 filterJobs();
 showActivity();
}

async function refresh(){
 try{
  const query=jobSelect.value?'?job='+encodeURIComponent(jobSelect.value):'';
  const response=await fetch('/api/dashboard'+query,{cache:'no-store'});
  if(!response.ok) throw new Error('Dashboard request failed');
  showDashboard(await response.json());
 }catch{
  stamp.textContent='Updates unavailable';
  activityMessage.textContent='Could not refresh. The dashboard will try again.';
 }finally{
  setTimeout(refresh,2000);
 }
}
refresh();
"""


def live_server(limit: int, load_cooldowns: Callable[[], dict[str, dict[str, Any]]]) -> ThreadingHTTPServer:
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
            if (self.headers.get_all("Host") != [host]
                    or self.headers.get("Origin") not in (None, f"http://{host}")
                    or (api and self.headers.get("Sec-Fetch-Site") not in (None, "same-origin"))):
                self.respond(403, "text/plain", "Open the dashboard from the URL printed in your terminal.")
                return
            if self.path != "/" and not api:
                self.respond(404, "text/plain", "Dashboard page not found.")
                return
            try:
                view = snapshot(limit, load_cooldowns(), live=True, selected=api[1] if api else None)
            except (OSError, ValueError, KeyError, TypeError):
                print("Dashboard could not read local job state.", file=sys.stderr)
                self.respond(500, "text/plain", "Could not read local job state.")
                return
            if self.path == "/":
                self.respond(200, "text/html", html_report(view, live=True))
            else:
                self.respond(200, "application/json", json.dumps(view))

    return ThreadingHTTPServer(("127.0.0.1", 0), DashboardHandler)


def serve(limit: int, load_cooldowns: Callable[[], dict[str, dict[str, Any]]]) -> None:
    with live_server(limit, load_cooldowns) as server:
        print(f"Live dashboard: http://127.0.0.1:{server.server_port}/  (Ctrl+C to stop)", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return


def export(view: dict[str, Any], path: Path) -> None:
    if path.suffix.lower() != ".html":
        raise ValueError("Choose a new .html file for the dashboard.")
    with path.open("x", encoding="utf-8") as file:
        file.write(html_report(view))
