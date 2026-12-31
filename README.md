# OpenHands software factory

Turns Azure DevOps work items into merged code. It runs on one Mac with [OpenHands Agent Canvas](https://github.com/OpenHands/OpenHands), Podman and Claude on Amazon Bedrock. For the first setup and daily use, see the [tutorial](TUTORIAL.md).

## Start

```bash
npm install            # first time only
podman machine start   # if it isn't running
./start-canvas.sh      # Canvas, gateway, relay and status page; Ctrl+C stops all but the relay
```

Then open <http://localhost:8000>. The [status page](http://localhost:18011) shows what each work item is waiting for. The factory works only while this is running and the four automations are switched on under **Automate**.

## Architecture

```text
┌─ Mac ─────────────────────────────────────────────────────┐
│                                                           │
│   ┌─ Agent Canvas ────────────────────────────────────┐   │
│   │                                                   │   │
│   │   Web UI and saved credentials                    │   │
│   │   Four scripts, every 5 minutes                   ├───┼─────┐
│   │                                                   │   │     │
│   └─────────────────────────┬─────────────────────────┘   │     │
│                             │  start agents               │     │
│                             │                             │     │
│                             ▼                             │     │
│   ┌─ Podman VM ───────────────────────────────────────┐   │     │
│   │                                                   │   │     │
│   │   AI agents, one container each, no internet      │   │     │
│   │                                                   │   │     │
│   │   ┌───────────┐   ┌───────────┐   ┌───────────┐   │   │     │
│   │   │  Triage   │   │ Developer │   │  Review   │   │   │     │
│   │   └─────┬─────┘   └─────┬─────┘   └─────┬─────┘   │   │     │
│   │         │               │               │         │   │     │
│   │         └───────────────┼───────────────┘         │   │     │
│   │                         │                         │   │     │
│   │                         ▼                         │   │     │
│   │         ┌─ Relay ───────────────────────┐         │   │     │
│   │         │    Container that forwards    │         │   │     │  find work,
│   │         │         to the gateway        │         │   │     │  merge
│   │         └───────────────┬───────────────┘         │   │     │
│   │                         │                         │   │     │
│   │                         │                         │   │     │
│   └─────────────────────────┼─────────────────────────┘   │     │
│                             │  limited key                │     │
│                             │                             │     │
│                             ▼                             │     │
│   ┌─ Gateway ─────────────────────────────────────────┐   │     │
│   │                                                   │   │     │
│   │   Checks each request, adds the real credentials  │   │     │
│   │                                                   │   │     │
│   └─────────┬───────────────────────────────┬─────────┘   │     │
│             │                               │             │     │
└─────────────┼───────────────────────────────┼─────────────┘     │
              │                               │                   │
              │                               │                   │
              ▼                               ▼                   │
    ┌───────────────────┐           ┌───────────────────┐         │
    │  Amazon Bedrock,  │           │   Azure DevOps    │◄────────┘
    │  allowed websites │           └───────────────────┘
    └───────────────────┘
```

## The factory

Four steps take a work item from rough idea to merged code: **triage**, **developer**, **review** and **merge**. How they work, their settings and their tests are described in the [factory README](azure-devops-factory/README.md).

## Isolation

- **Agents hold no real credentials.** They get limited keys that work only at the gateway.
- **Agents have no internet access.** Their Podman network has no way out except a small relay container, which leads only to the gateway. Websites must be listed in `allowed_hosts`; npm, NuGet, Docker Hub and Microsoft's container registry are.
- **Agents can read `~/.agents/skills`,** but not change it. Don't keep secrets there. From the rest of your home folder, they see only their own conversation's files, and a local repo if you open one in a chat.
- **Agents can run containers, but only inside their own.** They use a separate, rootless Podman in there and have no access to the Mac's. This needs somewhat looser settings for the agent container: three capabilities that are kept away from the agent itself, no `no-new-privileges`, an unmasked `/proc`, access to `/dev/net/tun`, and the SELinux type for container engines.

**Known gaps:** Canvas's default profile gets every secret, so use `protected-chat` for your own chats. Agents share a network and could try to reach each other. `allowed_hosts` checks only the address an agent asks for, so other websites on the same servers might be reachable too.

## Files

| Path | Purpose |
|---|---|
| [start-canvas.sh](start-canvas.sh) | Starts Canvas, the gateway, the relay and the status page |
| [bin/docker](bin/docker) | Lets Canvas use Podman, isolates the agent containers and gives them your skills |
| [agent-image/](agent-image) | Adds `playwright-cli`, .NET, Aspire and nested containers to the agents' container image |
| [bin/relay.py](bin/relay.py) | Connects the isolated network to the gateway |
| [azure-devops-factory/](azure-devops-factory/README.md) | The four steps, the gateway and the status page |
| [tutorial/](tutorial) | The tutorial's screenshots and example app |
