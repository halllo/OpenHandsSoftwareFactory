#!/usr/bin/env bash
# Starts OpenHands Agent Canvas on this Mac; each conversation runs in its own Podman container.
# Extra arguments go to agent-canvas. Keep its port: the factory expects Canvas on 8000.
set -euo pipefail
cd "$(dirname "$0")"

podman info >/dev/null 2>&1 || { echo "Podman is not reachable. Run: podman machine start" >&2; exit 1; }

# bin/docker makes Podman work with the way Canvas calls docker, and isolates the agents.
export CANVAS_REAL_HOME="$HOME"
export PATH="$PWD/bin:$PATH"

export OH_CONVERSATION_RUNTIME=docker
# Agent Server 1.73.1, the version agent-canvas 1.60.0 pins. Update both together.
agent_server=ghcr.io/openhands/agent-server@sha256:00e941ec17090190bf44298fb522ac5127970f31a1dff79e40e6d5048a168d9d
# Agents use that image plus the tools in agent-image/. It's built once, and again when that folder or the
# base changes.
if [[ -z "${OH_CONVERSATION_IMAGE:-}" ]]; then
  version="$( (echo "$agent_server"; cat agent-image/*) | shasum -a 256 | cut -c1-12)"
  OH_CONVERSATION_IMAGE="localhost/openhands-agent:$version"
  podman image exists "$OH_CONVERSATION_IMAGE" ||
    podman build --build-arg BASE="$agent_server" --build-arg AGENT_UID="$(id -u)" -t "$OH_CONVERSATION_IMAGE" agent-image
  # Canvas turns off the agents' browser tool for images it doesn't know, unless told they have one.
  export OH_CONVERSATION_IMAGE_HAS_BROWSER=1
  # Tells bin/docker that agents can run containers in this image.
  export AGENT_CONTAINERS=1
fi
export OH_CONVERSATION_IMAGE
# Per-conversation limits. The upstream default is 4g, half of this 8 GB Podman machine.
export OH_CONVERSATION_CONTAINER_MEMORY="${OH_CONVERSATION_CONTAINER_MEMORY:-2g}"
export OH_CONVERSATION_CONTAINER_CPUS="${OH_CONVERSATION_CONTAINER_CPUS:-2}"
# A finished agent's container keeps about 500 MB; stop it after 5 minutes instead of 20.
# Opening the conversation starts it again.
export OH_CONVERSATION_IDLE_TTL_SECONDS="${OH_CONVERSATION_IDLE_TTL_SECONDS:-300}"
# Docker mode listens on all interfaces by default. Podman on macOS reaches loopback, so stay local.
export OH_BIND_HOST=127.0.0.1
# Containers call back to Canvas under this name; a loopback listener rejects it with 403 otherwise.
export OH_ALLOWED_HOSTS="${OH_ALLOWED_HOSTS:-host.docker.internal}"
export AGENT_CANVAS_DISABLE_TELEMETRY="${AGENT_CANVAS_DISABLE_TELEMETRY:-1}"

# Agents get a network without internet access. The relay is their only way out, to the gateway.
export AGENT_RELAY_IP=10.213.77.2
AGENT_GATEWAY_PORT="$(cd azure-devops-factory && python3 -B -c 'from common import load_config; print(load_config()["gateway_port"])')"
export AGENT_GATEWAY_PORT
podman network exists openhands-agents ||
  podman network create --internal --disable-dns --subnet 10.213.77.0/24 openhands-agents >/dev/null
podman rm -f openhands-relay >/dev/null 2>&1 || true
podman create --name openhands-relay --network "openhands-agents:ip=$AGENT_RELAY_IP" --network podman \
  --add-host host.docker.internal:host-gateway --cap-drop ALL --security-opt no-new-privileges \
  --read-only --user 65534:65534 --memory 64m -v "$PWD/bin/relay.py:/relay.py:ro" \
  --entrypoint python3 "$OH_CONVERSATION_IMAGE" /relay.py "$AGENT_RELAY_IP" "$AGENT_GATEWAY_PORT" >/dev/null
podman start openhands-relay >/dev/null
# A change to agent-image/ leaves the previous image behind, over 6 GB. Remove those that no container uses.
if [[ -n "${AGENT_CONTAINERS:-}" ]]; then
  podman images --format '{{.Repository}}:{{.Tag}}' localhost/openhands-agent |
    grep -vxF "$OH_CONVERSATION_IMAGE" | xargs podman rmi >/dev/null 2>&1 || true
fi

mkdir -p "$HOME/.openhands"  # Canvas creates it too, but only later
# Holds the real Azure DevOps and Bedrock credentials for the factory's agents. Stops with Canvas.
python3 -B azure-devops-factory/gateway.py >>"$HOME/.openhands/factory-gateway.log" 2>&1 &
# Shows each work item's phase, agent and cost. Only for this Mac; stops with Canvas too.
python3 -B azure-devops-factory/status.py >>"$HOME/.openhands/factory-status.log" 2>&1 &

exec ./node_modules/.bin/agent-canvas "$@"
