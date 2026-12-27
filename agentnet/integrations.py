"""Install only namespaced hooks and skills. No trust settings are changed."""
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
import tempfile

ASSETS = Path(__file__).parent / "assets"
PREVIOUS_ASSETS = {
    "SKILL.md": {"01ff8040a2770b30cf0425264906af046f426605398e84133c43c85830fa375d",
                 "b8c3c13b5f802871b00cb186fe704f23cbd474e301ffe6a2fd306ec15cd210b0",
                 "95a9ba851751fa6e838820743e7a8e5c5961cdb605d594301b7821ae957ad5c4"},
    "agentnet.ts": {"1f19a4e5cc47dd03ef6f4baea79fca3813dc5a3c793d8b7c9821625ea0ee45a1",
                    "add88ae013f21633a06d1fe1b61f7ef59adc33e750b98ebbc05b26b8a471a02d"},
}


def hook(client, runtime, *, listen=False, serve=False):
    event = json.load(sys.stdin)
    if event.get("agent_id") or not client.file.exists():
        return
    sid = event["session_id"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", sid):
        raise ValueError("Invalid session id")
    client.sid = sid
    what = event["hook_event_name"]
    if serve:
        if what == "SessionStart" and runtime in ("claude", "codex", "pi"):
            from .transport import serve_session
            serve_session(client, runtime)
        return
    if listen:
        if what in ("SessionStart", "Stop") and runtime in ("claude", "codex"):
            from .wake import listen_for_request
            listen_for_request(client, runtime)
        return
    if what == "SessionEnd":
        client.call("leave")
        return
    folder = Path(event.get("cwd") or os.getcwd()).name.lower()
    workspace = re.sub("[^a-z0-9_.-]", "-", folder).strip("._-")[:48] or "workspace"
    state = client.call("register", runtime, workspace)
    if runtime == "claude" and what == "SessionStart" and os.getenv("CLAUDE_ENV_FILE"):
        with open(os.environ["CLAUDE_ENV_FILE"], "a") as f:
            f.write(f"\nexport AGENTNET_SESSION={shlex.quote(sid)}\n")
    if what == "UserPromptSubmit" and event.get("prompt","").strip() in ("/close","/open","agentnet close","agentnet open"):
        action = event["prompt"].strip().split()[-1].lstrip("/")
        status = client.call(action)["status"]
        return {"decision":"block", "reason":f"AgentNet: {status}"}
    if state["status"] == "private":
        return
    context = f"AgentNet active. Use agentnet --session {sid} for this session. See agentnet skill."
    if what == "UserPromptSubmit":
        from .wake import cancel_listener, reminder, REMINDER
        cancel_listener(client)
        if event.get("prompt", "").startswith(REMINDER):
            return
        pending = client.call("receive")
        if not pending:
            return
        context += " " + reminder(sid, pending[0]["seq"], "new")
    elif what != "SessionStart":
        return
    return {"hookSpecificOutput":{"hookEventName":what, "additionalContext":context}}


def atomic(path, content):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        f.write(content)
    os.replace(f.name, path)


def hook_rules(key):
    command = f"agentnet hook {key}"
    for event in ("SessionStart", "UserPromptSubmit", "SessionEnd"):
        yield event, {"hooks":[{"type":"command", "command":command, "timeout":12}]}
    yield "SessionStart", {"hooks":[{"type":"command", "command":command + " --serve",
                                    "async":True, "timeout":86400}]}
    background = "asyncRewake" if key == "claude" else "async"
    for event in ("SessionStart", "Stop"):
        yield event, {"hooks":[{"type":"command", "command":command + " --listen",
                                 background:True, "timeout":86400}]}


def client_dirs():
    root = Path.home()
    return {"pi":Path(os.getenv("PI_CODING_AGENT_DIR", root/".pi/agent")),
            "claude":Path(os.getenv("CLAUDE_CONFIG_DIR", root/".claude")),
            "codex":Path(os.getenv("CODEX_HOME", root/".codex"))}


def detect_clients():
    return [key for key, path in client_dirs().items() if shutil.which(key) or path.is_dir()]


def install(clients, remove):
    dirs = client_dirs()
    clients = clients or detect_clients()
    if (not clients and not remove) or set(clients)-set(dirs):
        raise ValueError("Choose installed clients: claude, codex, pi")
    changes = {}
    skill_dirs = []
    for key in clients:
        base = dirs[key]
        skill_dir = base/"skills/agentnet"
        if skill_dir.is_symlink():
            raise ValueError(f"Refusing symlink: {skill_dir}")
        if remove and skill_dir.is_dir():
            skill_dirs.append(skill_dir)
        files = {skill_dir/"SKILL.md": (ASSETS/"agentnet/SKILL.md").read_text()}
        if key == "pi":
            files[base/"extensions/agentnet.ts"] = (ASSETS/"pi.ts").read_text()
        else:
            path = base/("settings.json" if key=="claude" else "hooks.json")
            original = path.read_text() if path.exists() else "{}"
            cfg = json.loads(original)
            if not isinstance(cfg, dict) or not isinstance(cfg.get("hooks",{}), dict):
                raise ValueError(f"Unexpected hook config: {path}")
            hooks = cfg.setdefault("hooks", {})
            for event, rule in hook_rules(key):
                groups = hooks.get(event, [])
                if not isinstance(groups, list):
                    raise ValueError(f"Invalid {event} hooks in {path}")
                # Clean up the exact command written by the previous installer.
                if event in ("SessionStart", "UserPromptSubmit") and rule["hooks"][0]["command"] == f"agentnet hook {key}":
                    old = {"hooks":[{"type":"command", "command":f"agentnet hook {key} --wake", "timeout":12}]}
                    if old in groups:
                        if remove or rule in groups:
                            groups.remove(old)
                        else:
                            groups[groups.index(old)] = rule
                if remove and rule in groups:
                    groups.remove(rule)
                elif not remove and rule not in groups:
                    groups.append(rule)
                if groups:
                    hooks[event] = groups
                else:
                    hooks.pop(event, None)
            if not hooks:
                cfg.pop("hooks")
            if cfg != json.loads(original):
                changes[path] = json.dumps(cfg, indent=2, ensure_ascii=False)+"\n"
        for path, text in files.items():
            if path.is_symlink():
                raise ValueError(f"Refusing symlink: {path}")
            old_asset = path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() in PREVIOUS_ASSETS[path.name]
            if path.exists() and path.read_text() != text and not old_asset:
                raise ValueError(f"Will not overwrite modified file: {path}")
            if remove and path.exists():
                changes[path] = None
            elif not remove and (not path.exists() or old_asset):
                changes[path] = text
    for path, content in changes.items():
        if path.is_symlink():
            raise ValueError(f"Refusing symlink: {path}")
    for path, content in changes.items():
        if content is None:
            path.unlink()
        else:
            atomic(path, content)
    # Also clean up empty directories left by older uninstallers.
    for path in skill_dirs:
        try:
            path.rmdir()
        except OSError as exc:
            if exc.errno not in (errno.ENOENT, errno.ENOTEMPTY, errno.EEXIST):
                raise
        else:
            changes[path] = None
    return {"clients":clients, "changed":[str(p) for p in changes],
            "next":"Restart clients." if remove else
            "Restart clients and review hooks. Anyone on the trusted LAN who knows your name "
            "and address can request a model response while your session is open."}
