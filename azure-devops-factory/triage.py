"""Triage: turn items tagged for triage into clear, ready-to-build work items."""

import json

from common import CRITERIA, describe, main, start_agents

PROMPT = """\
Triage this Azure DevOps work item. Do not implement it.

{item}
Current priority: {priority} (1 is highest, 4 is lowest)

{rules}
Steps:
1. Clone the repository `{repository}` and read AGENTS.md and the code the item affects.
2. Decide whether a developer could build this without guessing. Make small, obvious
   choices yourself. Ask only about product decisions that really change the result.
3. Update the work item with exactly one request, so that all changes land together:
   PATCH {item_api}?api-version=7.1
   Content-Type: application/json-patch+json
   [{{"op": "test", "path": "/rev", "value": {rev}}}, ...]
   Each change is {{"op": "add", "path": "/fields/<name>", "value": ...}}. For
   System.Tags use "replace" instead, because "add" would keep the old tags.

   If it is clear enough:
   - {criteria_field}: an HTML list of observable, testable criteria.
     Keep what a person already wrote and only add what is missing.
   - Microsoft.VSTS.Common.Priority: 1 to 4. Use 1 or 2 only for real user pain.
   - System.History: a short comment on what you clarified and what is out of scope.
   - System.Tags: {ready_tags}

   If it is not:
   - System.History: an HTML comment with your specific questions as a numbered list.
     End it with exactly this, and don't promise anything else about what happens next:
     {how_to_answer}
   - System.Tags: {question_tags}
   Change nothing else. If the "test" fails, read the item again. The factory's own tags are
   {factory_tags}. Try again with the new rev only if the item's texts and priority are still
   as above, it still has the tag `{triage_tag}`, and its tags other than the factory's own
   are exactly those in the System.Tags value above. Otherwise someone edited the item:
   stop and say so.
   Read the item again and check that `{triage_tag}` is gone.
4. Finish with a short summary of your decision.
"""

# Shown to the person who has to answer, right below the questions.
HOW_TO_ANSWER = (
    "<p><b>How to answer:</b></p><ol>"
    "<li>Write your answers into the <b>description</b> (for a bug: the repro steps) of this work item. Replies in comments are not read.</li>"
    "<li>Replace the tag <b>{question_tag}</b> with <b>{triage_tag}</b>.</li></ol>"
    "<p>The item is then checked again within about 5 minutes, while the factory is running.</p>"
)


def run(azure):
    config = azure.config
    items = azure.tagged_items(config["triage_tag"])
    print(f"{len(items)} item(s) tagged {config['triage_tag']}", flush=True)
    factory_tags = [config[k] for k in ("triage_tag", "ready_tag", "question_tag")] + [*config["working_tags"].values()]
    work = []
    for item in items:
        ours = {config[k].lower() for k in ("triage_tag", "ready_tag", "question_tag")}
        kept = [t for t in azure.without_step(item["fields"]["System.Tags"]) if t.lower() not in ours]
        ready, question = ("; ".join([*kept, config[k]]) for k in ("ready_tag", "question_tag"))
        grant = {"role": "triage", "item": item["id"], "tags": [ready, question]}

        def prompt(item, ready=ready, question=question):
            return PROMPT.format(
                item=describe(item),
                priority=item["fields"].get("Microsoft.VSTS.Common.Priority", "none"),
                rules=azure.rules(),
                repository=config["repository"],
                item_api=azure.for_agent(f"{azure.base}/wit/workitems/{item['id']}"),
                rev=item["rev"],
                criteria_field=CRITERIA,
                triage_tag=config["triage_tag"],
                factory_tags=", ".join(f"`{tag}`" for tag in factory_tags),
                ready_tags=json.dumps(ready),
                question_tags=json.dumps(question),
                how_to_answer=HOW_TO_ANSWER.format(**config),
            )

        # A new revision that is tagged again, e.g. after answers, is triaged again.
        with azure.separately(f"#{item['id']}"):
            work.append((f"#{item['id']}", f"triage:{item['id']}", azure.delivery(item), prompt, grant))
    start_agents(azure, work)


if __name__ == "__main__":
    main(run)
