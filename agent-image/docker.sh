#!/bin/sh
# docker for agents: starts Podman's Docker-compatible service when it's first needed, then runs the real CLI.
running() { curl -sf -m 5 --unix-socket /tmp/agent-podman.sock http://d/_ping >/dev/null 2>&1; }

# Podman leaves health checks to systemd, which isn't here. Without them, depends_on would wait forever.
# This runs each one at its own interval, for as long as the service ($1) runs.
health_checks='
while sleep 1 && kill -0 "$1"; do
  for id in $(podman ps -q --filter health=starting --filter health=healthy --filter health=unhealthy); do
    interval=$(podman inspect --format "{{.Config.Healthcheck.Interval.Seconds}}" "$id")
    last=/tmp/agent-health-$id
    [ -n "$(find "$last" -newermt "-$interval seconds")" ] && continue
    touch "$last"
    flock -n "$last" podman healthcheck run "$id" &  # a hanging check must not hold up the others
  done
done'

if ! running; then
  (
    flock 9
    running && exit  # another docker command has just started it
    setsid podman system service --time 0 "$DOCKER_HOST" >/tmp/agent-podman.log 2>&1 9>&- </dev/null &
    setsid sh -c "$health_checks" sh $! >/dev/null 2>&1 9>&- </dev/null &
    for _ in $(seq 50); do
      running && exit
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
