"""Offline tests for the status page: is the phase right, and does it say when you're needed?"""

import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import status

CONFIG = json.loads(Path(__file__).with_name("config.json").read_text())
PASSED = {"review": "succeeded", "tests": "succeeded"}
ON = {"triage", "developer", "review", "merge"}


def item(tags="", state="New"):
    return {"id": 5, "rev": 3, "fields": {"System.Tags": tags, "System.State": state, "System.Title": "<b>T</b>"}}


def pull(**changes):
    return {"pullRequestId": 7, "status": "active", "mergeStatus": "succeeded", "reviewers": [], **changes}


def agent(step, delivery="d", state="running", minutes=5):
    now = datetime.now(timezone.utc)
    return {
        "id": step, "execution_status": state, "updated_at": now.isoformat(),
        "stats": {"usage_to_metrics": {"default": {"accumulated_cost": 0.25}, "condenser": {"accumulated_cost": 0.05}}},
        "tags": {"factoryitem": "5", "factorystep": step, "factorydelivery": delivery,
                 "factorystarted": (now - timedelta(minutes=minutes)).isoformat()},
    }


class Azure:
    config, default_branch = CONFIG, "main"

    def __init__(self, results=(), iteration=1):
        self.answer = iteration, "abc", dict(results)

    def checks(self, pr):
        return self.answer

    def delivery(self, item):
        return "5:3"


class StatusTest(unittest.TestCase):
    def see(self, item, pr=None, agents=(), on=ON, **azure):
        result = status.row(Azure(**azure), item, pr, list(agents), on)
        return result["kind"], result["text"]

    def test_phases(self):
        failed = {**PASSED, "review": "failed"}
        rounds = CONFIG["max_fix_rounds"] + 1
        cases = [
            ("waiting", "triage", item("openhands-triage"), None, {}),
            ("waiting", "developer", item("ui; openhands-ready"), None, {}),
            ("needs you", "questions", item("openhands-question"), None, {}),
            ("waiting", "review", item("openhands-ready"), pull(), {}),
            ("waiting", "fix: failed review", item(), pull(), {"results": failed}),
            ("waiting", "conflicts with main", item(), pull(mergeStatus="conflicts"), {"results": PASSED}),
            ("needs you", "Still failed review", item(), pull(), {"results": failed, "iteration": rounds}),
            ("waiting", "merge", item(), pull(), {"results": PASSED}),
            ("needs you", "voted against", item(), pull(reviewers=[{"vote": -10}]), {"results": PASSED}),
            ("needs you", "draft", item(), pull(isDraft=True), {}),
            ("done", "Merged", item(state="Closed"), pull(status="completed"), {}),
        ]
        for kind, text, work_item, pr, azure in cases:
            with self.subTest(text):
                seen = self.see(work_item, pr, **azure)
                self.assertEqual(seen[0], kind)
                self.assertIn(text, seen[1])

    def test_a_running_agent_wins_over_the_tags(self):
        self.assertEqual(self.see(item("openhands-ready"), agents=[agent("developer")]), ("working", "Developing"))

    def test_says_when_an_agent_stopped_without_a_result(self):
        for step, delivery, work_item, pr in (
            ("triage", "5:3", item("openhands-triage"), None),
            ("developer", "5:3", item("openhands-ready"), None),
            ("review", "abc", item(), pull()),
        ):
            with self.subTest(step):
                self.assertEqual(self.see(work_item, pr, [agent(step, delivery, "error")])[0], "needs you")
                self.assertEqual(self.see(work_item, pr, [agent(step, delivery, "paused")])[0], "waiting")
                self.assertEqual(self.see(work_item, pr, [agent(step, "older", "finished")])[0], "waiting")

        failed = [agent("developer", "5:3:abc:failed review", "finished")]
        self.assertEqual(self.see(item(), pull(), failed, results={"review": "failed"})[0], "needs you")

    def test_names_a_switched_off_step(self):
        self.assertIn("switched off", self.see(item("openhands-ready"), on=ON - {"developer"})[1])

    def test_page_escapes_titles_and_adds_up_cost(self):
        row = status.row(Azure(), item("openhands-ready"), None, [agent("developer"), agent("triage", state="finished")], ON)
        view = {"rows": [row], "on": {}, "agents": 1, "repo": "https://r", "items": "https://i/"}
        page = status.render(CONFIG, view, 0)
        self.assertIn("&lt;b&gt;T", page)
        self.assertNotIn("<b>T", page)
        self.assertIn("$0.60", page)
        self.assertIn("5 min", page)


if __name__ == "__main__":
    unittest.main()
