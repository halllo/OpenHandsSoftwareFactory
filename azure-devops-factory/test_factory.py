"""Offline tests for the decisions that matter: what gets merged, fixed and reviewed.

Run: python3 -m unittest (from this folder)
"""

import io
import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError

import common
import developer
import merge
import review
import triage
from common import AzureDevOps

CONFIG = json.loads(Path(__file__).with_name("config.json").read_text())
PASSED = {"review": "succeeded", "tests": "succeeded"}


def pull(**changes):
    return {
        "pullRequestId": 7, "title": "t", "status": "active", "mergeStatus": "succeeded",
        "lastMergeSourceCommit": {"commitId": "new"}, "reviewers": [], **changes,
    }


class Fake(AzureDevOps):
    def __init__(self, pr, results=(), iteration=2, commit="new", items=()):
        self.config, self.failures, self.pr, self.items = CONFIG, [], pr, list(items)
        self.results, self.iteration, self.commit = dict(results), iteration, commit
        self.repo = {"id": "r", "defaultBranch": "refs/heads/main", "remoteUrl": "https://x@dev.azure.com/r"}
        self.repo_api = self.base = self.org = "https://api"
        self.default_branch = "main"

    def pull_requests(self):
        return {5: self.pr} if self.pr else {}

    def checks(self, pr):
        return self.iteration, self.commit, self.results

    def item(self, item_id):
        return {"id": item_id, "rev": 1, "fields": {"System.WorkItemType": "Task", "System.Title": "T"}}

    def tagged_items(self, *tags, closed=False):
        return self.items

    def content_revision(self, item):
        return item["rev"]


def started(module, azure):
    with patch.object(module, "start_agents") as start:
        module.run(azure)
    return start.call_args.args[1]


class MergeTest(unittest.TestCase):
    def test_merges_only_when_everything_passed(self):
        self.assertIsNone(merge.blocker(Fake(pull(), PASSED), pull()))

    def test_refuses_otherwise(self):
        cases = {
            "no review": (pull(), {}),
            "tests only": (pull(), {"tests": "succeeded"}),
            "review failed": (pull(), {**PASSED, "review": "failed"}),
            "pending": (pull(), {**PASSED, "tests": "pending"}),
            "draft": (pull(isDraft=True), PASSED),
            "rejected": (pull(reviewers=[{"vote": 10}, {"vote": -10}]), PASSED),
            "waiting for author": (pull(reviewers=[{"vote": -5}]), PASSED),
            "conflicts": (pull(mergeStatus="conflicts"), PASSED),
            "newer commit": (pull(lastMergeSourceCommit={"commitId": "old"}), PASSED),
        }
        for name, (pr, results) in cases.items():
            with self.subTest(name):
                self.assertTrue(merge.blocker(Fake(pr, results), pr))

    def test_results_for_an_older_commit_do_not_count(self):
        def status(number, iteration, state="succeeded"):
            return {"id": number, "iterationId": iteration, "state": state,
                    "context": {"genre": "openhands", "name": "review"}}

        azure = Fake(pull())
        answers = {
            "iterations": [{"id": 1, "sourceRefCommit": {"commitId": "old"}},
                           {"id": 2, "sourceRefCommit": {"commitId": "new"}}],
            "statuses": [status(1, 1)],
        }
        azure.call = lambda url, *a, **k: {"value": answers[url.rsplit("/", 1)[1]]}
        self.assertEqual(AzureDevOps.checks(azure, pull()), (2, "new", {}))
        answers["statuses"] = [status(3, 2, "failed"), status(2, 2)]
        self.assertEqual(AzureDevOps.checks(azure, pull())[2], {"review": "failed"})


class AgentTest(unittest.TestCase):
    def test_developer_fixes_failed_review(self):
        work = started(developer, Fake(pull(), {**PASSED, "review": "failed"}))
        self.assertEqual([w[2] for w in work], ["5:1:new:failed review"])

    def test_developer_resolves_conflicts(self):
        work = started(developer, Fake(pull(mergeStatus="conflicts"), PASSED))
        self.assertEqual([w[2] for w in work], ["5:1:new:conflicts with main"])

    def test_developer_leaves_passed_and_unreviewed_alone(self):
        self.assertEqual(started(developer, Fake(pull(), PASSED)), [])
        self.assertEqual(started(developer, Fake(pull(), {})), [])

    def test_developer_stops_after_the_last_round(self):
        azure = Fake(pull(), {"review": "failed"}, iteration=CONFIG["max_fix_rounds"] + 1)
        self.assertEqual(started(developer, azure), [])

    def test_developer_starts_only_items_without_a_pull_request(self):
        items = [Fake(None).item(5), Fake(None).item(6)]
        work = started(developer, Fake(pull(), PASSED, items=items))
        self.assertEqual([(w[0], w[2]) for w in work], [("#6", "6:1")])

    def test_developer_waits_for_triage(self):
        item = Fake(None).item(6)
        item["fields"]["System.Tags"] = "openhands-ready; OpenHands-Triage"
        self.assertEqual(started(developer, Fake(None, items=[item])), [])

    def test_agents_see_the_repro_steps_of_a_bug(self):
        item = Fake(None).item(6)
        self.assertIn("Description:\n(none)", common.describe(item))
        item["fields"]["Microsoft.VSTS.TCM.ReproSteps"] = "<div>Press =</div>"
        self.assertIn("Description:\nPress =", common.describe(item))

    def test_review_covers_each_commit_once(self):
        self.assertEqual([w[2] for w in started(review, Fake(pull()))], ["new"])
        self.assertEqual(started(review, Fake(pull(), PASSED)), [])

    def test_each_agent_gets_a_key_for_its_own_task_only(self):
        azure = Fake(pull(), {"review": "failed"}, items=[])
        branch = {"branch": "openhands/wi-5", "base": "refs/heads/main"}
        self.assertEqual(started(developer, azure)[0][4], {"role": "developer", "item": 5, "pr": 7, **branch})
        self.assertEqual(started(review, Fake(pull()))[0][4], {"role": "review", "item": 5, "pr": 7, "iteration": 2})
        item = Fake(None).item(6)
        item["fields"]["System.Tags"] = "ui; openhands-triage"
        self.assertEqual(started(triage, Fake(None, items=[item]))[0][4], {
            "role": "triage", "item": 6, "tags": ["ui; openhands-ready", "ui; openhands-question"]})

    def test_questions_come_with_instructions_for_answering(self):
        item = Fake(None).item(6)
        item["fields"]["System.Tags"] = "openhands-triage"
        prompt = started(triage, Fake(None, items=[item]))[0][3](item)
        self.assertIn("Replace the tag <b>openhands-question</b> with <b>openhands-triage</b>", prompt)

    def test_triage_knows_which_tags_belong_to_the_factory(self):
        item = Fake(None).item(6)
        item["fields"]["System.Tags"] = "ui; openhands-triage"
        prompt = started(triage, Fake(None, items=[item]))[0][3](item)
        for key in ("triage_tag", "ready_tag", "question_tag"):
            self.assertIn(f"`{CONFIG[key]}`", prompt)
        for tag in CONFIG["working_tags"].values():
            self.assertIn(f"`{tag}`", prompt)

    def test_prompts_only_name_the_gateway(self):
        for module, azure in ((review, Fake(pull())), (developer, Fake(pull(), {"review": "failed"}))):
            azure.repo_api = azure.base = "https://dev.azure.com/o/p"
            azure.repo["remoteUrl"] = "https://o@dev.azure.com/o/p/_git/r"
            prompt = started(module, azure)[0][3]
            self.assertNotIn("dev.azure.com", prompt)
            self.assertIn("http://host.docker.internal:18010/o/p", prompt)


class FailureTest(unittest.TestCase):
    """One item that Azure DevOps refuses must not stop the others."""

    def refuse(self, *_, **__):
        raise HTTPError("https://api", 409, "Conflict", {}, io.BytesIO(b'{"message": "A policy is not met"}'))

    def test_merge_goes_on(self):
        azure = Fake(None)
        azure.pull_requests = lambda: {5: pull(), 6: pull(pullRequestId=8)}
        azure.call = lambda url: {"pullRequestId": int(url.rsplit("/", 1)[1])}
        with patch.object(merge, "blocker", return_value=None), patch("builtins.print"), \
                patch.object(merge, "merge", side_effect=lambda _, pr: self.refuse() if pr["pullRequestId"] == 7 else "merged") as merged:
            merge.run(azure)
        self.assertEqual(merged.call_count, 2)
        self.assertEqual(azure.failures, ["!7: HTTP Error 409: Conflict: A policy is not met"])

    def test_agents_for_other_items_start(self):
        for module, results in ((developer, {"review": "failed"}), (review, {})):
            azure = Fake(None, results)
            azure.pull_requests = lambda: {5: pull(), 6: pull(pullRequestId=8)}
            azure.item = lambda number: self.refuse() if number == 5 else Fake(None).item(number)
            with patch("builtins.print"):
                self.assertEqual([w[4]["item"] for w in started(module, azure)], [6])
            self.assertEqual(len(azure.failures), 1)

    def test_a_tag_that_cannot_be_removed_does_not_stop_the_run(self):
        old = {"System.ChangedDate": "2026-01-01T00:00:00Z"}
        azure = Fake(None, items=[{"id": 5, "fields": old}, {"id": 6, "fields": old}])
        azure.show_step = lambda number: self.refuse() if number == 5 else None
        with patch.object(common, "running_agents", return_value=[]), patch("builtins.print"):
            common.clear_steps(azure)
        self.assertEqual(len(azure.failures), 1)

    def test_the_run_fails_at_the_end(self):
        azure = Fake(None)
        with patch.object(common, "AzureDevOps", return_value=azure), patch.object(common, "load_token"), \
                patch.object(common, "clear_steps"), patch.object(common, "report") as report:
            common.main(lambda _: None)
            self.assertEqual(report.call_args.args[0], "COMPLETED")
            with self.assertRaises(SystemExit):
                common.main(lambda azure: azure.failures.append("!7: no"))
            self.assertEqual(report.call_args.args[0], "FAILED")


class LimitTest(unittest.TestCase):
    def start(self, running, count=3, dispositions=("created",) * 9, working=()):
        delivered = []

        class Dispatcher:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def deliver(self, subject, **_):
                delivered.append((subject, self._secrets))
                if dispositions[len(delivered) - 1] == "refused":
                    raise HTTPError("https://api", 400, "Bad Request", {}, io.BytesIO(b"no"))
                if dispositions[len(delivered) - 1] == "created":
                    _["prompt"]("c")
                return {"disposition": dispositions[len(delivered) - 1], "conversation_id": "c"}

        fakes = {
            "agent_conversation": SimpleNamespace(AgentConversationDispatcher=Dispatcher),
            "openhands.sdk.secret": SimpleNamespace(StaticSecret=lambda value: value),
        }
        fakes |= {name: SimpleNamespace() for name in ("openhands", "openhands.sdk")}
        work = [(str(n), str(n), "d", "p", {"role": "triage", "item": n}) for n in range(count)]
        self.shown, self.labels, self.failures, azure = [], [], [], Fake(None)
        azure.failures = self.failures
        agents = [{}] * running + [{"tags": {"factoryitem": item, "factorystep": step}} for item, step in working]
        azure.show_step = lambda *step: self.shown.append(step)
        with patch.dict(sys.modules, fakes), patch.dict("os.environ", SESSION_API_KEY="k"), \
                patch.object(common, "canvas", side_effect=lambda _, body, __: self.labels.append(body["tags"])), \
                patch.object(common, "running_agents", return_value=agents), patch("builtins.print"):
            common.start_agents(azure, work)
        return delivered

    def test_starts_one_agent_below_the_limit_and_none_at_it(self):
        self.assertEqual(len(self.start(CONFIG["max_active_agents"] - 1)), 1)
        self.assertEqual(self.start(CONFIG["max_active_agents"]), [])

    def test_finished_deliveries_do_not_use_up_the_run(self):
        self.assertEqual(len(self.start(0, dispositions=("deduplicated", "created", "created"))), 2)

    def test_agents_still_working_do_not_use_up_the_run(self):
        self.assertEqual(len(self.start(0, dispositions=("in_progress", "created", "created"))), 2)
        self.assertEqual(self.shown, [(1, "triage")])

    def test_a_working_agent_is_left_alone(self):
        # Delivering a new commit to it would give it the key to approve a commit it didn't review.
        for working, expected in ((("0", "triage"), "1"), (("0", "review"), "0"), (("7", "triage"), "0")):
            with self.subTest(working):
                subjects = [subject for subject, _ in self.start(0, working=[working])]
                self.assertEqual([s.rsplit(":", 1)[1] for s in subjects], [expected])

    def test_a_refused_start_does_not_stop_the_next(self):
        self.assertEqual(len(self.start(0, dispositions=("refused", "created"))), 2)
        self.assertEqual(self.shown, [(1, "triage")])
        self.assertEqual(self.failures, ["0: HTTP Error 400: Bad Request: no"])

    def test_a_resumed_agent_is_tagged(self):
        self.start(0, dispositions=("resumed",))
        self.assertEqual(self.shown, [(0, "triage")])

    def test_agents_receive_nothing_but_their_key(self):
        self.assertEqual(list(self.start(0)[0][1]), ["FACTORY_KEY"])

    def test_counts_only_agents_that_are_still_alive(self):
        now = datetime.now(timezone.utc)
        items = [{"execution_status": "running", "updated_at": (now - timedelta(minutes=m)).isoformat()} for m in (0, 5, 90)]
        with patch.object(common, "urlopen", return_value=io.StringIO(json.dumps({"items": items}))), \
                patch.dict("os.environ", SESSION_API_KEY="k", AGENT_SERVER_URL="http://x"):
            self.assertEqual(len(common.running_agents()), 2)

    def test_only_started_agents_are_tagged(self):
        self.start(0, dispositions=("deduplicated", "created"))
        self.assertEqual(self.shown, [(1, "triage")])
        self.assertEqual([(t["factoryitem"], t["factorystep"]) for t in self.labels], [("1", "triage")])


class QueryTest(unittest.TestCase):
    def test_asks_only_for_open_items(self):
        azure, sent = Fake(None), []
        azure.call = lambda url, body: sent.append(body["query"]) or {"workItems": [{"id": 5}]}
        self.assertEqual([i["id"] for i in AzureDevOps.tagged_items(azure, "a", "b's")], [5])
        AzureDevOps.tagged_items(azure, "a", closed=True)
        self.assertIn("([System.Tags] CONTAINS 'a' OR [System.Tags] CONTAINS 'b''s') AND [System.State] <> 'Closed' ", sent[0])
        self.assertNotIn("System.State", sent[1])


class StepTagTest(unittest.TestCase):
    def azure(self, tags, **answers):
        azure = Fake(None)
        item = {"id": 5, "rev": 4, "fields": {"System.Tags": tags, "System.ChangedDate": "2026-01-01T00:00:00Z"}}
        azure.items, azure.sent = [item], []
        azure.item = lambda _: item
        azure.call = lambda url, body=None, *a: azure.sent.append(body) or answers.get("answer")
        return azure

    def test_replaces_the_step_and_keeps_other_tags(self):
        azure = self.azure("ui; openhands-developing; openhands-ready")
        azure.show_step(5, "review")
        test, change = azure.sent[0]
        self.assertEqual((test["op"], test["value"]), ("test", 4))
        self.assertEqual(change["value"], "ui; openhands-ready; openhands-reviewing")
        azure = self.azure("openhands-ready; openhands-reviewing")
        azure.show_step(5, "review")
        self.assertEqual(azure.sent, [])

    def test_step_tags_never_match_the_tags_that_start_work(self):
        for tag in CONFIG["working_tags"].values():
            for key in ("triage_tag", "ready_tag", "question_tag"):
                self.assertNotIn(CONFIG[key], tag)

    def test_own_tag_changes_are_not_a_new_revision(self):
        def update(rev, old, new, **fields):
            return {"rev": rev, "fields": {"System.Rev": {}, "System.Tags": {"oldValue": old, "newValue": new}, **fields}}

        ours = [update(4, "openhands-triage", "openhands-triage; openhands-triaging"),
                update(5, "openhands-triage; openhands-triaging", "openhands-triage")]
        for last, expected in ((update(3, "", "openhands-triage"), 3), (update(3, "a", "a", **{"System.Title": {}}), 3)):
            azure = self.azure("openhands-triage", answer={"value": [last, *ours]})
            self.assertEqual(AzureDevOps.content_revision(azure, azure.items[0]), expected)

    def test_clears_only_tags_of_stopped_agents(self):
        for running, expected in (([], 1), ([{"tags": {"factoryitem": "5"}}], 0), ([{"tags": {"factoryitem": "6"}}], 1)):
            azure = self.azure("openhands-ready; openhands-developing")
            with patch.object(common, "running_agents", return_value=running), patch("builtins.print"):
                common.clear_steps(azure)
            self.assertEqual(len(azure.sent), expected)
        azure = self.azure("openhands-developing")
        azure.items[0]["fields"]["System.ChangedDate"] = datetime.now(timezone.utc).isoformat()
        with patch.object(common, "running_agents", return_value=[]):
            common.clear_steps(azure)
        self.assertEqual(azure.sent, [])


if __name__ == "__main__":
    unittest.main()
