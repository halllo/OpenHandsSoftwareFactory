"""Review: an independent agent tests each new pull request commit and records the result."""

from common import CHECKS, describe, main, start_agents

PROMPT = """\
Review pull request !{pr} ("{title}") at exactly commit {commit}. You did not write
this code. Find real problems; don't change the code and don't push anything.

{item}
{rules}
Steps:
1. Clone the repository `{repository}`, check out {commit}, and read AGENTS.md and
   the diff against `origin/{base}`.
2. Run the tests. Then check every acceptance criterion yourself by running the
   code, not only by reading the tests. Chromium is available for pages.
3. Look for bugs, missing tests and changes the work item didn't ask for. Report only
   problems that matter. Taste and optional ideas are not a reason to fail.
4. Post each problem as its own comment thread, with how to reproduce it:
   POST {pr_api}/threads?api-version=7.1
   {{"status": "active", "comments": [{{"parentCommentId": 0, "commentType": "text", "content": "..."}}]}}
   For a problem in a specific line, add threadContext with filePath and rightFileStart/rightFileEnd.
   Set earlier findings that are now fixed to "fixed": PATCH {pr_api}/threads/<id>
5. Post one summary thread with status "closed": verdict, test results, and how you
   checked each criterion.
6. Last, record both results, even if you failed the pull request:
   POST {pr_api}/statuses?api-version=7.1
   {{"iterationId": {iteration}, "state": "succeeded" or "failed", "description": "...",
     "context": {{"genre": "openhands", "name": "tests"}}}}
   and the same with the name "review". "tests" is the test run; "review" succeeds
   only if every criterion is met and you found no problem that must be fixed.
7. Finish with the verdict in one short paragraph.
"""


def run(azure):
    config, work = azure.config, []
    for item_id, pr in sorted(azure.pull_requests().items()):
        if pr["status"] != "active" or pr.get("isDraft"):
            continue
        number = pr["pullRequestId"]
        with azure.separately(f"!{number}"):
            iteration, commit, results = azure.checks(pr)
            if all(name in results for name in CHECKS):
                print(f"!{number}: already reviewed {results}", flush=True)
                continue
            prompt = PROMPT.format(
                pr=number,
                title=pr["title"],
                commit=commit,
                iteration=iteration,
                item=describe(azure.item(item_id)),
                rules=azure.rules(),
                repository=config["repository"],
                base=azure.default_branch,
                pr_api=azure.for_agent(f"{azure.repo_api}/pullrequests/{number}"),
            )
            grant = {"role": "review", "item": item_id, "pr": number, "iteration": iteration}
            work.append((f"!{number} review", f"pr:{number}", commit, prompt, grant))
    print(f"{len(work)} pull request(s) to review", flush=True)
    start_agents(azure, work)


if __name__ == "__main__":
    main(run)
