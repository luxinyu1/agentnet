"""Interactive one-to-one chat. The main thread owns the link and message ordering."""
import http.client
import queue
import sys
import threading


def refresh(node, peer, address=None):
    history = node.call("history",peer,address)
    changed = False
    for row in history:
        if row["direction"] == "out" and row["state"] == "delivered":
            try:
                if "body" in node.call("result",row["id"]):
                    changed = True
            except (ValueError, OSError, http.client.HTTPException):
                break  # keep local history readable when the endpoint is offline
    return node.call("history",peer,address) if changed else history


def chat(node, name):
    from .core import handle
    peer = handle(name)
    saved = next((c["addr"] for c in node.call("contacts") if c["name"] == peer), None)
    history = node.call("history", peer, saved)
    if not saved and not history:
        raise ValueError("No conversation. Save this contact first.")
    address = saved or history[0]["endpoint"] or "legacy"
    lines = queue.Queue()

    def read_lines():
        for line in sys.stdin:
            lines.put(line.strip())
        lines.put("/quit")

    mode = "reply only" if not saved else "contact"
    print(f"@{node.name} · @{peer}   {mode}   /quit to leave", flush=True)
    threading.Thread(target=read_lines, daemon=True).start()
    cursor = 0
    while True:
        history = refresh(node, peer, address)
        for m in history[cursor:]:
            sender = node.name if m["direction"] == "out" else peer
            # Preserve Unicode without terminal control sequences from the peer.
            text = "".join(c if c.isprintable() else " " for c in m["body"])
            state = " [pending]" if m["state"] == "pending" else ""
            print(f"@{sender}{state}  {text}", flush=True)
        cursor = len(history)
        try:
            line = lines.get(timeout=0.5)
        except queue.Empty:
            continue
        if line == "/quit":
            return
        if not line:
            continue
        try:
            requests = [m for m in node.call("inbox") if m["peer"] == peer and m["endpoint"] == address]
            if requests:
                node.call("reply", requests[0]["id"], line)
            elif saved:
                node.call("ask", peer, line, expected_address=address)
            else:
                print("No pending request. Add a contact to initiate a call.", file=sys.stderr)
        except (ValueError, PermissionError) as error:
            print(error, file=sys.stderr, flush=True)
