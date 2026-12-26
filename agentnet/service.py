"""One local background receiver per profile, controlled through its private database."""
from contextlib import closing
import errno
import ipaddress
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
import time

from . import integrations, transport
from .core import Node, handle


START_TIMEOUT = 12
HEARTBEAT = 3


def detect_ip():
    """Ask the kernel for its preferred source address without sending a packet."""
    def usable(address):
        ip = ipaddress.IPv4Address(address)
        return not ip.is_loopback and any(ip in net for net in transport.NETWORKS)

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
            route.connect(("192.0.2.1", 9))
            address = route.getsockname()[0]
            if usable(address):
                return address
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET, socket.SOCK_STREAM):
            if usable(info[4][0]):
                return info[4][0]
    except OSError:
        pass
    return "127.0.0.1"


def _state(row):
    if not row:
        return "unmanaged"
    if row["state"] in ("running", "starting", "stopping") and time.time()-row["updated"] > START_TIMEOUT:
        return "stale"
    return row["state"]


def status(node):
    with node.tx() as db:
        row = db.execute("SELECT * FROM service").fetchone()
    state = _state(row)
    result = {"state": state}
    if state == "running":
        result["pid"] = row["pid"]
    if row and row["error"]:
        result["error"] = row["error"]
    return result


def _update(node, token, state, error=None):
    with node.tx() as db:
        db.execute("""UPDATE service SET state=?,updated=?,error=? WHERE token=?""",
                   (state, time.time(), error, token))


def _spawn(node, token, flexible):
    # Works with both the installed aaas_agentnet package and python -m agentnet.
    options = ({"creationflags":subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
               if os.name == "nt" else {"start_new_session":True})
    return subprocess.Popen(
        [sys.executable, "-m", __package__ + ".service", str(node.file.absolute()), token, str(int(flexible))],
        cwd=Path(__file__).resolve().parents[1], stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True, **options)


def start(node, *, flexible=False, automatic=False):
    """Elect a single starter. A bound socket, not process creation, signals readiness."""
    token = secrets.token_hex(16)
    with node.tx() as db:
        row = db.execute("SELECT * FROM service").fetchone()
        state = _state(row)
        if automatic and state in ("stopping", "stopped", "unmanaged"):
            return
        if state == "stopping":
            raise ValueError("Service is stopping. Retry init in a moment.")
        launch = state not in ("running", "starting")
        if launch:
            db.execute("INSERT OR REPLACE INTO service VALUES(1,?,'starting',?,NULL,NULL)",
                       (token,time.time()))
    child = None
    if launch:
        try:
            child = _spawn(node, token, flexible)
        except OSError as exc:
            _update(node, token, "failed", str(exc))
            raise
    deadline = time.monotonic() + START_TIMEOUT
    while True:
        result = status(node)
        if result["state"] == "running":
            return result
        if result["state"] != "starting":
            raise ValueError(result.get("error") or f"Service is {result['state']}")
        if (child and child.poll() is not None) or time.monotonic() >= deadline:
            message = "Background listener did not start. Run agentnet serve for diagnostics."
            if launch:
                with node.tx() as db:
                    db.execute("""UPDATE service SET state='failed',error=?
                               WHERE token=? AND state='starting'""", (message,token))
                result = status(node)
                if result["state"] == "running":
                    return result
                message = result.get("error",message)
            raise ValueError(message)
        time.sleep(0.05)


def stop(node):
    # Never signal a PID from disk. Only the owner of the recorded token responds.
    with node.tx() as db:
        row = db.execute("SELECT * FROM service").fetchone()
        if _state(row) == "running":
            db.execute("UPDATE service SET state='stopping', updated=?", (time.time(),))
        elif _state(row) != "stopping":
            db.execute("INSERT OR REPLACE INTO service VALUES(1,'','stopped',?,NULL,NULL)", (time.time(),))
    deadline = time.monotonic() + 6
    while status(node)["state"] == "stopping":
        if time.monotonic() >= deadline:
            raise ValueError("Stop requested but listener has not confirmed shutdown")
        time.sleep(0.05)
    return {"state":"stopped"}


def uninstall(node, clients, *, purge=False):
    """Stop this profile before removing shared client integrations."""
    if clients:
        if purge:
            raise ValueError("Use agentnet uninstall --purge without client names")
        return integrations.install(clients, True)

    path = node.file
    if path.is_symlink():
        raise ValueError(f"Refusing symlink: {path}")
    exists = path.exists()
    if exists:
        # AGENTNET_HOME may also contain unrelated databases.
        with node.tx() as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"identity", "contacts", "messages", "sessions"} <= tables or not db.execute(
                    "SELECT name,addr FROM identity").fetchone():
                raise ValueError(f"Unrecognized AgentNet profile: {path}")
        node.load()
        stop(node)
        with node.tx() as db:
            db.execute("DELETE FROM listeners")

    result = integrations.install([], True)
    if purge and exists:
        if status(node)["state"] != "stopped":
            raise ValueError("Service restarted during uninstall. Retry after stopping it.")
        path.unlink()
    return {**result, "profile":path.stem, "service":{"state":"stopped" if exists else "absent"},
            "purged":purge and exists,
            "next":"Restart clients. To remove the Python package, run python3 -m pip uninstall aaas-agentnet."}


def _bind(node, flexible):
    host, port = transport.endpoint(node.addr)
    try:
        return transport.ThreadingHTTPServer((host,port), transport.Handler)
    except OSError as exc:
        if exc.errno != errno.EADDRINUSE:
            raise
        if not flexible:
            raise ValueError(f"{node.addr} is already in use. Stop the other listener or specify another port.") from exc
        return transport.ThreadingHTTPServer((host,0), transport.Handler)


def _run(node, token, flexible):
    node.load()
    with _bind(node, flexible) as server:
        server.node, server.timeout = node, 0.5
        with node.tx() as db:
            if not db.execute("""UPDATE service SET state='running',pid=?,updated=?
                               WHERE token=? AND state='starting'""",
                              (os.getpid(),time.time(),token)).rowcount:
                return
            host, port = server.server_address
            node.addr = f"{host}:{port}"
            db.execute("UPDATE identity SET addr=?", (node.addr,))
        heartbeat = time.monotonic()
        with closing(node.connect()) as db:
            while db.execute("SELECT 1 FROM service WHERE token=? AND state='running'", (token,)).fetchone():
                server.handle_request()
                if time.monotonic() - heartbeat >= HEARTBEAT:
                    with db:
                        db.execute("UPDATE service SET updated=? WHERE token=?", (time.time(),token))
                    heartbeat = time.monotonic()
    _update(node, token, "stopped")


def initialize(node, name, address=None):
    name = handle(name)
    existing = node.file.exists()
    if existing:
        identity = node.load()
        if identity["name"] != name:
            raise ValueError(f"Profile belongs to @{node.name}. Use a separate --profile.")
        if address:
            host, port = transport.contact_address(address)
            requested = f"{host}:{port}"
            if requested != node.addr:
                with node.tx() as db:
                    if _state(db.execute("SELECT * FROM service").fetchone()) in ("running","starting","stopping"):
                        raise ValueError("Run agentnet stop before changing this profile's address.")
                    db.execute("UPDATE identity SET addr=?", (requested,))
                node.load()
    else:
        node.init(name, address or detect_ip())

    clients, warnings = [], []
    for client in integrations.detect_clients():
        try:
            integrations.install([client], False)
            clients.append(client)
        except (OSError, ValueError) as exc:
            warnings.append(f"{client}: {exc}")
    if not clients:
        warnings.append("CLI only. Run agentnet install after a supported client is available.")
    try:
        running = start(node, flexible=not existing and address is None)
    except (ValueError, OSError) as exc:
        installed = ", ".join(clients) or "none"
        raise ValueError(f"@{name} saved. Integrations: {installed}. Listener failed at {node.addr}: {exc}. "
                         f"Retry agentnet init {name}. {' '.join(warnings)}".rstrip()) from exc
    identity = node.load()
    if ipaddress.IPv4Address(transport.endpoint(node.addr)[0]).is_loopback:
        warnings.append("Loopback only. Other machines cannot reach this address.")
    if node.file.stem != "default":
        warnings.append(f"Launch clients with AGENTNET_PROFILE={node.file.stem}.")
    return {**identity, "clients":clients, "service":running,
            "contact":f"agentnet add {name} {node.addr}", "warnings":warnings}


if __name__ == "__main__":
    os.umask(0o077)
    path, owner, fallback = sys.argv[1:]
    receiver = Node(Path(path).parent, Path(path).stem)
    try:
        _run(receiver, owner, fallback == "1")
    except (OSError, ValueError, sqlite3.Error) as error:
        _update(receiver, owner, "failed", str(error))
        raise SystemExit(1)
