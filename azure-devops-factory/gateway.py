#!/usr/bin/env python3
"""Gateway between the agent containers and Azure DevOps / Amazon Bedrock.

It is all that agents can reach. It runs on the Mac and adds the real credentials, so containers never hold them.
Agents get a signed key that works only here, for one role and one work item.
Everything that isn't explicitly allowed below is refused.

start-canvas.sh starts it and it stops with Canvas. Log: ~/.openhands/factory-gateway.log
"""

import base64
import gzip
import hashlib
import hmac
import http.client
import io
import json
import os
import re
import select
import socket
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit
from urllib.request import Request, urlopen

from common import load_config

CANVAS = "http://127.0.0.1:8000"
HOME = Path.home() / ".openhands"
MAX_BODY = 100 * 1024 * 1024
CRITERIA = "/fields/Microsoft.VSTS.Common.AcceptanceCriteria"
PRIORITY = "/fields/Microsoft.VSTS.Common.Priority"
# Never pass on other headers: Azure DevOps honors e.g. X-HTTP-Method-Override.
FORWARD = ("Content-Type", "Accept", "Git-Protocol")


# --- Keys -----------------------------------------------------------------

def _sign(canvas_key, payload):
    secret = hmac.digest(canvas_key.encode(), b"factory-gateway-v1", "sha256")
    return base64.urlsafe_b64encode(hmac.digest(secret, payload.encode(), "sha256")).decode().rstrip("=")


def make_key(canvas_key, grant, hours=None):
    """A key for one grant, e.g. {"role": "review", "item": 5, "pr": 7, "iteration": 2}."""
    if hours:
        grant = {**grant, "expires": int(time.time() + hours * 3600)}
    payload = base64.urlsafe_b64encode(json.dumps(grant).encode()).decode().rstrip("=")
    return f"{payload}.{_sign(canvas_key, payload)}"


def read_key(canvas_key, key):
    """The grant of a valid key, or None."""
    payload, _, signature = (key or "").partition(".")
    if not hmac.compare_digest(signature.encode(), _sign(canvas_key, payload).encode()):
        return None
    grant = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    return None if grant.get("expires", time.time() + 1) < time.time() else grant


def presented_key(header):
    """The key from a Bearer, Basic (git, curl -u) or AWS signature header."""
    kind, _, value = (header or "").partition(" ")
    if kind == "Bearer":
        return value.strip()
    if kind == "Basic":
        try:
            return base64.b64decode(value).decode().partition(":")[2]
        except ValueError:
            return None
    found = re.search(r"Credential=([^/,\s]+)/", value)
    return found[1] if found else None


# --- Azure DevOps rules ---------------------------------------------------

def hex_number(text):
    """Stricter than int(), which also accepts signs, spaces and 0x."""
    if not re.fullmatch(rb"[0-9a-fA-F]+", text):
        raise ValueError("not a hexadecimal number")
    return int(text, 16)


def pushed_refs(body):
    """(old, new, ref) for each ref in a git push. Raises ValueError on anything unusual."""
    refs, position = [], 0
    while True:
        size = hex_number(body[position:position + 4])
        if size == 0:
            return refs
        if size < 5 or position + size > len(body):
            raise ValueError("malformed push")
        line = body[position + 4:position + size].split(b"\0")[0].decode().rstrip("\n")
        position += size
        if re.fullmatch(r"shallow [0-9a-f]{40}", line):
            continue
        match = re.fullmatch(r"([0-9a-f]{40}) ([0-9a-f]{40}) (refs/\S+)", line)
        if not match:
            raise ValueError("unexpected push command")
        refs.append(match.groups())


def _only(body, *names):
    extra = set(body) - set(names)
    return f"these fields aren't allowed: {', '.join(sorted(extra))}" if extra else None


def _triage_update(grant, changes):
    for change in changes:
        path, value = change.get("path"), change.get("value")
        if set(change) - {"op", "path", "value"}:
            return "unexpected fields in the patch"
        if change.get("op") == "test" and path == "/rev":
            continue
        if change.get("op") not in ("add", "replace"):
            return f"operation {change.get('op')} isn't allowed"
        if path == "/fields/System.Tags":
            if change["op"] != "replace":
                return 'System.Tags needs "replace", because "add" keeps the old tags'
            if value not in grant["tags"]:
                return f"System.Tags must be one of {grant['tags']}"
        elif path == PRIORITY:
            if str(value) not in ("1", "2", "3", "4"):
                return "priority must be 1 to 4"
        elif path not in (CRITERIA, "/fields/System.History"):
            return f"triage can't change {path}"
    return None


def _new_pull_request(grant, body):
    if extra := _only(body, "sourceRefName", "targetRefName", "title", "description", "workItemRefs"):
        return extra
    if body.get("sourceRefName") != f"refs/heads/{grant['branch']}":
        return f"the source must be refs/heads/{grant['branch']}"
    if body.get("targetRefName") != grant["base"]:
        return f"the target must be {grant['base']}"
    if any(set(ref) != {"id"} or str(ref["id"]) != str(grant["item"]) for ref in body.get("workItemRefs") or []):
        return "only this key's work item can be linked, and only by its id"
    return None


def _review_status(grant, body):
    if extra := _only(body, "iterationId", "state", "description", "context"):
        return extra
    if body.get("iterationId") != grant["iteration"]:
        return f"iterationId must be {grant['iteration']}, the one you were asked to review"
    if body.get("state") not in ("succeeded", "failed"):
        return "state must be succeeded or failed"
    context = body.get("context") or {}
    if set(context) != {"genre", "name"} or context["genre"] != "openhands" or context["name"] not in ("tests", "review"):
        return 'context must be genre "openhands" with name "tests" or "review"'
    return None


def refusal(config, grant, method, path, query, body):
    """Why this Azure DevOps request is refused, or None if it is allowed.

    `path` is decoded and starts after the project, e.g. /_apis/wit/workitems/5.
    """
    role, item, pr = grant.get("role"), grant.get("item"), grant.get("pr")
    if role not in ("triage", "developer", "review"):
        return "this key isn't for Azure DevOps"
    if not re.fullmatch(r"(/[\w.$ -]+)+", path, re.ASCII) or any(not part.strip(" .") for part in path[1:].split("/")):
        return "unusual path"

    def at(pattern):
        return re.fullmatch(pattern, path, re.IGNORECASE)

    git = f"/_git/{re.escape(config['repository'])}"
    repo = f"/_apis/git/repositories/{re.escape(config['repository'])}"
    work_item = f"/_apis/wit/workitems/{item}"
    own_pr = f"{repo}/pullrequests/{pr}" if pr else r"(?!)"

    if method == "GET":
        if at(f"{git}/info/refs"):
            service = parse_qs(query).get("service")
            if service == ["git-upload-pack"] or (service == ["git-receive-pack"] and role == "developer"):
                return None
            return "only the developer can push"
        if at(f"{repo}(/(items|refs|commits|diffs|pullrequests)(/.*)?)?") or at(f"{work_item}(/(comments|updates))?"):
            return None
        return "only this repository and this key's work item can be read"

    if method == "POST" and at(f"{git}/git-upload-pack"):
        return None
    if method == "POST" and at(f"{git}/git-receive-pack"):
        if role != "developer":
            return "only the developer can push"
        try:
            refs = pushed_refs(body)
        except ValueError as error:
            return str(error)
        allowed = f"refs/heads/{grant['branch']}"
        if any(ref != allowed or new == "0" * 40 for _, new, ref in refs):
            return f"only {allowed} can be pushed, and not deleted"
        return None

    if method not in ("POST", "PATCH"):
        return f"{role} isn't allowed to do this"
    try:
        data = json.loads(body)
    except ValueError:
        return "the body must be JSON"
    try:
        if role == "triage" and method == "PATCH" and at(work_item):
            return _triage_update(grant, data)
        if role == "developer" and method == "POST":
            if at(f"{repo}/pullrequests") and not pr:
                return _new_pull_request(grant, data)
            if at(rf"{own_pr}/threads/\d+/comments"):
                return _only(data, "content", "parentCommentId", "commentType")
        if role == "developer" and method == "PATCH" and at(own_pr):
            return _only(data, "title", "description")
        if role == "review":
            if method == "POST" and at(f"{own_pr}/statuses"):
                return _review_status(grant, data)
            if method == "POST" and at(f"{own_pr}/threads"):
                return _only(data, "comments", "status", "threadContext", "pullRequestThreadContext")
            if method == "POST" and at(rf"{own_pr}/threads/\d+/comments"):
                return _only(data, "content", "parentCommentId", "commentType")
            if method == "PATCH" and at(rf"{own_pr}/threads/\d+"):
                return _only(data, "status")
    except (AttributeError, KeyError, TypeError):
        return "unexpected body"
    return f"{role} isn't allowed to do this"


# --- Amazon Bedrock -------------------------------------------------------

def aws_headers(aws, host, path, body, now=None):
    """AWS Signature Version 4 for a Bedrock call."""
    now = now or datetime.now(timezone.utc)
    stamp, day, region = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d"), aws["region"]
    headers = {"content-type": "application/json", "host": host, "x-amz-date": stamp}
    if aws.get("session"):
        headers["x-amz-security-token"] = aws["session"]
    names = ";".join(sorted(headers))
    listed = "".join(f"{name}:{headers[name]}\n" for name in sorted(headers))
    request = "\n".join(["POST", quote(quote(path)), "", listed, names, hashlib.sha256(body).hexdigest()])
    scope = f"{day}/{region}/bedrock/aws4_request"
    text = "\n".join(["AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(request.encode()).hexdigest()])
    key = b"AWS4" + aws["secret"].encode()
    for part in (day, region, "bedrock", "aws4_request"):
        key = hmac.digest(key, part.encode(), "sha256")
    signature = hmac.new(key, text.encode(), "sha256").hexdigest()
    headers["authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={aws['id']}/{scope}, SignedHeaders={names}, Signature={signature}"
    )
    return headers


def used_tokens(tail):
    """New input plus output tokens from the end of a Bedrock response. Cached input isn't counted."""
    start = tail.rfind(b'"usage":{')
    if start < 0:
        return 0
    # Streamed responses have binary data after the object, so parse just the object.
    usage, _ = json.JSONDecoder().raw_decode(tail[start + 8:].decode(errors="replace"))
    return sum(usage.get(name, 0) for name in ("inputTokens", "cacheWriteInputTokens", "outputTokens"))


class Budget:
    """Tokens used today, kept in a file so that a restart doesn't reset it."""

    def __init__(self, path, limit):
        self.path, self.limit, self.lock = path, limit, threading.Lock()

    def _today(self):
        try:
            saved = json.loads(self.path.read_text())
        except (OSError, ValueError):
            saved = {}
        day = time.strftime("%Y-%m-%d")
        return saved if saved.get("day") == day else {"day": day, "tokens": 0}

    def exceeded(self):
        with self.lock:
            return self._today()["tokens"] >= self.limit

    def add(self, tokens):
        with self.lock:
            today = self._today()
            today["tokens"] += tokens
            self.path.write_text(json.dumps(today))


# --- Server ---------------------------------------------------------------

class Canvas:
    """Reads the real credentials from Canvas, and keeps them in memory for a minute."""

    def __init__(self, config):
        self.config, self.cache = config, {}

    @property
    def key(self):
        return (HOME / "agent-canvas/api-key.txt").read_text().strip()

    def _get(self, path):
        value, until = self.cache.get(path, (None, 0))
        if until < time.time():
            headers = {"X-Session-API-Key": self.key, "X-Expose-Secrets": "plaintext"}
            with urlopen(Request(CANVAS + path, headers=headers), timeout=20) as response:
                value = response.read().decode()
            self.cache[path] = (value, time.time() + 60)
        return value

    def token(self):
        return self._get(f"/api/settings/secrets/{quote(self.config['token_secret'])}").strip()

    def azure_auth(self):
        return "Basic " + base64.b64encode(f":{self.token()}".encode()).decode()

    def bedrock(self):
        llm = json.loads(self._get(f"/api/profiles/{quote(self.config['bedrock_profile'])}"))["config"]
        return {
            "id": llm["aws_access_key_id"], "secret": llm["aws_secret_access_key"],
            "session": llm.get("aws_session_token"), "region": llm["aws_region_name"],
            "model": llm["model"].removeprefix("bedrock/"),
        }


class Gateway(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 120
    config = canvas = budget = None

    def log_message(self, *args):
        pass

    def note(self, status, detail=""):
        grant = getattr(self, "grant", None) or {}
        who = f"{grant.get('role', '-')} #{grant.get('item', '-')}"
        print(time.strftime("%F %T"), status, who, self.command, self.path.split("?")[0][:200], detail, flush=True)

    def refuse(self, status, reason):
        self.note(status, reason)
        body = json.dumps({"message": f"Factory gateway: {reason}"}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")  # the request body may be unread
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def body(self):
        encoding = self.headers.get("Transfer-Encoding", "").lower()
        if encoding == "chunked":
            parts, total = [], 0
            while size := hex_number(self.rfile.readline(100).split(b";")[0].strip()):
                total += size
                if total > MAX_BODY:
                    raise ValueError("body too large")
                parts.append(self.rfile.read(size))
                self.rfile.readline(10)
            while self.rfile.readline(1000).strip():
                pass
            data = b"".join(parts)
        elif encoding:
            raise ValueError("unsupported transfer encoding")
        else:
            size = int(self.headers.get("Content-Length") or 0)
            if not 0 <= size <= MAX_BODY:
                raise ValueError("body too large")
            data = self.rfile.read(size)
        encoding = self.headers.get("Content-Encoding", "identity").lower()
        if encoding == "gzip":
            # Checked and forwarded unpacked, so both sides see the same bytes.
            data = gzip.GzipFile(fileobj=io.BytesIO(data)).read(MAX_BODY + 1)
            if len(data) > MAX_BODY:
                raise ValueError("body too large")
        elif encoding != "identity":
            raise ValueError("unsupported content encoding")
        return data

    def handle_request(self):
        self.grant = None
        started = False
        try:
            self.grant = read_key(self.canvas.key, presented_key(self.headers.get("Authorization")))
            if not self.grant:
                return self.refuse(401, "missing, invalid or expired key")
            body = self.body()
            url = urlsplit(self.path)
            path = unquote(url.path)
            if path.startswith("/bedrock/"):
                target = self.to_bedrock(path.removeprefix("/bedrock"), body)
            else:
                target = self.to_azure(path, url.query, body)
            if not target:
                return
            host, path, headers = target
            upstream = http.client.HTTPSConnection(host, timeout=600)
            try:
                upstream.request(self.command, path, body=body or None, headers=headers)
                response = upstream.getresponse()  # redirects aren't followed
                started = True
                self.relay(response, bedrock=host.startswith("bedrock"))
            finally:
                upstream.close()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception as error:  # noqa: BLE001 - never leak details to the agent
            self.close_connection = True
            if started:
                self.note("ABORTED", type(error).__name__)
            elif isinstance(error, ValueError):
                self.refuse(400, "malformed request")
            else:
                self.refuse(502, f"internal error ({type(error).__name__})")

    do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = do_OPTIONS = do_HEAD = handle_request

    def do_CONNECT(self):
        """Tunnel to a website listed in allowed_hosts. Agents have no other way to the internet."""
        host, _, port = self.path.rpartition(":")
        if host.lower() not in self.config["allowed_hosts"] or port != "443":
            return self.refuse(403, f"{host} isn't in allowed_hosts in config.json")
        try:
            upstream = socket.create_connection((host, 443), timeout=20)
        except OSError:
            return self.refuse(502, f"can't reach {host}")
        self.note(200)
        self.close_connection = True
        with upstream:
            self.wfile.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            pair = {self.connection: upstream, upstream: self.connection}
            try:
                while ready := select.select(list(pair), [], [], 300)[0]:
                    for source in ready:
                        data = source.recv(65536)
                        if not data:
                            return
                        pair[source].sendall(data)
            except OSError:
                pass

    def to_azure(self, path, query, body):
        prefix = f"/{self.config['organization']}/{self.config['project']}"
        if not path.lower().startswith(prefix.lower() + "/"):
            return self.refuse(403, f"only {prefix} is available")
        rest = path[len(prefix):]
        if reason := refusal(self.config, self.grant, self.command, rest, query, body):
            return self.refuse(403, reason)
        if self.command != "GET":  # a write needs no other options
            query = f"api-version={parse_qs(query).get('api-version', ['7.1'])[0]}" if "/_apis/" in rest else ""
            query = quote(query, safe="=.-")
        headers = {name: self.headers[name] for name in FORWARD if name in self.headers}
        if any("\n" in value or "\r" in value for value in headers.values()):
            raise ValueError("a header continues on the next line")
        headers["Authorization"] = self.canvas.azure_auth()
        return "dev.azure.com", quote(prefix + rest, safe="/$") + (f"?{query}" if query else ""), headers

    def to_bedrock(self, path, body):
        aws = self.canvas.bedrock()
        if self.grant.get("role") != "model" or self.command != "POST":
            return self.refuse(403, "this key can't call the model")
        if path not in (f"/model/{aws['model']}/converse", f"/model/{aws['model']}/converse-stream"):
            return self.refuse(403, f"only {aws['model']} is available")
        if self.budget.exceeded():
            return self.refuse(403, "the daily token limit is used up (max_tokens_per_day in config.json)")
        host = f"bedrock-runtime.{aws['region']}.amazonaws.com"
        return host, quote(path), aws_headers(aws, host, path, body)

    def relay(self, response, bedrock):
        self.send_response(response.status)
        for name in ("Content-Type", "Content-Encoding", "x-amzn-requestid", "x-amzn-errortype", "Retry-After"):
            if value := response.headers.get(name):
                self.send_header(name, value)
        has_body, listening, tail = response.status not in (204, 304), True, b""
        if has_body:
            self.send_header("Transfer-Encoding", "chunked")
        try:
            self.end_headers()
        except OSError:
            listening = False
        while has_body and (chunk := response.read1(65536)):
            tail = (tail + chunk)[-65536:]
            if listening:
                try:
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                except OSError:
                    listening = False
            if not listening and not bedrock:  # a model's answer is read to its end, where its token count is
                break
        # Count before the last write: the agent may have left.
        tokens = used_tokens(tail) if bedrock and response.status == 200 else 0
        if tokens:
            self.budget.add(tokens)
        self.note(response.status, " ".join(filter(None, (
            f"{tokens} tokens" if bedrock else "", "" if listening else "(the agent closed the connection)"))))
        if not listening:
            self.close_connection = True
        elif has_body:
            self.wfile.write(b"0\r\n\r\n")


def main():
    config = load_config()
    Gateway.config, Gateway.canvas = config, Canvas(config)
    Gateway.budget = Budget(HOME / "factory-gateway-usage.json", config["max_tokens_per_day"])
    # Podman reaches the Mac's loopback address, so nothing is exposed to the network.
    server = ThreadingHTTPServer(("127.0.0.1", config["gateway_port"]), Gateway)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(time.strftime("%F %T"), "listening on port", config["gateway_port"], flush=True)
    parent = os.getppid()
    while os.getppid() == parent:  # stop together with Canvas
        time.sleep(1)


if __name__ == "__main__":
    main()
