"""Developer: build ready work items as pull requests, and fix PRs that failed review or conflict."""

from common import describe, has_tag, main, problems, start_agents

BUILD = """\
Implement this Azure DevOps work item and open a pull request.

{item}
{rules}
- Push only to the branch `{branch}`.

Steps:
1. Clone the repository `{repository}`. Set a local git identity if none exists
   (name "OpenHands", email "openhands@example.invalid").
2. Create the branch `{branch}` from `{base}`. If it exists on the remote,
   continue from there.
3. Read AGENTS.md, implement the change with tests, and run the tests until they pass.
4. Commit and push the branch.
5. Open a pull request, unless this branch already has an active one:
   POST {repo_api}/pullrequests?api-version=7.1 with this JSON:
   sourceRefName "refs/heads/{branch}", targetRefName "refs/heads/{base}", a title,
   a short description of the change and the test results,
   and workItemRefs [{{"id": "{id}"}}].
6. Finish with the pull request link. If you are blocked, say exactly why instead.
"""

FIX = """\
Your pull request !{pr} for this work item {problem} at commit {commit}.

{item}
{rules}
- Push only to the branch `{branch}`. Do not open another pull request.

Steps:
1. Make sure you have the repository `{repository}` with `{branch}` at that commit.
   Fetch, and if `origin/{base}` has moved, merge it into `{branch}` (no rebase, no
   force push). When resolving conflicts, keep the behavior of both sides.
2. Read the open review comments: GET {repo_api}/pullrequests/{pr}/threads?api-version=7.1
3. Fix each valid finding with tests, and run the tests until they pass.
   If a finding is wrong, reply to it with evidence instead.
4. Commit and push. The new commit is reviewed again automatically. If nothing needs
   to change, push an empty commit to get that review. If the pull request
   description is no longer right: PATCH {repo_api}/pullrequests/{pr}?api-version=7.1
   with only "description".
5. Finish with a summary of what you changed for each finding.
"""


def run(azure):
    config, prs, work = azure.config, azure.pull_requests(), []

    def text(template, item, **extra):
        return template.format(
            id=item["id"],
            item=describe(item),
            rules=azure.rules(),
            repository=config["repository"],
            branch=f"{config['branch_prefix']}-{item['id']}",
            base=azure.default_branch,
            repo_api=azure.for_agent(azure.repo_api),
            **extra,
        )

    def grant(item_id, **extra):
        branch = f"{config['branch_prefix']}-{item_id}"
        return {"role": "developer", "item": item_id, "branch": branch, "base": azure.repo["defaultBranch"], **extra}

    # Fixing open pull requests comes before starting new ones.
    for item_id, pr in sorted(prs.items()):
        if pr["status"] != "active" or pr.get("isDraft"):
            continue
        number = pr["pullRequestId"]
        with azure.separately(f"!{number}"):
            iteration, commit, results = azure.checks(pr)
            problem = problems(pr, results, azure.default_branch)
            if not problem:
                continue
            if iteration > config["max_fix_rounds"]:
                print(f"!{number}: still {problem} after {config['max_fix_rounds']} fixes, needs a person", flush=True)
                continue
            item = azure.item(item_id)
            prompt = text(FIX, item, pr=number, commit=commit, problem=problem)
            delivery = f"{azure.delivery(item)}:{commit}:{problem}"
            work.append((f"!{number} {problem}", f"workitem:{item_id}", delivery, prompt, grant(item_id, pr=number)))

    items = azure.tagged_items(config["ready_tag"])
    print(f"{len(items)} item(s) tagged {config['ready_tag']}", flush=True)
    for item in items:
        number = item["id"]
        if number in prs:
            print(f"#{number}: already has a pull request", flush=True)
            continue
        if has_tag(item, config["triage_tag"]):
            print(f"#{number}: waiting for triage", flush=True)
            continue
        with azure.separately(f"#{number}"):
            work.append((f"#{number}", f"workitem:{number}", azure.delivery(item), text(BUILD, item), grant(number)))
    start_agents(azure, work)


if __name__ == "__main__":
    main(run)
