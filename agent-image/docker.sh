#!/bin/sh
# docker for agents: starts Podman's Docker-compatible service when it's first needed, then runs the real CLI.
if ! curl -sf -m 5 --unix-socket /tmp/agent-podman.sock http://d/_ping >/dev/null 2>&1; then
  (
    flock -n 9 || exit 0
    setsid podman system service --time 0 "$DOCKER_HOST" >/tmp/agent-podman.log 2>&1 9>&- </dev/null &
    # Podman leaves health checks to systemd, which isn't here. Without them, depends_on would wait forever.
    setsid sh -c 'while sleep 2; do
      for id in $(podman ps -q --filter health=starting --filter health=healthy --filter health=unhealthy); do
        podman healthcheck run "$id"
      done
    done' >/dev/null 2>&1 9>&- </dev/null &
    for _ in $(seq 50); do
      curl -sf -m 1 --unix-socket /tmp/agent-podman.sock http://d/_ping >/dev/null 2>&1 && exit 0
      sleep 0.2
    done
    echo "Podman didn't start, see /tmp/agent-podman.log" >&2
  ) 9>/tmp/agent-podman.lock
fi
# Builds and containers need the gateway's proxy too, e.g. for npm install. The CLI passes it on from its config.
if [ -n "$HTTPS_PROXY" ] && [ ! -e "$DOCKER_CONFIG/config.json" ]; then
  mkdir -p "$DOCKER_CONFIG"
  # The name means something else in the agent's containers, so use the address.
  proxy="http://$(getent hosts host.docker.internal | cut -d' ' -f1):${HTTPS_PROXY##*:}"
  printf '{"proxies": {"default": {"httpsProxy": "%s", "noProxy": "%s"}}}\n' "$proxy" "$NO_PROXY" > "$DOCKER_CONFIG/config.json"
fi
exec /usr/bin/docker "$@"
