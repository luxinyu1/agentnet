"""Each person owns one address, one contact book and one inbox across terminals."""
from contextlib import contextmanager
import http.client
import os
import re
import secrets
import sqlite3
import time

from . import transport

ONLINE_SECONDS = 120

SCHEMA = """
CREATE TABLE IF NOT EXISTS identity(name TEXT PRIMARY KEY, addr TEXT);
CREATE TABLE IF NOT EXISTS contacts(
 name TEXT PRIMARY KEY, addr TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS sessions(
 sid TEXT PRIMARY KEY, workspace TEXT, runtime TEXT, skills TEXT DEFAULT '',
 state TEXT DEFAULT 'online', seen INTEGER);
CREATE TABLE IF NOT EXISTS messages(
 seq INTEGER PRIMARY KEY, id TEXT UNIQUE, peer TEXT, direction TEXT, body TEXT,
 parent TEXT, workspace TEXT, state TEXT, claimed TEXT, lease INTEGER, created INTEGER, receipt TEXT, endpoint TEXT);
CREATE INDEX IF NOT EXISTS dialog ON messages(peer,seq);
CREATE UNIQUE INDEX IF NOT EXISTS one_reply ON messages(parent) WHERE parent IS NOT NULL;
"""

def check(value, limit=8000):
    if not isinstance(value,str) or not value.strip() or len(value)>limit:
        raise ValueError(f"Expected nonempty text of at most {limit} characters")
    return value.strip()


def handle(value):
    value = check(value,49).removeprefix("@")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,47}",value):
        raise ValueError("Use lowercase handles, e.g. alice or dev-team")
    return value


def valid_id(value):
    if not isinstance(value,str) or not re.fullmatch("[0-9a-f]{24}",value):
        raise ValueError("Invalid message ID")
    return value


class Node:
    def __init__(self, home, profile="default", sid="", send=transport.post):
        self.file = home / (handle(profile)+".sqlite3")
        self.sid = sid
        self.send = send

    def connect(self):
        # Only init may create a database. Late hooks must not recreate a purged profile.
        return sqlite3.connect(self.file.absolute().as_uri() + "?mode=rw", uri=True)

    @contextmanager
    def tx(self):
        db = self.connect()
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        finally:
            db.close()

    def init(self, name, addr):
        self.file.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        name = handle(name)
        host, port = transport.contact_address(addr)
        addr = f"{host}:{port}"
        db = sqlite3.connect(self.file)
        try:
            os.chmod(self.file,0o600)
            db.executescript(SCHEMA)
        finally:
            db.close()
        with self.tx() as db:
            if db.execute("SELECT * FROM identity").fetchone():
                raise ValueError("Already initialized. Use a separate --profile if needed.")
            db.execute("INSERT INTO identity VALUES (?,?)",(name,addr))
        return self.load()

    def load(self):
        if not self.file.exists():
            raise ValueError("First run: agentnet init NAME")
        with self.tx() as db:
            self.name,self.addr = db.execute("SELECT * FROM identity").fetchone()
            # The early prototype kept reciprocal pairing secrets. Only explicit outgoing or
            # established contacts survive. Never convert a pending inbound request.
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version < 2:
                if any(col["name"] == "secret" for col in db.execute("PRAGMA table_info(contacts)")):
                    db.execute("ALTER TABLE contacts RENAME TO old_contacts")
                    db.execute("CREATE TABLE contacts(name TEXT PRIMARY KEY, addr TEXT UNIQUE)")
                    db.execute("""INSERT INTO contacts SELECT name,addr FROM old_contacts
                                WHERE state IN ('connected','outgoing')""")
                    db.execute("DROP TABLE old_contacts")
                    db.execute("ALTER TABLE messages ADD COLUMN receipt TEXT")
                    db.execute("ALTER TABLE messages ADD COLUMN endpoint TEXT")
                    db.execute("""UPDATE messages SET state='legacy'
                                WHERE state IN ('pending','new','delivered')""")
            if version < 3:
                # Legacy questions have no known origin. Never guess a destination.
                db.execute("""CREATE TABLE IF NOT EXISTS followups(
                    id TEXT PRIMARY KEY, sid TEXT, workspace TEXT, next_poll INTEGER, delay INTEGER)""")
                db.execute("CREATE INDEX IF NOT EXISTS due ON followups(sid,workspace,next_poll)")
                db.execute("CREATE TABLE IF NOT EXISTS notified(id TEXT PRIMARY KEY)")
                db.execute("CREATE TABLE IF NOT EXISTS listeners(sid TEXT PRIMARY KEY, token TEXT)")
                db.execute("CREATE TABLE IF NOT EXISTS wake_retry(id TEXT PRIMARY KEY, failures INTEGER, due INTEGER)")
                db.execute("CREATE INDEX IF NOT EXISTS waiting ON messages(state,seq)")
            if version < 4:
                db.execute("""CREATE TABLE IF NOT EXISTS service(
                    slot INTEGER PRIMARY KEY CHECK(slot=1), token TEXT, state TEXT,
                    updated REAL, pid INTEGER, error TEXT)""")
                db.execute("PRAGMA user_version=4")
        return {"name":self.name,"address":self.addr}

    def contact(self, db, who):
        c = db.execute("SELECT * FROM contacts WHERE name=?", (handle(who),)).fetchone()
        if not c:
            raise PermissionError("Add this contact locally first")
        return c

    def history_address(self, db, who, address=None):
        if address is not None:
            if address == "legacy":
                return None
            host, port = transport.contact_address(address)
            return f"{host}:{port}"
        contact = db.execute("SELECT addr FROM contacts WHERE name=?", (who,)).fetchone()
        if contact:
            return contact["addr"]
        rows = db.execute("SELECT DISTINCT endpoint FROM messages WHERE peer=?", (who,)).fetchall()
        if len(rows) > 1:
            choices = ", ".join(r["endpoint"] or "legacy" for r in rows)
            raise ValueError(f"Multiple addresses for @{who}. Use history {who} --address with one of {choices}")
        return rows[0]["endpoint"] if rows else None

    def transmit(self, contact, action, key="", **data):
        payload = dict(data, sender=self.name, to=contact["name"], address=self.addr)
        return self.send(contact["addr"], action, payload, key)

    def add(self, who, addr):
        who = handle(who)
        host, port = transport.contact_address(addr)
        addr = f"{host}:{port}"
        if who == self.name or addr == self.addr:
            raise ValueError("Use your peer's name and IP:PORT")
        with self.tx() as db:
            db.execute("INSERT OR IGNORE INTO contacts VALUES(?,?)", (who,addr))
            if not db.execute("SELECT 1 FROM contacts WHERE name=? AND addr=?", (who,addr)).fetchone():
                raise ValueError("Name or address already saved. Remove the old contact first.")
        return {"name":who, "addr":addr}

    def incoming(self, action, payload, key, source_ip):
        # Contacts are local to the caller. Never add a caller to our address book.
        who = handle(payload["sender"])
        addr = payload["address"]
        ip, _ = transport.endpoint(addr)
        if payload["to"] != self.name or who == self.name or ip != source_ip:
            raise PermissionError()
        with self.tx() as db:
            if action == "card":
                return self.card(db)
            if action not in ("message","result") or not re.fullmatch("[0-9a-f]{64}", key):
                raise PermissionError()
            mid = valid_id(payload["id"])
            original = db.execute("SELECT * FROM messages WHERE id=?", (mid,)).fetchone()
            if original:
                if (original["direction"] != "in" or original["peer"] != who
                        or original["endpoint"] != addr or not original["receipt"]
                        or not secrets.compare_digest(original["receipt"],key)):
                    raise PermissionError()
            if action == "result":
                if not original:
                    raise PermissionError()
                answer = db.execute("""SELECT id,body FROM messages
                    WHERE direction='out' AND parent=?""", (mid,)).fetchone()
                return dict(answer) if answer else {"status":"waiting"}
            if payload.get("parent") is not None:
                raise PermissionError("Replies are retrieved by the requester")
            body = check(payload["body"])
            ws = handle(payload["workspace"]) if payload.get("workspace") else ""
            if original:
                if (original["body"],original["workspace"]) != (body,ws):
                    raise ValueError("Conflicting message")
                return {"id":mid}
            if ws and not db.execute("""SELECT 1 FROM sessions WHERE workspace=?
                    AND state='online' AND seen>=?""",(ws,int(time.time())-ONLINE_SECONDS)).fetchone():
                raise transport.WorkspaceUnavailable("Workspace offline or unavailable")
            db.execute("""INSERT INTO messages(id,peer,direction,body,workspace,state,created,receipt,endpoint)
                VALUES(?,?,'in',?,?,'new',?,?,?)""",(mid,who,body,ws,int(time.time()),key,addr))
            return {"id":mid}

    def card(self, db):
        return [dict(r) for r in db.execute("""SELECT workspace,runtime,skills,
            CASE WHEN state='online' AND seen>=? THEN 'online' ELSE 'dormant' END AS status
            FROM sessions WHERE state!='private' ORDER BY seen DESC LIMIT 100""",(int(time.time())-ONLINE_SECONDS,))]

    def active(self, db):
        row = db.execute("SELECT * FROM sessions WHERE sid=?",(self.sid,)).fetchone()
        if row and row["state"]!="online":
            raise PermissionError("Session private or offline")
        if row:
            db.execute("UPDATE sessions SET seen=? WHERE sid=?",(int(time.time()),self.sid))
        return row

    def session(self, db, op, args):
        sid = check(self.sid,160)
        if op == "register":
            runtime, workspace = map(handle,args)
            db.execute("""INSERT INTO sessions(sid,runtime,workspace,seen) VALUES(?,?,?,?)
                ON CONFLICT(sid) DO UPDATE SET runtime=excluded.runtime,workspace=excluded.workspace,
                skills=CASE WHEN workspace=excluded.workspace THEN skills ELSE '' END,
                state=CASE WHEN state='private' THEN state ELSE 'online' END,seen=excluded.seen""",
                (sid,runtime,workspace,int(time.time())))
        row = db.execute("SELECT * FROM sessions WHERE sid=?",(sid,)).fetchone()
        if not row:
            raise ValueError("Register this session first")
        state = row["state"]
        if op != "register":
            state = {"close":"private","open":"online","leave":"offline"}[op]
            if op=="leave" and row["state"]=="private":
                state="private"
            db.execute("UPDATE sessions SET state=?,seen=? WHERE sid=?",(state,int(time.time()),sid))
            if state!="online":
                db.execute("UPDATE messages SET claimed=NULL,lease=NULL WHERE claimed=? AND state IN ('new','answer')",(sid,))
        return {"status":state,"workspace":row["workspace"]}

    def reply(self, db, parent, text, session):
        original = db.execute("SELECT * FROM messages WHERE id=? AND state='new'",
                              (valid_id(parent),)).fetchone()
        if not original:
            raise ValueError("No pending request for this ID")
        if original["claimed"] and original["claimed"] != self.sid and original["lease"] > time.time():
            raise ValueError("Already claimed by another session")
        if session and original["workspace"] and original["workspace"] != session["workspace"]:
            raise PermissionError("Different workspace")
        mid = secrets.token_hex(12)
        db.execute("UPDATE messages SET state='answered' WHERE id=?", (parent,))
        db.execute("""INSERT INTO messages(id,peer,direction,body,parent,workspace,state,created,endpoint)
                   VALUES(?,?,'out',?,?,'','ready',?,?)""",
                   (mid,original["peer"],check(text),parent,int(time.time()),original["endpoint"]))
        return {"id":mid,"parent":parent,"status":"ready"}

    def enqueue(self, db, target, text, session, expected_address, wait):
        who, sep, ws = target.partition("/")
        contact = self.contact(db,who)
        if expected_address and contact["addr"] != expected_address:
            raise PermissionError("Contact address changed. Reopen the chat.")
        mid = secrets.token_hex(12)
        db.execute("""INSERT INTO messages(id,peer,direction,body,workspace,state,created,receipt,endpoint)
            VALUES(?,?,'out',?,?,'pending',?,?,?)""",
            (mid,contact["name"],check(text),handle(ws) if sep else "",int(time.time()),
             secrets.token_hex(32),contact["addr"]))
        if session:
            db.execute("INSERT INTO followups VALUES(?,?,?,?,?)",
                       (mid, self.sid, session["workspace"], int(time.time()) + wait + 10 if wait else 0, 2))
        return mid

    def check_origin(self, db, mid):
        if not db.execute("""SELECT 1 FROM followups f JOIN sessions s
                ON s.sid=f.sid AND s.workspace=f.workspace
                WHERE f.id=? AND f.sid=? AND s.state='online'""",(mid,self.sid)).fetchone():
            raise PermissionError("Question no longer belongs to this session")

    def cached_answer(self, db, mid, background):
        row = db.execute("SELECT peer,body,id FROM messages WHERE parent=? AND direction='in'", (mid,)).fetchone()
        if row and not background:
            db.execute("DELETE FROM followups WHERE id=? AND sid=?", (mid,self.sid))
        return dict(row) if row else None

    def request(self, mid, retry=False, background=False):
        with self.tx() as db:
            self.active(db)
            if background:
                self.check_origin(db, mid)
            msg = db.execute("""SELECT * FROM messages WHERE id=? AND direction='out'
                             AND parent IS NULL""",(valid_id(mid),)).fetchone()
            if not msg:
                raise ValueError("Unknown question")
            if not retry:
                cached = self.cached_answer(db, mid, background)
                if cached:
                    return cached
            if msg["state"] not in ("pending","delivered") or (retry and msg["state"]!="pending"):
                raise ValueError("This question is no longer pending")
            c = self.contact(db,msg["peer"])
            if c["addr"] != msg["endpoint"]:
                raise PermissionError("Contact address changed")
            return msg, c

    def result(self, mid, *, background=False):
        request = self.request(mid, background=background)
        if isinstance(request, dict):
            return request
        msg, contact = request
        reply = self.transmit(contact,"result",key=msg["receipt"],id=mid)
        if reply.get("status")=="waiting":
            return {"status":"waiting"}
        rid, body = valid_id(reply["id"]), check(reply["body"])
        with self.tx() as db:
            self.active(db)
            if background:
                self.check_origin(db, mid)
            cached = self.cached_answer(db, mid, background)
            if cached:
                return cached
            if not db.execute("""SELECT 1 FROM messages WHERE id=?
                              AND state IN ('pending','delivered')""",(mid,)).fetchone():
                raise ValueError("Question cancelled")
            db.execute("""INSERT INTO messages(id,peer,direction,body,parent,workspace,state,created,endpoint)
                       VALUES(?,?,'in',?,?,'','answer',?,?)""",
                       (rid,msg["peer"],body,mid,int(time.time()),msg["endpoint"]))
            db.execute("UPDATE messages SET state='answered' WHERE id=?", (mid,))
            return self.cached_answer(db, mid, background)

    def flush(self, mid):
        msg, contact = self.request(mid,retry=True)
        try:
            ack = self.transmit(contact,"message",key=msg["receipt"],id=mid,
                                body=msg["body"],workspace=msg["workspace"])
            if ack.get("id")!=mid:
                raise ValueError("Unexpected acknowledgement")
        except (OSError, ValueError, http.client.HTTPException) as err:
            raise ValueError(f"Delivery unconfirmed ({err}). Retry: agentnet retry {mid}") from err
        with self.tx() as db:
            db.execute("UPDATE messages SET state='delivered' WHERE id=? AND state='pending'",(mid,))
        return {"id":mid,"to":msg["peer"],"status":"delivered"}

    def call(self, op, *args, expected_address=None, wait=0):
        identity = self.load()
        with self.tx() as db:
            if op in ("register","close","leave","open"):
                return self.session(db,op,args)
            row = self.active(db)
            if op=="whoami":
                return identity
            if op=="contacts":
                return [dict(r) for r in db.execute("SELECT name,addr FROM contacts ORDER BY name")]
            if op=="remove":
                who=handle(args[0])
                db.execute("DELETE FROM contacts WHERE name=?",(who,))
                db.execute("DELETE FROM followups WHERE id IN (SELECT id FROM messages WHERE peer=?)",(who,))
                db.execute("UPDATE messages SET state='cancelled' WHERE peer=? AND direction='out' AND state IN ('delivered','pending')",(who,))
                return {"removed":who}
            if op=="publish":
                if not row:
                    raise ValueError("Register a session first")
                db.execute("UPDATE sessions SET skills=? WHERE sid=?",(check(args[0],400),self.sid))
                return self.card(db)
            if op=="list":
                return self.card(db)
            if op=="history":
                who = handle(args[0])
                address = self.history_address(db, who, args[1] if len(args)>1 else None)
                return [dict(r) for r in db.execute("""SELECT id,direction,body,parent,state,workspace,created,endpoint
                    FROM messages WHERE peer=? AND endpoint IS ? ORDER BY seq""",(who,address))]
            if op=="outbox":
                return [dict(r) for r in db.execute("SELECT id,peer,body,parent FROM messages WHERE state='pending' ORDER BY seq")]
            if op in ("inbox","receive"):
                if op == "inbox" and args:
                    if not row:
                        return []
                    answer = db.execute("""SELECT a.id,a.peer,a.body,a.parent,a.endpoint,
                            q.body AS question,q.workspace,'answer' AS kind
                        FROM messages a JOIN messages q ON q.id=a.parent
                        JOIN followups f ON f.id=q.id
                        WHERE a.seq=? AND a.state='answer' AND a.claimed=? AND a.lease>?
                        AND f.sid=? AND f.workspace=?""",
                        (args[0], self.sid, int(time.time()), self.sid, row["workspace"])).fetchone()
                    if answer:
                        return [dict(answer)]
                    return [dict(r) for r in db.execute("""SELECT id,peer,body,workspace,endpoint
                        FROM messages WHERE seq=? AND state='new' AND claimed=? AND lease>?
                        AND (workspace='' OR workspace=?)""",
                        (args[0], self.sid, int(time.time()), row["workspace"]))]
                if op=="receive" and not row:
                    raise ValueError("Register a session first")
                items = [dict(r) for r in db.execute("""SELECT seq,id,peer,body,workspace,endpoint FROM messages
                    WHERE state='new' AND (workspace='' OR workspace=? OR ?=1)
                    AND (claimed IS NULL OR lease<=? OR (claimed=? AND ?='inbox'))
                    ORDER BY seq LIMIT 50""",(row["workspace"] if row else "",int(not row),
                                               int(time.time()),self.sid,op))]
                if op=="inbox" or not items:
                    return items
                db.execute("UPDATE messages SET claimed=?,lease=? WHERE id=?",
                           (self.sid,int(time.time())+300,items[0]["id"]))
                return items[:1]
            if op=="reply":
                return self.reply(db,*args,row)
            if op=="ask":
                mid = self.enqueue(db,*args,row,expected_address,wait)
            if op=="discover":
                c = self.contact(db,args[0])
        if op=="discover":
            return self.transmit(c,"card")
        if op=="add":
            return self.add(*args)
        if op=="result":
            return self.result(*args)
        if op in ("ask","retry"):
            return self.flush(args[0] if op=="retry" else mid)
        raise ValueError("Unknown command")
