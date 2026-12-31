#!/usr/bin/env python3
"""Install or update the four Azure DevOps automations and their agent profiles in Canvas.

New automations are created switched off. Run again after changing a script or config.json.
"""

import io
import json
import tarfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

from common import AGENT_KEY, load_config
from gateway import make_key

HERE = Path(__file__).resolve().parent
CANVAS = "http://127.0.0.1:8000"
GATEWAY_LLM = "factory-gateway"
CHAT_PROFILE = "protected-chat"
KEY = (Path.home() / ".openhands/agent-canvas/api-key.txt").read_text().strip()
DISPATCHER = (
    HERE.parent
    / "node_modules/@openhands/extensions/skills/github/scripts/agent_conversation.py"
)
# name, script, agent profile, description
AUTOMATIONS = [
    ("Azure DevOps triage", "triage.py", "azure-triage",
     "Clarifies work items tagged {triage_tag} and marks them {ready_tag}."),
    ("Azure DevOps developer", "developer.py", "azure-developer",
     "Turns work items tagged {ready_tag} into pull requests in {repository}."),
    ("Azure DevOps review", "review.py", "azure-reviewer",
     "Tests and reviews each new pull request commit in {repository}."),
    ("Azure DevOps merge", "merge.py", None,
     "Approves and merges pull requests in {repository} that passed the review. No agent."),
]


def call(method, path, body=None, content_type="application/json"):
    data = body if isinstance(body, bytes) else json.dumps(body).encode() if body else None
    headers = {"X-Session-API-Key": KEY, "Content-Type": content_type}
    try:
        with urlopen(Request(CANVAS + path, data, headers, method=method), timeout=60) as r:
            raw = r.read()
    except HTTPError as error:
        raise SystemExit(f"{method} {path}: {error.code} {error.read().decode()[:500]}")
    return json.loads(raw) if raw.strip() else {}


def save_gateway_llm():
    """A copy of the Bedrock profile that uses the gateway instead of real AWS keys."""
    llm = call("GET", f"/api/profiles/{quote(config['bedrock_profile'])}")["config"]
    secret = {name for name in llm if name.startswith("aws_") or name.endswith("api_key")}
    llm = {name: value for name, value in llm.items() if name not in secret and value is not None}
    llm.update(
        api_key="unused",  # OpenHands ignores it for Bedrock, but wants one
        # The gateway reads its key from the access key ID and signs the request again itself.
        aws_access_key_id=make_key(KEY, {"role": "model"}),
        aws_secret_access_key="unused",
        aws_region_name="gateway",
        aws_bedrock_runtime_endpoint=f"http://host.docker.internal:{config['gateway_port']}/bedrock",
    )
    call("POST", f"/api/profiles/{GATEWAY_LLM}", {"llm": llm, "include_secrets": True})


def profile_id(name):
    """An agent profile that gets only its gateway key, and calls the model through the gateway."""
    profiles = {p["name"]: p for p in call("GET", "/api/agent-profiles")["profiles"]}
    current = call("GET", f"/api/agent-profiles/{name}")["profile"] if name in profiles else {}
    call("POST", f"/api/agent-profiles/{name}", {
        "agent_kind": "openhands", "mcp_server_refs": [], "integration_refs": [],
        **current,
        "name": name, "llm_profile_ref": GATEWAY_LLM, "secret_refs": [AGENT_KEY],
    })
    profiles = {p["name"]: p for p in call("GET", "/api/agent-profiles")["profiles"]}
    return profiles[name]["id"]


def create_chat_profile():
    """A profile for your own chats: no secrets, and the model only through the gateway.

    Created and selected once. After that it's yours: later runs don't change it.
    """
    if any(p["name"] == CHAT_PROFILE for p in call("GET", "/api/agent-profiles")["profiles"]):
        return
    call("POST", f"/api/agent-profiles/{CHAT_PROFILE}", {
        "agent_kind": "openhands", "name": CHAT_PROFILE,
        "llm_profile_ref": GATEWAY_LLM, "available_llm_profile_refs": [GATEWAY_LLM],
        "secret_refs": [], "mcp_server_refs": [], "integration_refs": [],
    })
    profiles = {p["name"]: p for p in call("GET", "/api/agent-profiles")["profiles"]}
    call("POST", f"/api/agent-profiles/{profiles[CHAT_PROFILE]['id']}/activate")
    print("created", CHAT_PROFILE, "| selected for new chats")


def upload(name, script):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for path in (HERE / script, HERE / "common.py", HERE / "gateway.py", DISPATCHER):
            tar.add(path, arcname=path.name)
        merged = json.dumps(config).encode()
        entry = tarfile.TarInfo("config.json")
        entry.size = len(merged)
        tar.addfile(entry, io.BytesIO(merged))
    return call("POST", f"/api/automation/v1/uploads?name={quote(name)}",
                buffer.getvalue(), "application/gzip")["tarball_path"]


config = load_config()
save_gateway_llm()
create_chat_profile()
existing = {a["name"]: a for a in call("GET", "/api/automation/v1?limit=100")["automations"]}
for name, script, profile, description in AUTOMATIONS:
    settings = {
        "description": description.format(**config),
        "tarball_path": upload(name, script),
        "entrypoint": f"python3 {script}",
        "agent_profile_id": profile_id(profile) if profile else None,
    }
    if name in existing:
        result = call("PATCH", f"/api/automation/v1/{existing[name]['id']}", settings)
    else:
        result = call("POST", "/api/automation/v1", {
            **settings,
            "name": name,
            "trigger": {"type": "cron", "schedule": "*/5 * * * *", "timezone": "Europe/Berlin"},
            "timeout": 300,
            "state": "INACTIVE",
            "tags": ["software-factory", "azure-devops"],
        })
    print("updated" if name in existing else "created", name, "| on:", result.get("enabled"))
