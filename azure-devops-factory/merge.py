"""Merge: a fixed script, no agent. Merges only commits that passed the review.

It approves with the token's account, because the branch policy needs one approval.
"""

import time

from common import CHECKS, main


def blocker(azure, pr):
    """Why this pull request can't be merged now, or None."""
    if pr.get("isDraft"):
        return "is a draft"
    if any(reviewer["vote"] < 0 for reviewer in pr.get("reviewers", [])):
        return "someone voted against it"
    if pr.get("mergeStatus") != "succeeded":
        return f"merge status is {pr.get('mergeStatus')}"
    _, commit, results = azure.checks(pr)
    if commit != pr["lastMergeSourceCommit"]["commitId"]:
        return "a new commit just arrived"
    missing = [name for name in CHECKS if results.get(name) != "succeeded"]
    return f"not passed yet: {', '.join(missing)}" if missing else None


def merge(azure, pr):
    number, commit = pr["pullRequestId"], pr["lastMergeSourceCommit"]
    api = f"{azure.repo_api}/pullrequests/{number}"
    me = azure.call(f"{azure.org}/_apis/connectionData", version="7.1-preview.1")
    me = me["authenticatedUser"]["id"]
    azure.call(f"{api}/reviewers/{me}", {"vote": 10}, "PUT")
    # Azure DevOps rejects this if a newer commit was pushed or a policy isn't met.
    options = {"mergeStrategy": "squash", "deleteSourceBranch": True, "transitionWorkItems": True}
    body = {
        "status": "completed",
        "lastMergeSourceCommit": {"commitId": commit["commitId"]},
        "completionOptions": options,
    }
    azure.call(api, body, "PATCH")
    for _ in range(15):
        if azure.call(api)["status"] == "completed":
            return "merged"
        time.sleep(2)
    return "approved, but not merged yet; checking again next run"


def run(azure):
    for _, listed in sorted(azure.pull_requests().items()):
        if listed["status"] != "active":
            continue
        number = listed["pullRequestId"]
        with azure.separately(f"!{number}"):
            pr = azure.call(f"{azure.repo_api}/pullrequests/{number}")
            reason = blocker(azure, pr)
            print(f"!{number}: {reason or merge(azure, pr)}", flush=True)


if __name__ == "__main__":
    main(run)
