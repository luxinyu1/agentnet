"""Direct, plaintext HTTP between independent endpoints on a trusted LAN."""
import errno
import http.client
import ipaddress
import json
import os
import sqlite3
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

NETWORKS = tuple(map(ipaddress.ip_network, (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10"
)))
LIMIT = 128 * 1024


class WorkspaceUnavailable(ValueError):
    pass


def contact_address(address):
    """Fill the default port only for local input. Wire addresses must be explicit."""
    return endpoint(address if ":" in address else f"{address}:8473")


def endpoint(address):
    host, sep, port = address.partition(":")
    ip = ipaddress.IPv4Address(host)
    if not any(ip in net for net in NETWORKS):
        raise ValueError("Use one specific LAN IPv4 address, not a public address or 0.0.0.0")
    if not sep or not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise ValueError("Expected IP:PORT")
    return str(ip), int(port)


def post(address, action, payload, key):
    source, _ = endpoint(payload["address"])
    conn = http.client.HTTPConnection(*endpoint(address), timeout=4, source_address=(source, 0))
    try:
        headers = {"Content-Type":"application/json", "Connection":"close"}
        if key:
            headers["Authorization"] = "Bearer " + key
        conn.request("POST", "/v1/"+action, json.dumps(payload), headers)
        response = conn.getresponse()
        data = json.loads(response.read(LIMIT*8))
        if response.status != 200:
            raise ValueError(data.get("error","Peer refused the request"))
        return data["result"]
    finally:
        conn.close()


class Handler(BaseHTTPRequestHandler):
    timeout = 8

    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length","0"))
            if not 0 < size <= LIMIT:
                raise ValueError("Invalid size")
            if self.path not in ("/v1/message","/v1/card","/v1/result"):
                raise ValueError("Unknown path")
            data = json.loads(self.rfile.read(size))
            auth = self.headers.get("Authorization","")
            key = auth[7:] if auth.startswith("Bearer ") else ""
            result = self.server.node.incoming(self.path[4:], data, key, self.client_address[0])
        except PermissionError:
            return self.answer(403, {"error":"Check the recipient name, source address and request credentials."})
        except WorkspaceUnavailable:
            return self.answer(409, {"error":"Workspace offline or unavailable"})
        except (KeyError, TypeError, ValueError, AttributeError, RecursionError, OverflowError):
            return self.answer(400, {"error":"Invalid or conflicting request"})
        self.answer(200, {"result":result})

    def answer(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def serve(node):
    with ThreadingHTTPServer(endpoint(node.addr), Handler) as server:
        server.node = node
        print(f"AgentNet @{node.name} listening on {node.addr} for trusted LAN requests", flush=True)
        server.serve_forever()


def serve_session(node, runtime):
    """Share a profile's port while its clients run. Another session can take over on exit."""
    from . import service
    node.load()
    if service.status(node)["state"] != "unmanaged":
        service.start(node, automatic=True)
        return
    # Profiles created before background service support still use session ownership.
    address = endpoint(node.addr)
    parent = os.getppid()
    startup = time.monotonic() + 12
    server = None
    try:
        with closing(sqlite3.connect(node.file)) as db:
            while os.getppid() == parent and not db.execute("SELECT 1 FROM service").fetchone():
                row = db.execute("SELECT runtime,state FROM sessions WHERE sid=?", (node.sid,)).fetchone()
                # SessionStart registration and the background hook may run in either order.
                if not row or row[1] == "offline":
                    if time.monotonic() >= startup:
                        return
                    time.sleep(0.25)
                    continue
                if row[0] != runtime:
                    return
                startup = 0
                if row[1] == "private":
                    if server:
                        server.server_close()
                        server = None
                    time.sleep(1)
                    continue
                if server is None:
                    try:
                        server = ThreadingHTTPServer(address, Handler)
                    except OSError as exc:
                        if exc.errno != errno.EADDRINUSE:
                            raise
                        time.sleep(1)
                        continue
                    server.node = node
                    server.timeout = 1
                server.handle_request()
    finally:
        if server:
            server.server_close()
