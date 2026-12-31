#!/usr/bin/env python3
"""Status page: every work item with its phase, agent, running time and cost. Read-only.

It keeps no data of its own: each view is read from Azure DevOps and Canvas. It listens only on
this Mac, on its own port, so the agents can't reach it through the relay.
"""

import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

from common import CHECKS, DONE_STATES, AzureDevOps, has_tag, load_config, problems, still_working
from gateway import CANVAS, HOME, Canvas

BROWSER = CANVAS.replace("127.0.0.1", "localhost")  # the address Canvas is opened with
MERGED_SHOWN = 5
FRESH = 10  # seconds a view is reused, however many tabs are open
NEEDS_YOU, WORKING, WAITING, DONE = "needs you", "working", "waiting", "done"
DOING = {"triage": "Triage", "developer": "Developing", "review": "Reviewing"}


def next_step(config, item, pr, checks, base):
    """(kind, text, step, delivery): what happens next. That step's delivery ends with the last one."""
    if item["fields"]["System.State"] in DONE_STATES or (pr and pr["status"] == "completed"):
        return DONE, "Merged" if pr and pr["status"] == "completed" else "Closed", None, None
    if pr:
        iteration, commit, results = checks
        if pr.get("isDraft"):
            return NEEDS_YOU, "Pull request is a draft", None, None
        if problem := problems(pr, results, base):
            if iteration > config["max_fix_rounds"]:
                return NEEDS_YOU, f"Still {problem} after {config['max_fix_rounds']} fixes", None, None
            return WAITING, f"Waiting for a fix: {problem}", "developer", f":{commit}:{problem}"
        if not all(name in results for name in CHECKS):
            return WAITING, "Waiting for review", "review", commit
        if any(reviewer["vote"] < 0 for reviewer in pr.get("reviewers", [])):
            return NEEDS_YOU, "Someone voted against the pull request", None, None
        return WAITING, "Waiting for merge", "merge", None
    if has_tag(item, config["triage_tag"]):
        return WAITING, "Waiting for triage", "triage", ""
    if has_tag(item, config["ready_tag"]):
        return WAITING, "Waiting for the developer", "developer", ""
    if has_tag(item, config["question_tag"]):
        return NEEDS_YOU, "Answer triage's questions in the description", None, None
    return WAITING, "No factory tag", None, None


def existing(azure, number):
    """The work item, or None if it was deleted. Its pull request may still be there."""
    try:
        return azure.item(number)
    except HTTPError as error:
        if error.code != 404:
            raise


def cost(conversation):
    usage = (conversation.get("stats") or {}).get("usage_to_metrics") or {}
    return sum(metrics.get("accumulated_cost") or 0 for metrics in usage.values())


def row(azure, item, pr, conversations, switched_on):
    """One line of the table."""
    checks = azure.checks(pr) if pr and pr["status"] == "active" else None
    kind, text, step, delivery = next_step(azure.config, item, pr, checks, azure.default_branch)
    mine = [c for c in conversations if c["tags"].get("factoryitem") == str(item["id"])]
    mine.sort(key=lambda c: c["tags"].get("factorystarted", ""), reverse=True)
    running = next(iter(still_working(mine)), None)
    if running:
        kind, text = WORKING, DOING.get(running["tags"].get("factorystep"), "Working")
    elif kind == WAITING and step:
        last = next((c for c in mine if c["tags"].get("factorystep") == step), None)
        if last and step != "review":
            delivery = azure.delivery(item) + delivery
        if last and last["tags"].get("factorydelivery") == delivery:
            if last["execution_status"] in ("idle", "paused"):
                text = f"The {step} agent is paused; the next check continues it"
            else:
                kind, text = NEEDS_YOU, f"The {step} agent stopped without finishing"
        elif step not in switched_on:
            text += " (switched off)"
    return {
        "id": item["id"], "title": item["fields"]["System.Title"], "kind": kind, "text": text,
        "pr": pr and pr["pullRequestId"], "round": checks and checks[0],
        "agent": running or (mine[0] if mine else None), "running": bool(running),
        "cost": sum(map(cost, mine)),
    }


class Factory:
    def __init__(self, config):
        self.config, self.saved = config, Canvas(config)
        self.lock, self.view, self.until = threading.Lock(), None, 0

    def canvas(self, path):
        with urlopen(Request(CANVAS + path, headers={"X-Session-API-Key": self.saved.key}), timeout=20) as r:
            return json.load(r)

    def conversations(self):
        """All conversations in Canvas. start_agents labels the factory's with their work item."""
        found, page = [], ""
        for _ in range(10):
            answer = self.canvas(f"/api/conversations/search?limit=100{page}")
            found += answer["items"]
            if not answer.get("next_page_id"):
                break
            page = f"&page_id={quote(answer['next_page_id'])}"
        return found

    def load(self):
        config = self.config
        azure = AzureDevOps(config, self.saved.token())
        with ThreadPoolExecutor(8) as pool:
            every = pool.submit(self.conversations)
            automations = pool.submit(self.canvas, "/api/automation/v1?limit=100")
            pulls = pool.submit(azure.pull_requests)
            tags = [config[key] for key in ("triage_tag", "ready_tag", "question_tag")]
            items = {i["id"]: i for i in azure.tagged_items(*tags, *config["working_tags"].values())}
            prs = pulls.result()
            merged = sorted((pr["closedDate"], n) for n, pr in prs.items() if pr["status"] == "completed")
            wanted = {n for n, pr in prs.items() if pr["status"] == "active"} | {n for _, n in merged[-MERGED_SHOWN:]}
            for item in pool.map(lambda n: existing(azure, n), wanted - set(items)):
                if item:
                    items[item["id"]] = item
            on = {a["name"].split()[-1]: bool(a.get("enabled")) for a in automations.result()["automations"]
                  if a["name"].startswith("Azure DevOps ")}
            every = every.result()
            ours = [c for c in every if (c.get("tags") or {}).get("factoryitem")]
            switched_on = {name for name, enabled in on.items() if enabled}
            rows = list(pool.map(
                lambda n: row(azure, items[n], prs.get(n), ours, switched_on), items))
        order = [NEEDS_YOU, WORKING, WAITING, DONE]
        rows.sort(key=lambda r: (order.index(r["kind"]), -r["id"]))
        return {
            "rows": rows, "on": on, "agents": len(still_working(every)),
            "repo": azure.repo["webUrl"], "items": f"{azure.org}/{quote(config['project'])}/_workitems/edit/",
        }

    def page(self):
        with self.lock:
            if self.until < time.time():
                self.view = self.load()
                self.until = time.time() + FRESH
            return render(self.config, self.view, self.tokens())

    def tokens(self):
        try:
            usage = json.loads((HOME / "factory-gateway-usage.json").read_text())
        except (OSError, ValueError):
            return 0
        return usage["tokens"] if usage.get("day") == time.strftime("%F") else 0


STYLE = """
:root { color-scheme: light dark; --line: light-dark(#e3e3e3, #333); --soft: light-dark(#666, #a0a0a0);
  --needs: light-dark(#b42318, #ff9b8f); --working: light-dark(#0b6b3a, #6fdc9f); }
body { font: 15px/1.5 system-ui, sans-serif; max-width: 1100px; margin: 40px auto; padding: 0 24px;
  background: light-dark(#fff, #181818); color: light-dark(#1a1a1a, #eee); }
h1 { font-size: 22px; margin: 0 0 4px; } p { color: var(--soft); margin: 0 0 4px; }
.scroll { overflow-x: auto; margin-top: 28px; }
table { width: 100%; border-collapse: collapse; } a { color: inherit; }
th { text-align: left; font-weight: 500; color: var(--soft); }
th, td { padding: 12px 16px 12px 0; border-bottom: 1px solid var(--line); vertical-align: top; }
.n { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
.needs { color: var(--needs); font-weight: 600; } .working { color: var(--working); font-weight: 600; }
.done, .soft { color: var(--soft); }
"""


def ago(started):
    minutes = int((datetime.now(timezone.utc) - datetime.fromisoformat(started)).total_seconds() // 60)
    return f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min"


def link(url, text):
    return f'<a href="{escape(url)}">{escape(text)}</a>'


def render(config, view, tokens):
    lines = []
    for r in view["rows"]:
        agent, spent = '<span class="soft">–</span>', ""
        if r["agent"]:
            labels = r["agent"]["tags"]
            agent = link(f"{BROWSER}/conversations/{r['agent']['id']}", labels.get("factorystep", "agent").capitalize())
            if r["running"] and labels.get("factorystarted"):
                spent = ago(labels["factorystarted"])
            elif not r["running"]:
                agent = f'<span class="soft">last: {agent}</span>'
        pull = link(f"{view['repo']}/pullrequest/{r['pr']}", f"!{r['pr']}") if r["pr"] else ""
        if r["round"] and r["round"] > 1:
            pull += f' <span class="soft">version {r["round"]}</span>'
        money = f"${r['cost']:.2f}" if r["cost"] else ""
        lines.append(
            f'<tr><td>{link(view["items"] + str(r["id"]), "#" + str(r["id"]))} {escape(r["title"])}</td>'
            f'<td class="{r["kind"].split()[0]}">{escape(r["text"])}</td><td>{agent}</td>'
            f'<td class="n">{spent}</td><td>{pull}</td><td class="n">{money}</td></tr>')
    off = [name for name in ("triage", "developer", "review", "merge") if not view["on"].get(name)]
    switches = "All four automations are on" if not off else (
        "All automations are switched off" if len(off) == 4 else f"Switched off: {', '.join(off)}")
    body = "".join(lines) or '<tr><td colspan="6" class="soft">No work items yet. Tag one with ' \
        f'{escape(config["triage_tag"])}.</td></tr>'
    return document(
        f"<p>{switches} · {view['agents']} of {config['max_active_agents']} agents working · "
        f"{tokens:,} of {config['max_tokens_per_day']:,} tokens used today</p>"
        '<div class="scroll"><table><thead><tr><th>Work item</th><th>Phase</th><th>Agent</th>'
        '<th class="n">Running</th><th>Pull request</th><th class="n">Cost</th></tr></thead>'
        f"<tbody>{body}</tbody></table></div>")


def document(content):
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8"><meta http-equiv="refresh" content="15">'
        '<meta name="viewport" content="width=device-width"><title>Factory status</title>'
        f"<style>{STYLE}</style><h1>Factory status</h1>{content}</html>")


class Handler(BaseHTTPRequestHandler):
    factory = port = None

    def log_message(self, *args):
        pass

    def do_GET(self):
        # Only these names: another website must not read the page through a DNS trick.
        if self.headers.get("Host") not in (f"localhost:{self.port}", f"127.0.0.1:{self.port}"):
            return self.send_error(403)
        if self.path != "/":
            return self.send_error(404)
        status = 200
        try:
            page = self.factory.page()
        except (Exception, SystemExit) as error:  # noqa: BLE001 - e.g. Canvas is still starting
            print(time.strftime("%F %T"), "status page:", type(error).__name__, error, flush=True)
            status, page = 503, document(
                f"<p>Can't read Canvas or Azure DevOps right now ({type(error).__name__}). Trying again shortly.</p>")
        data = page.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(data)


def main():
    config = load_config()
    Handler.factory, Handler.port = Factory(config), config["status_port"]
    server = ThreadingHTTPServer(("127.0.0.1", Handler.port), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(time.strftime("%F %T"), f"status page on http://localhost:{Handler.port}", flush=True)
    parent = os.getppid()
    while os.getppid() == parent:  # stop together with Canvas
        time.sleep(1)


if __name__ == "__main__":
    main()
