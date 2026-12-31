# Azure DevOps factory

Four scripts, scheduled by Canvas, that turn work items into merged code, and the gateway that protects the credentials. For the overall setup, see the [main README](../README.md).

## Workflow

Every 5 minutes, Canvas runs four scripts. Each looks in Azure DevOps for work that is ready for its step:

| Step | Picks up | Result |
|---|---|---|
| **1. Triage** | Work items tagged `openhands-triage` | Agent writes acceptance criteria and tags the item `openhands-ready`. If something is unclear, it asks in a comment and tags it `openhands-question` |
| **2. Developer** | Items tagged `openhands-ready` without an open or merged pull request | Agent writes code and tests, then opens a pull request |
| **3. Review** | Pull requests with a new commit | Another agent tests the commit, comments on problems and records pass or fail |
| **4. Merge** | Pull requests that passed | Script approves and merges, which closes the work item |

If a review fails or the branch conflicts with `main`, **Developer** fixes the pull request, and the new commit goes back to **Review**. After 3 fixes, a person has to take over.

## See what's happening

- **On the Azure board:** while an agent works on an item, it carries the tag `openhands-triaging`, `openhands-developing` or `openhands-reviewing`. The scripts set these when an agent starts. The next check removes them, up to 5 minutes after it stops.
- **On the status page**, <http://localhost:18011>: every open item with a factory tag or pull request, and the last 5 merged ones. It shows phase, agent, running time, pull request and cost, with the items that need you first. It also says when an agent stopped without finishing; editing the work item starts triage or the developer again. The page is live, read-only and keeps no data of its own.

## Design

- **State lives in Azure DevOps.** Tags, pull requests and review results decide what happens next, so the steps don't call each other.
- **One problem doesn't stop the rest.** If Azure DevOps refuses something for one item, the script goes on with the others and the run shows as failed, with the reason in its log.
- **Agents do the thinking, scripts decide.** `merge.py` uses no agent. It merges only if review and tests passed for the latest commit.
- **Agents hold no real credentials.** Their keys work only at the gateway: one for Azure DevOps, limited to one role and work item for 3 hours, and a shared one for the model that doesn't expire. The gateway refuses everything that isn't explicitly allowed, including merging and pushing to `main`.
- **Work is limited.** Each script starts at most one agent per run, and none while 3 are working. Model use has a daily token limit.

**Known gap:** the factory uses one Azure DevOps account for everything.

## Files

| File | Purpose |
|---|---|
| [triage.py](triage.py), [developer.py](developer.py), [review.py](review.py), [merge.py](merge.py) | The four steps |
| [common.py](common.py) | Azure DevOps access, starting agents and the agent limit |
| [gateway.py](gateway.py) | Checks the agents' requests and adds the real credentials |
| [status.py](status.py) | The status page |
| [config.json](config.json) | Repo, tags, model, limits and allowed websites. Put your own values in `config.local.json`, which overrides it and isn't committed |
| [deploy.py](deploy.py) | Installs the automations and agent profiles in Canvas |
| [test_factory.py](test_factory.py), [test_gateway.py](test_gateway.py), [test_status.py](test_status.py) | Offline tests |

## Change something

1. Edit a script or `config.json`.
2. Run the tests in this folder: `python3 -m unittest`
3. If you changed `gateway.py`, `status.py`, `common.py` or `config.json`, restart `./start-canvas.sh`, because the gateway and the status page read them only at startup.
4. With Canvas running, install the change: `python3 deploy.py`
