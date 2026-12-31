# Build a software factory with OpenHands Agent Canvas

You'll start Canvas, let an agent build a calculator, then connect Azure DevOps so that a rough work item becomes merged code.

**How it works:** Canvas runs on your Mac. Each agent works in its own Podman container. Four automations check Azure DevOps every 5 minutes and pass the work along:

**You tag a work item → Triage → Developer → Review → Merge**

| Automation | What it does |
|---|---|
| **Triage** | Writes acceptance criteria and sets the priority, or asks you questions |
| **Developer** | Writes code and tests, then opens a pull request. Also fixes failed reviews and merge conflicts |
| **Review** | A separate agent tests the pull request and comments on problems |
| **Merge** | A fixed script, no agent. Approves and merges if the review and tests passed for the latest commit |

## 1. Start Canvas

You need Node.js 24 or later, Python 3.11 or later, [uv](https://docs.astral.sh/uv/) and Podman. If you don't have a Podman machine yet, create one:

```bash
podman machine init --cpus 4 --memory 8192
```

Then start Canvas:

```bash
npm install            # first time only
podman machine start   # if it isn't running
./start-canvas.sh      # leave this terminal open; Ctrl+C stops Canvas
```

The first start builds the agents' container image. That can take 10 minutes or more, and needs about 9 GB of disk space.

Open <http://localhost:8000>. On the first visit, choose **OpenHands** and click **Next**.

<img src="tutorial/images/1-agent.png" width="600" alt="Choose your agent">

## 2. Connect a model

For Amazon Bedrock, open the **All** tab and fill in:

| Field | Value |
|---|---|
| Custom Model | `bedrock/eu.anthropic.claude-sonnet-5-5` |
| API Key | `unused` (Canvas won't send messages if this is empty; Bedrock ignores it) |
| AWS Access Key ID, Secret Access Key, Region Name | Your AWS values (scroll down) |

<img src="tutorial/images/2-model.png" width="600" alt="Model settings">

Click **Next**, then **Close**.

Now, in a second terminal, install the protected agent profiles and the automations (which start switched off):

```bash
python3 azure-devops-factory/deploy.py
```

If it can't find your model, set `bedrock_profile` in [config.json](azure-devops-factory/config.json) to the model name shown under **Agents**.

## 3. Try one agent by hand

Reload the page. The message box must show **PC** and **factory-gateway**, which means the chat is [protected](#how-its-protected).

Say what you want and how the agent should check it, then press the arrow:

> Build a calculator web app in calculator.html (plain HTML, CSS and JavaScript, no dependencies). It needs digits, decimal point, + − × ÷, clear and equals, and must also work with the keyboard. Dividing by zero shows "Error". Put the calculation logic in calc.js, with tests in calc.test.js, and run node --test until they pass.

<img src="tutorial/images/3-prompt.png" width="600" alt="Prompt on the home screen">

About 90 seconds and $0.28 later, the agent sums up what it built:

<img src="tutorial/images/4-result.png" width="600" alt="The agent's summary">

Open the files of the newest conversation, then double-click `calculator.html`:

```bash
open "$(ls -td ~/.openhands/runtime-data/*/ | head -1)workspace"
```

<img src="tutorial/images/5-calculator.png" width="260" alt="The finished calculator">

## 4. Connect Azure DevOps

This example uses a repo that contains the calculator. To follow along, push the files in [tutorial/calculator](tutorial/calculator) to `main` of a new Azure DevOps repo. In any repo you use:

- Add an `AGENTS.md` with the rules agents must follow, such as how to run the tests.
- Under **Project settings → Repositories → your repo → Policies → main**, require **1 reviewer** and allow requestors to approve their own changes. Otherwise the merge automation can't approve, because all steps share your account.

Then connect it, with Canvas running:

1. Create `azure-devops-factory/config.local.json` with your values. It overrides [config.json](azure-devops-factory/config.json), and git ignores it:

   ```json
   { "organization": "…", "project": "…", "repository": "…" }
   ```

2. Create an Azure DevOps token (`https://dev.azure.com/<your-organization>/_usersSettings/tokens`) with **Code: Read & write** and **Work Items: Read & write**.
3. In Canvas, open **Agents → default → Edit → Secrets → Add a Secret** and save the token as `AZURE_DEVOPS_TOKEN`.
4. Apply the new settings, then restart Canvas:

   ```bash
   python3 azure-devops-factory/deploy.py
   ```

In the three `azure-…` profiles, only `FACTORY_KEY` must be on. The factory creates `FACTORY_KEY` for each agent; you don't need to set it. Leave `AZURE_DEVOPS_TOKEN` off:

<img src="tutorial/images/6-token.png" width="600" alt="Secrets of the azure-developer profile">

### How it's protected

Agents never see your Azure DevOps token or AWS keys. They only get keys for a [gateway](azure-devops-factory/gateway.py) on your Mac, which adds the real credentials:

**Agent in its container → gateway on your Mac → Azure DevOps / Bedrock**

The gateway is also their only way out: no services on your Mac, and no internet except [allowed websites](#allowing-websites).

The three Azure DevOps keys can read the repo and their one work item. Apart from that:

| Key for | Allows only |
|---|---|
| **Triage** | Updating criteria, priority, tags and comments of its work item |
| **Developer** | Pushing to its own `openhands/wi-…` branch, opening one pull request, editing its text and replying to comments |
| **Review** | Commenting on its one pull request and recording the results |
| **Model** | The one Bedrock model, up to a daily token limit shared with your own chats |

No agent can approve, merge or touch `main`. Azure DevOps keys expire after 3 hours; the model key doesn't expire, but works only on your Mac.

> **Careful:**
> - The merge automation **approves and merges in your name**.
> - Don't use the **default** profile. It gets every secret, and it can't reach the model anyway.

### Your own chats

They use the profile **protected-chat**, which has no secrets and uses the model through the gateway.

Protected chats can't access Azure DevOps or create automations. If a chat needs a secret, enable just that one under **Agents → protected-chat → Edit → Secrets**.

### Skills and browser tests

Agents can use the skills in `~/.agents/skills` on your Mac, including their scripts and references. They can read everything in that folder, so don't keep secrets there. A script only runs if its tools are in the container.

`playwright-cli` is installed and uses the container's Chromium. Agents can't download other browsers, so a repo with its own Playwright tests must use that one in `playwright.config`:

```js
use: { launchOptions: { executablePath: process.env.CHROME_BIN } }
```

### Containers for agents

Agents can use `docker` and `docker compose`, for example to test a backend with its database. These containers run inside the agent's own container, so they share its 2 GB of memory.

They can use any public image from Docker Hub and Microsoft's registry (`mcr.microsoft.com`). Each conversation downloads its images again. Compose files that set `hostname` don't work; that line has to be removed.

The .NET 10 and 11 SDKs and the Aspire CLI are installed too. `aspire start` runs an app's databases the same way.

Two agents can use the same port, because each has its own network address.

Everything in these containers is deleted when the agent's container stops, about 5 minutes after it was last used. The files in its workspace stay.

### Allowing websites

Agents can download npm and NuGet packages and container images. All other websites are blocked. To allow one, add its exact address to the end of `allowed_hosts` in `config.json`, keep the others, and restart Canvas. A list in `config.local.json` replaces the whole list, so it needs all of them too:

```json
"allowed_hosts": [
  "registry.npmjs.org",
  …
  "example.com"
]
```

Microsoft's registry sends downloads from a server near you. `westeurope.data.mcr.microsoft.com` is listed; elsewhere, use the address from the error message.

This applies to all agents. Anything they can read could be sent to a listed site, so keep the list short.

## 5. Switch the factory on

Under **Automate**, open each of the four automations and turn on the switch at the top right. **Run now** checks immediately instead of waiting up to 5 minutes.

<img src="tutorial/images/7-automation.png" width="600" alt="An automation with its switch at the top right">

The dashboard then shows all four as active:

<img src="tutorial/images/8-dashboard.png" width="600" alt="Dashboard with four active automations">

> **Careful:** from now on, every open item in the project tagged `openhands-triage` or `openhands-ready` is built and merged without asking you, and costs money.

## 6. Write a work item

In Azure Boards, create a user story and add the tag `openhands-triage`. A rough idea is enough. Ours is a plus/minus key for the calculator.

If you've already written clear acceptance criteria, use `openhands-ready` to skip triage.

## 7. Watch it work

Open the [status page](http://localhost:18011). It shows what each work item is waiting for, which agent works on it, and what needs you:

<img src="tutorial/images/14-status.png" width="700" alt="Status page with each work item's phase and agent">

The links lead to the work item, the agent's conversation and the pull request. On the Azure board, an item an agent works on also carries the tag `openhands-triaging`, `openhands-developing` or `openhands-reviewing`; it can stay up to 5 minutes longer.

**Triage** wrote the acceptance criteria and changed the tag to `openhands-ready`:

<img src="tutorial/images/9-triage.png" width="600" alt="Triage's acceptance criteria">

If something important is unclear, it asks in a comment and sets `openhands-question` instead. Put your answers in the **description** (for a bug, the repro steps), because agents don't read comments on work items. Then change the tag back to `openhands-triage`.

**Developer** opened a pull request. **Review** found a bug and failed it, so the developer fixed it and also resolved a conflict with `main`:

<img src="tutorial/images/10-fix.png" width="600" alt="The developer fixes the review finding">

**Review** tested the new commit and passed it:

<img src="tutorial/images/11-review.png" width="600" alt="The passing review">

**Merge** completed the pull request and closed the work item. The agents cost $0.90 in total.

<img src="tutorial/images/12-plus-minus.png" width="260" alt="Calculator with percent and plus/minus keys">

## 8. Give it several items

Each automation starts at most one agent per check, and no new agent starts while 3 are working (`max_active_agents`, which also counts your own conversations). We tagged two at once and didn't touch anything until both were merged, 32 minutes later:

| Work item | What happened | Time | Cost |
|---|---|---|---|
| x² key | Passed the first review | 17 min | $0.55 |
| √ key | Failed two reviews (bad layout, then a conflict with the x² key), fixed both times | 32 min | $1.40 |

<img src="tutorial/images/13-final.png" width="260" alt="Calculator with square root and square keys">

The wide x² key shows the limit: agents check your criteria, not your taste. If looks matter, say so in the work item.

If two work items contradict each other, review keeps failing the second one. Correct its acceptance criteria, and the developer tries again with the next check, up to the limit of 3 fixes.

## 9. Stay in control

- **Block one merge:** vote **Reject** or **Wait for author** on the pull request.
- **Always merge yourself:** leave the merge automation off, then approve and complete pull requests in Azure DevOps.
- **Stop everything:** turn off all four switches. Agents that are already running finish their work.
- **Endless fixes:** the developer stops after 3 fixes. Then push a fix to the pull request's branch yourself. Review tests it as usual.
- **Drop a work item:** remove its tag, then abandon its pull request. With the tag, the developer would start again.
- **See what agents did:** `tail -f ~/.openhands/factory-gateway.log` shows every request and every refusal.
- **Change the factory:** edit [config.json](azure-devops-factory/config.json) (tags, number of agents and fixes, daily token limit) or the prompts in [triage.py](azure-devops-factory/triage.py), [developer.py](azure-devops-factory/developer.py) and [review.py](azure-devops-factory/review.py). Then run `deploy.py` again; your switches stay as they are. After changing `config.json`, also restart Canvas.
- **Shut down:** press Ctrl+C in the Canvas terminal. The factory only works while Canvas runs; switches that are on stay on for the next start.

## If something goes wrong

| Problem | Fix |
|---|---|
| "Podman is not reachable" | `podman machine start` |
| The agent can't reach the model | Check that the chat uses **protected-chat**, not **default** |
| "Your LLM isn't set up yet" | Enter `unused` as the API key (step 2) |
| "Could not create conversation container" | Start Canvas with `./start-canvas.sh`, not `agent-canvas` directly |
| "Save a secret named AZURE_DEVOPS_TOKEN" | Save the token (step 4) |
| "Azure DevOps rejected the token" | It has expired or lacks a scope: create a new one (step 4) |
| "waiting, 3 of 3 agents are running" | Normal: it continues when an agent finishes |
| "Factory gateway: …" in a conversation | The gateway refused something. The message says why |
| "the daily token limit is used up" | Wait until tomorrow or raise `max_tokens_per_day` in `config.json`, then restart Canvas |
| "… isn't in allowed_hosts" or "CONNECT tunnel failed" | The website is blocked: see [Allowing websites](#allowing-websites) |
| Nothing happens | Check that Canvas is running and all four switches are on |
| A work item is ignored | Check the tag, that it isn't closed, and that it has no open or merged pull request |
| "The … agent stopped without finishing" | Open its conversation from the status page to see why. Then clarify the work item: any edit starts triage or the developer again. For a review, push a new commit |
| A pull request isn't merged | Open **Azure DevOps merge**, scroll to **Runs** and open the logs of the latest run: they give the reason |
