"""agentnet CLI. Commands are noninteractive and scriptable, except serve, chat and watch."""
import argparse
import http.client
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

from . import transport
from .core import Node


def parser():
    p = argparse.ArgumentParser(prog="agentnet", description="One person, one LAN address, one shared Agent inbox.")
    p.add_argument("--profile", default=os.getenv("AGENTNET_PROFILE", "default"))
    p.add_argument("--session", default=os.getenv("AGENTNET_SESSION") or os.getenv("CODEX_THREAD_ID", ""))
    p.add_argument("--json", action="store_true")
    commands = p.add_subparsers(dest="op", required=True)
    for op, spec, help_text in [
        ("init", "name", "Set up identity, client integrations and the background LAN service"),
        ("stop", "", "Stop the background service for this profile"),
        ("serve", "", "Listen on the configured trusted LAN address"),
        ("whoami", "", "Show local identity and background service status"),
        ("add", "name address", "Save a contact at IPv4[:PORT] locally (default 8473)"),
        ("remove", "name", "Forget a local address"),
        ("contacts", "", "List saved addresses"),
        ("register", "runtime workspace", "Attach current session"),
        ("publish", "description", "Describe your capabilities"),
        ("list", "", "List local workspaces and agents"),
        ("discover", "name", "Show a contact's visible workspaces"),
        ("ask", "target text", "Ask @name or @name/workspace"),
        ("send", "target text", "Alias for ask"),
        ("inbox", "", "List open questions"),
        ("receive", "", "Claim one question for this session"),
        ("reply", "id text", "Make an answer available to its requester"),
        ("outbox", "", "Show unconfirmed deliveries"),
        ("retry", "id", "Retry unconfirmed delivery"),
        ("result", "id", "Get the answer to a sent question"),
        ("history", "name", "Read the direct conversation"),
        ("chat", "name", "Live terminal chat. /quit to exit"),
        ("watch", "name", "Watch direct messages until Ctrl-C"),
        ("close", "", "Make the current session private"),
        ("open", "", "Re-enable the current session"),
        ("leave", "", "Mark this session dormant"),
        ("install", "clients*", "Install integrations for detected clients"),
        ("uninstall", "clients*", "Stop this profile and remove integrations, or remove only named clients"),
        ("hook", "runtime", "Read a client hook event on stdin"),
    ]:
        cmd = commands.add_parser(op, help=help_text)
        cmd.set_defaults(fields=[s.rstrip("*") for s in spec.split()])
        for field in spec.split():
            cmd.add_argument(field.rstrip("*"), nargs="*" if field.endswith("*") else None)
        if op == "init":
            cmd.add_argument("address", nargs="?", help="Override detected LAN IPv4[:PORT] (default 8473)")
        if op == "uninstall":
            cmd.description = help_text
            cmd.add_argument("--purge", action="store_true",
                             help="Permanently delete this profile's identity, contacts and messages (no client names)")
        if op in ("ask","send","result"):
            cmd.add_argument("--wait", type=int, default=0, metavar="SECONDS")
        if op == "hook":
            background = cmd.add_mutually_exclusive_group()
            background.add_argument("--listen", action="store_true", help=argparse.SUPPRESS)
            background.add_argument("--serve", action="store_true", help=argparse.SUPPRESS)
        if op == "inbox":
            cmd.add_argument("--notice", type=int, help="Read a question or answer assigned to this session")
        if op == "receive":
            events = cmd.add_mutually_exclusive_group()
            events.add_argument("--event", action="store_true", help=argparse.SUPPRESS)
            events.add_argument("--failed", type=int, help=argparse.SUPPRESS)
            events.add_argument("--confirmed", type=int, help=argparse.SUPPRESS)
        if op == "history":
            cmd.add_argument("--address", help="Select an archived IPv4[:PORT] or legacy history")
    return p


def execute(ns):
    home = Path(os.environ.get("AGENTNET_HOME", "~/.agentnet")).expanduser()
    node = Node(home, ns.profile, ns.session)
    if ns.op in ("init", "stop", "whoami"):
        from . import service
        if ns.op == "init":
            return service.initialize(node, ns.name, ns.address)
        identity = node.load()
        if ns.op == "stop":
            return service.stop(node)
        return {**identity, "service":service.status(node)}
    if ns.op == "serve":
        node.load()
        return transport.serve(node)
    if ns.op == "hook":
        from .integrations import hook
        return hook(node, ns.runtime, listen=ns.listen, serve=ns.serve)
    if ns.op == "install":
        from .integrations import install
        return install(ns.clients, False)
    if ns.op == "uninstall":
        from .service import uninstall
        return uninstall(node, ns.clients, purge=ns.purge)
    if ns.op == "chat":
        from .chat import chat
        return chat(node, ns.name)
    if ns.op == "watch":
        from .chat import refresh
        from .core import handle
        node.load()
        with node.tx() as db:
            address = node.history_address(db, handle(ns.name))
        if address is None:
            raise ValueError("Save this contact or select an archived conversation with history")
        cursor = 0
        while True:
            history = refresh(node, ns.name, address)
            for msg in history[cursor:]:
                print(json.dumps(msg,ensure_ascii=False),flush=True)
            cursor = len(history)
            time.sleep(1)
    op = "ask" if ns.op=="send" else ns.op
    if op == "inbox" and ns.notice is not None:
        return node.call("inbox", ns.notice)
    if op == "history":
        return node.call("history", ns.name, ns.address)
    if op == "receive" and (ns.event or ns.failed is not None or ns.confirmed is not None):
        from .wake import next_notice, failed_notice, confirm_notice
        node.load()
        if ns.event:
            return next_notice(node) or {}
        if ns.failed is not None:
            failed_notice(node, ns.failed)
        else:
            confirm_notice(node, ns.confirmed)
        return {}
    wait = max(0, getattr(ns, "wait", 0))
    result = node.call(op, *(getattr(ns, field) for field in ns.fields), wait=wait)
    if wait and "body" not in result:
        mid = result["id"] if op=="ask" else ns.id
        end = time.monotonic()+ns.wait
        while True:
            answer = node.call("result", mid)
            if "body" in answer:
                return {"id":mid,"answer":answer}
            if time.monotonic()>=end:
                with node.tx() as db:
                    db.execute("UPDATE followups SET next_poll=0 WHERE id=? AND sid=?", (mid,node.sid))
                return {"id":mid,"answer":answer}
            time.sleep(0.35)
    if wait:
        return {"id":ns.id,"answer":result}
    return result


def main():
    os.umask(0o077)
    args = sys.argv[1:]
    if "--json" in args and "--" not in args:
        args.remove("--json")
        args.insert(0, "--json")
    ns = parser().parse_args(args)
    try:
        result = execute(ns)
        if ns.op == "init" and not ns.json:
            print(f"@{result['name']} is online at {result['address']}")
            print(f"Share with trusted contacts: {result['contact']}")
            if result["clients"]:
                print("Integrations installed: " + ", ".join(result["clients"]))
                print("Restart clients and review their hooks to enable automatic replies.")
            print("Anyone who can reach this LAN address and knows your name can ask questions.")
            print("The receiver stays running. Stop it with agentnet stop.")
            for warning in result["warnings"]:
                print(f"Warning: {warning}", file=sys.stderr)
            return
        if result is not None:
            print(json.dumps(result, ensure_ascii=False, indent=None if ns.json or ns.op=="hook" else 2))
    except KeyboardInterrupt:
        pass
    except (ValueError, OSError, sqlite3.Error, http.client.HTTPException, KeyError) as exc:
        if ns.op == "hook":
            print(f"AgentNet: {exc}", file=sys.stderr)
            if ns.serve:
                raise SystemExit(1)
            return
        print(json.dumps({"error":str(exc)}) if ns.json else f"agentnet: {exc}", file=sys.stderr)
        raise SystemExit(1)
