# The Agent Server image plus three things for agents: playwright-cli, .NET with Aspire, and containers of their own.
# start-canvas.sh passes the base image and builds this again when this folder or the base changes.
ARG BASE
FROM ${BASE}
ARG AGENT_UID
USER root
RUN npm install --global --no-fund --no-audit @playwright/cli@0.1.27 && npm cache clean --force
COPY playwright-cli.json /etc/playwright-cli.json

# .NET 10 and 11, and the Aspire CLI. The newer SDK comes last, because both bring the dotnet command.
# The CLI hangs without a message if it can't write to its own folder, so that belongs to the agent.
# Aspire has to use podman directly: it rejects our docker, which reports Podman's version number.
COPY --from=mcr.microsoft.com/dotnet/sdk:10.0.405 /usr/share/dotnet /usr/share/dotnet
COPY --from=mcr.microsoft.com/dotnet/sdk:11.0.101 /usr/share/dotnet /usr/share/dotnet
ENV DOTNET_ROOT=/usr/share/dotnet \
    DOTNET_CLI_TELEMETRY_OPTOUT=1 \
    ASPIRE_CLI_TELEMETRY_OPTOUT=1 \
    ASPIRE_CONTAINER_RUNTIME=podman \
    DOTNET_NOLOGO=1
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends libicu76 && rm -rf /var/lib/apt/lists/* && \
    ln -s /usr/share/dotnet/dotnet /usr/local/bin/dotnet && \
    export HOME=/tmp/setup-home && mkdir $HOME && \
    dotnet tool install Aspire.Cli --version 17.0.2 --tool-path /usr/local/share/aspire && \
    /usr/local/share/aspire/aspire setup --non-interactive && chown -R "$AGENT_UID" /usr/local/share/aspire && \
    ln -s /usr/local/share/aspire/aspire /usr/local/bin/aspire && rm -rf $HOME /tmp/NuGetScratch*

# Rootless Podman, so that agents can run containers inside their own. They use it through docker and
# docker compose. It needs to gain two rights through newuidmap and newgidmap, so bin/docker can't set
# no-new-privileges. In return, no other program in this image can gain any.
RUN apt-get update -qq && \
    apt-get install -y -qq --no-install-recommends podman uidmap passt netavark aardvark-dns crun nftables libcap2-bin && \
    rm -rf /var/lib/apt/lists/* && \
    find / -xdev -type f -perm /6000 -exec chmod a-s {} + && \
    setcap cap_setuid=ep /usr/bin/newuidmap && setcap cap_setgid=ep /usr/bin/newgidmap && \
    echo "$AGENT_UID:100000:65536" | tee /etc/subuid > /etc/subgid && \
    mkdir -m 777 /var/lib/agent-containers
COPY containers.conf storage.conf /etc/containers/
COPY docker.sh /usr/local/bin/docker

# .NET's build servers would stay in memory after a build, and an agent has only 2 GB.
ENV MSBUILDDISABLENODEREUSE=1 UseSharedCompilation=false

# Use the image's own Chromium: agents can't download browsers. Snapshots and screenshots go to
# /tmp, so agents don't commit them by accident.
ENV PLAYWRIGHT_MCP_CONFIG=/etc/playwright-cli.json \
    PLAYWRIGHT_MCP_OUTPUT_DIR=/tmp/playwright-cli \
    PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 \
    CONTAINERS_STORAGE_CONF=/etc/containers/storage.conf \
    DOCKER_HOST=unix:///tmp/agent-podman.sock \
    DOCKER_CONFIG=/tmp/agent-docker \
    DOCKER_BUILDKIT=0
USER openhands
# Podman also gives the capabilities from bin/docker to the first process. Take them away from it: with
# SETUID, an agent could become root. Only newuidmap and newgidmap can still use them.
ENTRYPOINT ["setpriv", "--inh-caps=-all", "--ambient-caps=-all", "tini", "--", "/usr/local/bin/openhands-agent-server"]
