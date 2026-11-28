# autopilot in a box (v3 U35): the one place where `--permission-mode bypassPermissions` is acceptable.
# See docs/reference/sandbox.md. Build:   docker build -t autopilot .
# Run a lane on the repo in the current directory (mounted at /work, nothing else of the host is visible):
#   docker run --rm -it -v "$PWD":/work -v autopilot-state:/home/agent/.autopilot \
#     -e ANTHROPIC_API_KEY autopilot run docs/AUTOPILOT-mygoal.md --backend headless --foreground \
#     --for 8h --permission-mode bypassPermissions
# Python slim for autopilot (stdlib only), git for the proof, Node for the agent CLIs (Gemini CLI needs Node 20+).
ARG PYTHON_IMAGE=python:3.12-slim-bookworm
ARG NODE_IMAGE=node:22-bookworm-slim

FROM ${NODE_IMAGE} AS node

FROM ${PYTHON_IMAGE}
# Which agent CLIs to install (npm package names, space-separated). Add @openai/codex or @google/gemini-cli,
# or pass an empty string for none: docker build --build-arg AGENT_CLIS="@anthropic-ai/claude-code @openai/codex" .
ARG AGENT_CLIS="@anthropic-ai/claude-code"
# Match your host user so files the lane writes into the mounted repo stay yours: --build-arg UID=$(id -u)
ARG UID=1000
ARG GID=1000

RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates openssh-client \
    && rm -rf /var/lib/apt/lists/*

COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && if [ -n "$AGENT_CLIS" ]; then npm install -g $AGENT_CLIS && npm cache clean --force; fi

COPY . /opt/autopilot
RUN pip install --no-cache-dir /opt/autopilot && rm -rf /opt/autopilot/build

# A non-root user: the agent can't touch the system, and Claude Code won't skip permissions as root anyway.
RUN groupadd --gid "$GID" agent \
    && useradd --uid "$UID" --gid "$GID" --create-home --shell /bin/bash agent \
    && mkdir -p /work /home/agent/.autopilot \
    && chown agent:agent /work /home/agent/.autopilot
USER agent
# The mounted repo is owned by the host uid; let git work in it either way. No caffeinate/systemd-inhibit in a box.
RUN git config --global --add safe.directory /work
ENV HOME=/home/agent \
    AUTOPILOT_NO_CAFFEINATE=1 \
    PYTHONDONTWRITEBYTECODE=1
WORKDIR /work
VOLUME ["/home/agent/.autopilot"]

ENTRYPOINT ["autopilot"]
CMD ["--help"]
