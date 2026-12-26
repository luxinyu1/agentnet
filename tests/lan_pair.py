"""Opt-in two-host protocol test with disposable profiles and scripted agent turns."""
import argparse
from pathlib import Path
import secrets
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentnet.core import Node
from agentnet.transport import Handler, ThreadingHTTPServer, contact_address, endpoint
from agentnet.wake import confirm_notice, next_notice


def read_notice(node, deadline):
    while time.monotonic() < deadline:
        notice = next_notice(node)
        if notice:
            confirm_notice(node, notice["seq"])
            item, = node.call("inbox", notice["seq"])
            return item
        time.sleep(0.25)
    raise TimeoutError("Timed out waiting for an AgentNet notification")


def receive(bob, alice_addr):
    fetched = threading.Event()

    class Receiver(Handler):
        def do_POST(self):
            if self.client_address[0] != endpoint(alice_addr)[0]:
                self.send_error(403)
                return
            super().do_POST()

        def answer(self, code, data):
            super().answer(code, data)
            if self.path == "/v1/result" and code == 200 and "body" in data["result"]:
                fetched.set()

    with ThreadingHTTPServer(endpoint(bob.addr), Receiver) as server:
        server.node = bob
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            print(f"Listening at {bob.addr} for up to 120 seconds", flush=True)
            deadline = time.monotonic() + 120
            question = read_notice(bob, deadline)
            if question["endpoint"] != alice_addr or question["peer"] != "test-alice":
                raise ValueError("Unexpected sender")
            time.sleep(3)  # Return after the caller's first result check.
            bob.call("reply", question["id"], "ack " + question["body"])
            if not fetched.wait(max(0, deadline - time.monotonic())) or bob.call("contacts"):
                raise RuntimeError("One-way retrieval check failed")
        finally:
            server.shutdown()
            thread.join()


def ask(alice, bob_addr):
    alice.call("add", "test-bob", bob_addr)
    question = secrets.token_hex(12)
    sent = alice.call("ask", "test-bob/docs", question)
    answer = read_notice(alice, time.monotonic() + 60)
    if (answer["kind"] != "answer" or answer["parent"] != sent["id"]
            or answer["body"] != "ack " + question or next_notice(alice)):
        raise RuntimeError("Expected one correctly correlated answer")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=("alice","bob"))
    parser.add_argument("alice_address")
    parser.add_argument("bob_address")
    args = parser.parse_args()
    addresses = {}
    for role, value in [("alice",args.alice_address), ("bob",args.bob_address)]:
        host, port = contact_address(value)
        addresses[role] = f"{host}:{port}"
    with tempfile.TemporaryDirectory() as tmp:
        node = Node(Path(tmp), sid="test-session")
        node.init("test-" + args.role, addresses[args.role])
        node.call("register", "test", "docs" if args.role == "bob" else "app")
        if args.role == "bob":
            receive(node, addresses["alice"])
        else:
            ask(node, addresses["bob"])
        print(f"{args.role} passed")


if __name__ == "__main__":
    main()
