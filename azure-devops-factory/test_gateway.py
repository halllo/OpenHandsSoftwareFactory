"""Offline tests for the gateway: what agents may do with their key, and what is refused."""

import http.client
import json
import socket
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import gateway
from gateway import make_key, presented_key, read_key, refusal, used_tokens

CONFIG = json.loads(Path(__file__).with_name("config.json").read_text())
REPO = f"/_apis/git/repositories/{CONFIG['repository']}"
GIT = f"/_git/{CONFIG['repository']}"
ITEM = "/_apis/wit/workitems/5"
TRIAGE = {"role": "triage", "item": 5, "tags": ["openhands-ready", "openhands-question"]}
BUILD = {"role": "developer", "item": 5, "branch": "openhands/wi-5", "base": "refs/heads/main"}
FIX = {**BUILD, "pr": 7}
REVIEW = {"role": "review", "item": 5, "pr": 7, "iteration": 2}
MODEL = {"role": "model"}
A, B, ZERO = "a" * 40, "b" * 40, "0" * 40


def push(*refs):
    lines = [f"{old} {new} {ref}" for old, new, ref in refs]
    lines[0] += "\0 report-status side-band-64k"
    return b"".join(b"%04x%s" % (len(line) + 4, line.encode()) for line in lines) + b"0000PACK..."


def patch(path, value, op="add"):
    return [{"op": "test", "path": "/rev", "value": 1}, {"op": op, "path": f"/fields/{path}", "value": value}]


NEW_PR = {"sourceRefName": "refs/heads/openhands/wi-5", "targetRefName": "refs/heads/main",
          "title": "t", "description": "d", "workItemRefs": [{"id": "5"}]}
STATUS = {"iterationId": 2, "state": "succeeded", "description": "d",
          "context": {"genre": "openhands", "name": "review"}}
COMMENT = {"content": "x", "parentCommentId": 1, "commentType": "text"}


class RulesTest(unittest.TestCase):
    def check(self, cases, allowed):
        for grant, method, path, body, *query in cases:
            body = body if isinstance(body, bytes) else json.dumps(body).encode()
            with self.subTest(role=grant.get("role"), request=f"{method} {path}", body=body[:120]):
                reason = refusal(CONFIG, grant, method, path, query[0] if query else "", body)
                (self.assertIsNone if allowed else self.assertTrue)(reason)

    def test_allows_what_each_role_needs(self):
        everyone = [
            (grant, *request) for grant in (TRIAGE, BUILD, FIX, REVIEW) for request in (
                ("GET", ITEM, b""),
                ("GET", REPO, b""),
                ("GET", f"{REPO}/pullRequests/7/threads", b""),
                ("GET", f"{GIT}/info/refs", b"", "service=git-upload-pack"),
                ("POST", f"{GIT}/git-upload-pack", b"0000"),
            )
        ]
        self.check(everyone + [
            (TRIAGE, "PATCH", ITEM, patch("System.Tags", "openhands-ready", "replace")),
            (TRIAGE, "PATCH", ITEM, patch("Microsoft.VSTS.Common.Priority", 3)),
            (TRIAGE, "PATCH", ITEM, patch("System.History", "why")),
            (BUILD, "GET", f"{GIT}/info/refs", b"", "service=git-receive-pack"),
            (BUILD, "POST", f"{GIT}/git-receive-pack", push((ZERO, A, "refs/heads/openhands/wi-5"))),
            (BUILD, "POST", f"{GIT}/git-receive-pack", b"0000"),  # git probes with this
            (BUILD, "POST", f"{REPO}/pullrequests", NEW_PR),
            (FIX, "POST", f"{REPO}/pullrequests/7/threads/1/comments", COMMENT),
            (FIX, "PATCH", f"{REPO}/pullrequests/7", {"title": "t", "description": "d"}),
            (REVIEW, "POST", f"{REPO}/pullrequests/7/statuses", STATUS),
            (REVIEW, "POST", f"{REPO}/pullrequests/7/threads", {"status": "active", "comments": [COMMENT]}),
            (REVIEW, "PATCH", f"{REPO}/pullrequests/7/threads/1", {"status": "fixed"}),
        ], allowed=True)

    def test_nobody_can_merge_vote_or_leave_the_task(self):
        everyone = [
            (grant, *request) for grant in (TRIAGE, BUILD, FIX, REVIEW, MODEL, {}) for request in (
                ("PATCH", f"{REPO}/pullrequests/7", {"status": "completed"}),
                ("PATCH", f"{REPO}/pullrequests/7", {"autoCompleteSetBy": {"id": "x"}}),
                ("PATCH", f"{REPO}/pullrequests/7", {"description": "d", "status": "completed"}),
                ("PATCH", f"{REPO}/pullrequests/8", {"description": "d"}),
                ("PUT", f"{REPO}/pullrequests/7/reviewers/me", {"vote": 10}),
                ("DELETE", REPO, b""),
                ("POST", f"{REPO}/pushes", {}),
                ("POST", f"{REPO}/refs", []),
                ("POST", "/_apis/wit/wiql", {"query": "SELECT"}),
                ("GET", "/_apis/wit/workitems/6", b""),
                ("GET", "/_apis/wit/workitems/55", b""),
                ("GET", "/_apis/wit/workitems", b"", "ids=6"),
                ("GET", "/_apis/git/repositories", b""),
                ("GET", "/_apis/git/repositories/other/items", b""),
                ("GET", "/_git/other/info/refs", b"", "service=git-upload-pack"),
                ("GET", "/_apis/policy/configurations", b""),
                ("GET", f"{REPO}/../other/items", b""),
                ("GET", f"{REPO}//items", b""),
                ("GET", f"{REPO}/.. /other", b""),
                ("GET", f"{REPO}/items%2f..", b""),
            )
        ]
        self.check(everyone, allowed=False)

    def test_triage_changes_only_its_fields(self):
        self.check([
            (TRIAGE, "PATCH", ITEM, patch("System.State", "Closed")),
            (TRIAGE, "PATCH", ITEM, patch("System.Tags", "anything", "replace")),
            (TRIAGE, "PATCH", ITEM, patch("System.Tags", "openhands-ready", "add")),
            (TRIAGE, "PATCH", ITEM, patch("Microsoft.VSTS.Common.Priority", 9)),
            (TRIAGE, "PATCH", ITEM, [{"op": "add", "path": "/relations/-", "value": {}}]),
            (TRIAGE, "PATCH", ITEM, [{"op": "remove", "path": "/fields/System.Tags"}]),
            (TRIAGE, "PATCH", ITEM, {"not": "a list"}),
            (TRIAGE, "PATCH", "/_apis/wit/workitems/6", patch("System.History", "x")),
            (BUILD, "PATCH", ITEM, patch("System.History", "x")),
            (REVIEW, "PATCH", ITEM, patch("System.History", "x")),
        ], allowed=False)

    def test_pushes_only_to_the_own_branch(self):
        path = f"{GIT}/git-receive-pack"
        own = (ZERO, A, "refs/heads/openhands/wi-5")
        self.check([
            (BUILD, "POST", path, push((A, B, "refs/heads/main"))),
            (BUILD, "POST", path, push(own, (A, B, "refs/heads/main"))),
            (BUILD, "POST", path, push((A, B, "refs/heads/openhands/wi-55"))),
            (BUILD, "POST", path, push((ZERO, A, "refs/tags/v1"))),
            (BUILD, "POST", path, push((A, ZERO, "refs/heads/openhands/wi-5"))),
            (BUILD, "POST", path, b"zzzz"),
            (BUILD, "POST", path, push(own).replace(b"00", b"0x", 1)),
            (BUILD, "POST", path, b"00ff" + b"x"),
            (BUILD, "POST", path, b""),
            (TRIAGE, "POST", path, push(own)),
            (REVIEW, "POST", path, push(own)),
            (REVIEW, "GET", f"{GIT}/info/refs", b"", "service=git-receive-pack"),
            (REVIEW, "GET", f"{GIT}/info/refs", b"", "service=git-upload-pack&service=git-receive-pack"),
        ], allowed=False)

    def test_pull_requests_are_limited(self):
        path = f"{REPO}/pullrequests"
        self.check([
            (BUILD, "POST", path, {**NEW_PR, "sourceRefName": "refs/heads/other"}),
            (BUILD, "POST", path, {**NEW_PR, "targetRefName": "refs/heads/release"}),
            (BUILD, "POST", path, {**NEW_PR, "workItemRefs": [{"id": "6"}]}),
            (BUILD, "POST", path, {**NEW_PR, "workItemRefs": [{"id": "5", "Id": "6"}]}),
            (BUILD, "POST", path, {**NEW_PR, "workItemRefs": [{"id": "5", "url": "https://x/6"}]}),
            (BUILD, "POST", path, {**NEW_PR, "autoCompleteSetBy": {"id": "x"}}),
            (BUILD, "POST", path, {**NEW_PR, "reviewers": [{"vote": 10}]}),
            (FIX, "POST", path, NEW_PR),
            (REVIEW, "POST", path, NEW_PR),
        ], allowed=False)

    def test_only_review_reports_results_and_only_for_its_commit(self):
        path = f"{REPO}/pullrequests/7/statuses"
        self.check([
            (BUILD, "POST", path, STATUS),
            (FIX, "POST", path, STATUS),
            (TRIAGE, "POST", path, STATUS),
            (REVIEW, "POST", path, {**STATUS, "iterationId": 3}),
            (REVIEW, "POST", path, {k: v for k, v in STATUS.items() if k != "iterationId"}),
            (REVIEW, "POST", path, {**STATUS, "context": {"genre": "ci", "name": "build"}}),
            (REVIEW, "POST", f"{REPO}/pullrequests/8/statuses", STATUS),
            (REVIEW, "POST", f"{REPO}/pullrequests/77/threads", {"comments": []}),
            (FIX, "POST", f"{REPO}/pullrequests/8/threads/1/comments", COMMENT),
            (FIX, "PATCH", f"{REPO}/pullrequests/7/threads/1", {"status": "fixed"}),
        ], allowed=False)


class KeyTest(unittest.TestCase):
    def test_round_trip_and_tampering(self):
        key = make_key("canvas", REVIEW, hours=1)
        self.assertEqual(read_key("canvas", key)["pr"], 7)
        payload, signature = key.split(".")
        forged = make_key("other", {**REVIEW, "role": "developer"}).split(".")[0]
        for bad in (None, "", ".", payload, f"{payload}.", f"{forged}.{signature}", key[:-1], key + "x", "ü.ü"):
            with self.subTest(bad):
                self.assertIsNone(read_key("canvas", bad))
        self.assertIsNone(read_key("other", key))

    def test_expires(self):
        self.assertIsNone(read_key("c", make_key("c", {"expires": time.time() - 1})))

    def test_accepts_the_headers_clients_send(self):
        self.assertEqual(presented_key("Bearer k.1"), "k.1")
        self.assertEqual(presented_key("Basic OmsuMQ=="), "k.1")
        self.assertEqual(presented_key("AWS4-HMAC-SHA256 Credential=k.1/2026/eu/bedrock/aws4_request, X"), "k.1")
        self.assertIsNone(presented_key(None))


class WebsiteTest(unittest.TestCase):
    def test_only_listed_websites_on_https(self):
        class Fake(gateway.Gateway):
            def __init__(self, path):
                self.config, self.path, self.answers = {"allowed_hosts": ["ok.example"]}, path, []
                self.do_CONNECT()

            def refuse(self, status, reason):
                self.answers.append(status)

        with mock.patch.object(gateway.socket, "create_connection", side_effect=OSError) as connect:
            for path in ("evil.example:443", "ok.example.evil:443", "x.ok.example:443", "ok.example:22", "ok.example", ""):
                self.assertEqual(Fake(path).answers, [403], path)
            connect.assert_not_called()
            self.assertEqual(Fake("OK.example:443").answers, [502])  # allowed, but unreachable here
            connect.assert_called_once()


class Upstream(BaseHTTPRequestHandler):
    """Stands in for Azure DevOps and Bedrock."""

    protocol_version, seen, answer = "HTTP/1.1", [], b"{}"

    def log_message(self, *args):
        pass

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        self.seen.append((self.path, dict(self.headers), self.rfile.read(size)))
        self.send_response(200)
        self.send_header("Content-Length", str(len(self.answer)))
        self.end_headers()
        self.wfile.write(self.answer)

    do_GET = do_PATCH = do_POST


class HttpTest(unittest.TestCase):
    """Real requests through the gateway to a fake server."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.budget = gateway.Budget(Path(folder.name) / "usage.json", 1000)
        canvas = SimpleNamespace(key="c", azure_auth=lambda: "Basic real", bedrock=lambda: {
            "id": "A", "secret": "s", "session": None, "region": "eu", "model": "m"})
        settings = {"config": CONFIG, "canvas": canvas, "budget": self.budget}
        self.upstream = self.serve(type("Up", (Upstream,), {"seen": []}))
        self.port = self.serve(type("G", (gateway.Gateway,), settings)).server_port
        target = f"127.0.0.1:{self.upstream.server_port}"
        plain = lambda host, timeout: http.client.HTTPConnection(target, timeout=timeout)  # noqa: E731
        for patcher in (mock.patch.object(gateway.http.client, "HTTPSConnection", plain), mock.patch("builtins.print")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def serve(self, handler):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def send(self, grant, method, path, body=b"", *headers):
        """Raw, because http.client wouldn't send some of these. Returns the whole answer."""
        lines = [f"{method} {path} HTTP/1.1", "Host: g", f"Authorization: Bearer {make_key('c', grant)}", "Connection: close"]
        if not any(h.startswith("Transfer-Encoding") for h in headers):
            lines.append(f"Content-Length: {len(body)}")
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as connection:
            connection.sendall("\r\n".join([*lines, *headers, "", ""]).encode() + body)
            return b"".join(iter(lambda: connection.recv(65536), b""))

    def azure(self, path):
        return f"/{CONFIG['organization']}/{CONFIG['project']}{path}"

    def test_replaces_the_key_and_drops_other_headers_and_options(self):
        body = json.dumps(patch("System.History", "x")).encode()
        answer = self.send(TRIAGE, "PATCH", self.azure(ITEM) + "?bypassRules=true&api-version=7.1", body,
                           "X-HTTP-Method-Override: DELETE", "Cookie: a=b", "Content-Type: application/json-patch+json")
        self.assertIn(b" 200 ", answer)
        (path, headers, sent), = self.upstream.RequestHandlerClass.seen
        self.assertEqual((path, sent), (self.azure(ITEM) + "?api-version=7.1", body))
        self.assertEqual(headers["Authorization"], "Basic real")
        self.assertEqual(headers["Content-Type"], "application/json-patch+json")
        self.assertFalse({"X-HTTP-Method-Override", "Cookie"} & set(headers))

    def test_malformed_requests_never_arrive(self):
        chunked = "Transfer-Encoding: chunked"
        for body, *headers in ((b"-1\r\nxx", chunked), (b"0x2\r\nxx\r\n0\r\n\r\n", chunked), (b"", "Transfer-Encoding: x"),
                               (b"", "Accept: a\r\n X-HTTP-Method-Override: DELETE")):
            with self.subTest(body=body, headers=headers):
                self.assertIn(b" 400 ", self.send(TRIAGE, "GET", self.azure(ITEM), body, *headers))
        self.assertIn(b" 401 ", self.send({"expires": 1}, "GET", self.azure(ITEM)))
        self.assertIn(b" 403 ", self.send(TRIAGE, "GET", "/other/project" + ITEM))
        self.assertEqual(self.upstream.RequestHandlerClass.seen, [])

    def test_explains_a_refused_method(self):
        self.assertIn(b"triage isn't allowed to do this", self.send(TRIAGE, "DELETE", self.azure(REPO)))

    def test_accepts_a_chunked_push(self):
        body = push((ZERO, A, "refs/heads/openhands/wi-5"))
        chunks = b"%X;x=1\r\n%s\r\n0\r\n\r\n" % (len(body), body)
        self.assertIn(b" 200 ", self.send(BUILD, "POST", self.azure(f"{GIT}/git-receive-pack"), chunks, "Transfer-Encoding: chunked"))
        self.assertEqual(self.upstream.RequestHandlerClass.seen[0][2], body)

    def test_the_model_needs_its_key_and_budget(self):
        self.upstream.RequestHandlerClass.answer = b'{"usage":{"inputTokens":600,"outputTokens":400}}'
        self.assertIn(b" 403 ", self.send(BUILD, "POST", "/bedrock/model/m/converse", b"{}"))
        self.assertIn(b" 403 ", self.send(MODEL, "POST", "/bedrock/model/other/converse", b"{}"))
        self.assertIn(b"inputTokens", self.send(MODEL, "POST", "/bedrock/model/m/converse", b"{}"))
        self.assertIn(b"daily token limit", self.send(MODEL, "POST", "/bedrock/model/m/converse", b"{}"))

    def test_counts_tokens_even_if_the_agent_leaves(self):
        class Gone(gateway.Gateway):
            def __init__(self, budget):  # no connection: only relay is tested
                self.budget, self.noted = budget, []
                self.wfile = mock.Mock(write=mock.Mock(side_effect=BrokenPipeError))
                self.request_version, self.requestline, self.close_connection = "HTTP/1.1", "", False

            def note(self, status, detail=""):
                self.noted.append(detail)

        chunks = [b"x" * 10, b'"usage":{"inputTokens":7,"outputTokens":5}', b""]
        gone = Gone(self.budget)
        gone.relay(SimpleNamespace(status=200, headers={}, read1=lambda _: chunks.pop(0)), bedrock=True)
        self.assertEqual(json.loads(self.budget.path.read_text())["tokens"], 12)
        self.assertEqual(gone.noted, ["12 tokens (the agent closed the connection)"])
        self.assertTrue(gone.close_connection)


class BedrockTest(unittest.TestCase):
    def test_signature_matches_the_aws_sdk(self):
        # Expected value computed with botocore for the same input.
        aws = {"id": "AKID", "secret": "secret", "region": "eu-central-1"}
        headers = gateway.aws_headers(aws, "h.example", "/model/a:0/converse", b"{}",
                                      datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc))
        self.assertEqual(headers["authorization"].rpartition("Signature=")[2], "48c74a405b788cde564431e631a4886e92335df9de428779f2149545c164c1bd")

    def test_counts_tokens_from_plain_and_streamed_responses(self):
        usage = (b'"usage":{"cacheReadInputTokens":900,"cacheWriteInputTokens":3,"inputTokens":10,'
                 b'"outputTokens":5,"serverToolUsage":{},"totalTokens":918}}')
        self.assertEqual(used_tokens(b'{"output":{},' + usage), 18)
        self.assertEqual(used_tokens(b"\x00\x0b:event-type{" + usage + b"\xdeS\x81\xba"), 18)
        self.assertEqual(used_tokens(b"nothing"), 0)

    def test_budget_survives_a_restart_and_resets_daily(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "usage.json"
            gateway.Budget(path, 100).add(100)
            self.assertTrue(gateway.Budget(path, 100).exceeded())
            path.write_text('{"day": "2000-01-01", "tokens": 100}')
            self.assertFalse(gateway.Budget(path, 100).exceeded())


if __name__ == "__main__":
    unittest.main()
