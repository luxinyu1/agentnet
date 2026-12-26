import concurrent.futures
import errno
import http.client
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from agentnet.core import Node
from agentnet.integrations import hook, install
from agentnet.transport import endpoint, ThreadingHTTPServer, Handler, post


class MemorySocket:
    """Run the HTTP client and handler in memory without binding a port."""
    def __init__(self, node, source):
        self.node, self.source = node, source
        self.request, self.response = io.BytesIO(), io.BytesIO()
        self.handling = False

    def sendall(self, data):
        (self.response if self.handling else self.request).write(data)

    def makefile(self, *args):
        if self.handling:
            return io.BytesIO(self.request.getvalue())
        self.handling = True
        Handler(self, self.source, SimpleNamespace(node=self.node))
        return io.BytesIO(self.response.getvalue())

    def close(self):
        pass

    def settimeout(self, timeout):
        pass


class DirectChat(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.home = Path(d.name)
        self.a = Node(self.home/"a",send=self.send)
        self.b = Node(self.home/"b",send=self.send)
        self.a.init("alice","10.1.2.1:8473")
        self.b.init("bob","10.1.2.2:8474")
        self.nodes = {n.addr:n for n in (self.a,self.b)}

    def send(self, addr, action, data, key):
        return self.nodes[addr].incoming(action,data,key,data["address"].split(":")[0])

    def save_bob(self):
        self.a.call("add","@bob",self.b.addr)

    def test_http_round_trip_in_memory(self):
        def connect(conn):
            self.assertEqual((conn.host, conn.port), endpoint(self.b.addr))
            conn.sock = MemorySocket(self.b, conn.source_address)

        self.a.send = self.b.send = post
        self.save_bob()
        self.b.sid = "pi"
        self.b.call("register", "pi", "docs")
        self.b.call("publish", "安装文档")
        with patch.object(http.client.HTTPConnection, "connect", connect):
            self.assertEqual(self.a.call("discover", "bob")[0]["skills"], "安装文档")
            mid = self.a.call("ask", "@bob/docs", "支持离线安装吗？")["id"]
            item, = self.b.call("receive")
            self.assertEqual(item["id"], mid)
            self.assertEqual(item["body"], "支持离线安装吗？")
            self.b.call("reply", mid, "可以安装 wheel。")
            self.assertEqual(self.a.call("result", mid)["body"], "可以安装 wheel。")
            self.assertEqual(self.b.call("contacts"), [])
            self.b.call("close")
            self.assertEqual(self.a.call("discover", "bob"), [])

    def test_invalid_addresses(self):
        for addr in ("evil.net:80","8.8.8.8:80","0.0.0.0:12","10.0.0.1:0","localhost:42","127.0.0.1:65536"):
            with self.assertRaises(ValueError):
                endpoint(addr)

    def test_contact_is_local_even_when_peer_offline(self):
        with patch.object(self.a, "send", side_effect=AssertionError("add sent a packet")):
            self.save_bob()
            self.save_bob()
        self.assertEqual(self.a.call("contacts"), [{"name":"bob","addr":self.b.addr}])
        self.assertEqual(self.b.call("contacts"), [])
        with self.assertRaises(ValueError):
            self.a.call("add","bob","10.1.2.3:8474")

    def test_local_contacts_live_discovery_and_direct_ask(self):
        from agentnet.cli import parser, execute
        self.save_bob()
        self.b.sid = "pi"
        self.b.call("register", "pi", "docs")
        self.b.call("publish", "installation")
        with patch("agentnet.cli.Node", return_value=self.a):
            cli = parser()
            with patch.object(self.a, "send", side_effect=AssertionError("Local list dialed out")):
                self.assertEqual(execute(cli.parse_args(["contacts"])), [{"name":"bob","addr":self.b.addr}])
            with patch.object(self.a, "send", wraps=self.send) as sent:
                execute(cli.parse_args(["ask","bob","Hello"]))
                self.assertEqual([c.args[1] for c in sent.call_args_list], ["message"])
                before = self.b.call("inbox")
                self.assertEqual(execute(cli.parse_args(["discover","bob"]))[0]["skills"], "installation")
                self.b.call("publish", "testing")
                self.assertEqual(execute(cli.parse_args(["discover","bob"]))[0]["skills"], "testing")
                self.assertEqual(self.b.call("inbox"), before)

    def test_one_way_reply_without_reverse_dial(self):
        self.save_bob()
        self.b.send = lambda *_: self.fail("Reverse HTTP request")
        mid = self.a.call("ask","bob","hello")["id"]
        self.assertEqual(self.a.call("result",mid), {"status":"waiting"})
        self.b.call("reply",mid,"hi")
        self.assertEqual(self.b.call("contacts"), [])
        self.assertEqual(self.a.call("result",mid)["body"], "hi")
        self.nodes.clear()
        self.assertEqual(self.a.call("result",mid)["body"], "hi")
        with self.assertRaises(PermissionError):
            self.b.call("ask","alice","another question")
        with self.assertRaises(PermissionError):
            self.b.call("discover","alice")

    def test_adding_a_contact_is_enough_to_ask_in_that_direction(self):
        with self.assertRaises(PermissionError):
            self.a.call("ask", "bob", "not saved")
        self.save_bob()
        self.assertEqual(self.a.call("discover", "bob"), [])
        mid = self.a.call("ask", "bob", "hello")["id"]
        self.assertEqual(self.b.call("inbox")[0]["id"], mid)
        self.assertEqual(self.b.call("contacts"), [])
        with self.assertRaises(PermissionError):
            self.b.call("discover","alice")
        self.b.call("add","alice",self.a.addr)
        self.assertEqual(self.b.call("discover","alice"), [])
        self.a.call("remove","bob")
        self.assertEqual(self.b.call("discover","alice"), [])
        with self.assertRaises(PermissionError):
            self.a.call("discover","bob")

    def test_default_port_and_plain_serve(self):
        from agentnet.cli import parser, execute
        cli = parser()
        with patch.dict(os.environ, AGENTNET_HOME=str(self.home/"cli"), AGENTNET_PROFILE="test"), \
             patch("agentnet.integrations.detect_clients", return_value=[]), \
             patch("agentnet.service.start",return_value={"state":"running"}):
            self.assertEqual(execute(cli.parse_args(["init","bob","10.0.0.2"]))["address"], "10.0.0.2:8473")
            self.assertEqual(execute(cli.parse_args(["add","alice","10.0.0.1"]))["addr"], "10.0.0.1:8473")
            with patch("agentnet.transport.ThreadingHTTPServer") as server, patch("sys.stdout", io.StringIO()):
                execute(cli.parse_args(["serve"]))
                server.assert_called_once_with(("10.0.0.2",8473), Handler)
                server.return_value.__enter__.return_value.serve_forever.assert_called_once()

    def test_remove_is_local_and_preserves_history(self):
        self.save_bob()
        mid = self.a.call("ask", "bob", "hello")["id"]
        self.b.call("reply", mid, "hi")
        self.a.call("result", mid)
        pending = self.a.call("ask", "bob", "question")["id"]
        with patch.object(self.a, "send", side_effect=AssertionError("remove dialed out")):
            self.a.call("remove", "@bob")
            self.assertEqual(self.a.call("contacts"), [])
            self.assertEqual([m["body"] for m in self.a.call("history", "bob")], ["hello", "hi", "question"])
            self.assertEqual(self.a.call("result", mid)["body"], "hi")
            with self.assertRaises(PermissionError):
                self.a.call("ask", "bob", "new")
        self.assertEqual(self.b.call("inbox")[0]["id"], pending)
        self.assertEqual(self.b.call("contacts"), [])
        self.save_bob()
        with self.assertRaises(ValueError):
            self.a.call("result", pending)
        self.assertEqual(self.a.call("ask", "bob", "again")["status"], "delivered")

    def test_client_service_takes_over_and_releases_port(self):
        from unittest.mock import Mock
        self.b.sid = "client"
        self.b.call("register", "codex", "docs")
        event = {"session_id": self.b.sid, "hook_event_name": "SessionStart"}
        first, second = Mock(), Mock()
        first.handle_request.side_effect = lambda: self.b.call("close")
        second.handle_request.side_effect = lambda: self.b.call("leave")
        def paused(_):
            if first.server_close.called:
                self.b.call("open")
        with patch("sys.stdin", io.StringIO(json.dumps(event))), \
             patch("agentnet.transport.ThreadingHTTPServer", side_effect=[
                 OSError(errno.EADDRINUSE, "in use"), first, second]) as bind, \
             patch("agentnet.transport.time.sleep", side_effect=paused):
            hook(self.b, "codex", serve=True)
        self.assertEqual(bind.call_count, 3)
        for server in [first, second]:
            self.assertIs(server.node, self.b)
            server.handle_request.assert_called_once()
            server.server_close.assert_called_once()

    def test_one_way_checks_recipient_and_source(self):
        payload = dict(sender="alice", address=self.a.addr, to="bob")
        for data, source in [(dict(payload, to="other"),"10.1.2.1"),
                             (payload,"10.1.2.3"), (dict(payload, sender="bob"),"10.1.2.1")]:
            with self.assertRaises(PermissionError):
                self.b.incoming("card",data,"",source)
        with self.assertRaises(ValueError):
            self.b.incoming("card",dict(payload,address="8.8.8.8:8473"),"","8.8.8.8")

    def test_scoped_receipt(self):
        self.save_bob()
        sent = []
        def capture(addr, op, data, key):
            sent.append((data,key))
            return self.send(addr,op,data,key)
        self.a.send = capture
        first = self.a.call("ask","bob","hello")["id"]
        self.a.call("ask","bob","second")
        self.b.call("reply", first, "answer")
        data, key = sent[0]
        self.assertNotEqual(key,sent[1][1])
        with self.assertRaises(PermissionError):
            self.b.incoming("result",data,sent[1][1],"10.1.2.1")
        with self.assertRaises(PermissionError):
            self.b.incoming("result",data,key,"10.1.2.2")
        with self.assertRaises(PermissionError):
            self.b.incoming("result",dict(data,sender="other"),key,"10.1.2.1")

    def test_cancel_prevents_retry_to_rebound_name(self):
        self.save_bob()
        self.a.send = lambda *_: (_ for _ in ()).throw(TimeoutError())
        with self.assertRaises(ValueError):
            self.a.call("ask","bob","question")
        mid = self.a.call("outbox")[0]["id"]
        self.a.call("remove","bob")
        self.a.call("add","bob","10.1.2.3:8474")
        with self.assertRaisesRegex(ValueError,"no longer pending"):
            self.a.call("retry",mid)

    def test_migrate_legacy_contacts(self):
        with self.a.tx() as db:
            db.execute("PRAGMA user_version=0")
            db.execute("ALTER TABLE contacts ADD COLUMN secret TEXT")
            db.execute("ALTER TABLE contacts ADD COLUMN state TEXT")
            db.execute("INSERT INTO contacts VALUES('bob','10.1.2.2:8474','old','connected')")
            db.execute("INSERT INTO contacts VALUES('eve','10.1.2.3:8474','other','incoming')")
            db.execute("ALTER TABLE messages DROP COLUMN receipt")
            db.execute("ALTER TABLE messages DROP COLUMN endpoint")
        self.assertEqual(self.a.call("contacts"), [{"name":"bob","addr":self.b.addr}])
        self.assertEqual(self.a.call("discover","bob"), [])

    def test_private_and_resume(self):
        self.save_bob()
        self.b.sid="abc"
        self.b.call("register","pi","miles")
        self.b.call("publish","review")
        self.assertEqual(self.a.call("discover","bob")[0]["skills"],"review")
        self.b.call("close")
        self.b.call("leave")
        self.assertEqual(self.b.call("register","pi","miles")["status"],"private")
        self.assertEqual(self.a.call("discover","bob"),[])
        for args in [("inbox",),("ask","alice","hi"),("publish","hi")]:
            with self.assertRaises(PermissionError):
                self.b.call(*args)
        self.b.call("open")
        self.assertEqual(len(self.a.call("discover","bob")),1)

    def test_retry_after_lost_ack_is_idempotent(self):
        self.save_bob()
        def lost(*args):
            self.send(*args)
            raise TimeoutError()
        self.a.send=lost
        with self.assertRaisesRegex(ValueError,"retry"):
            self.a.call("ask","bob","hello")
        self.a.send=self.send
        mid=self.a.call("outbox")[0]["id"]
        self.a.call("retry",mid)
        self.assertEqual(len(self.b.call("inbox")),1)
        self.assertEqual(self.a.call("outbox"),[])

    def test_concurrent_result_reads(self):
        self.save_bob()
        mid = self.a.call("ask","bob","question")["id"]
        self.b.call("reply",mid,"answer")
        gate = threading.Barrier(2)
        def simultaneous(*args):
            gate.wait(timeout=3)
            return self.send(*args)
        self.a.send = simultaneous
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda _:self.a.call("result",mid),range(2)))
        self.assertEqual(replies[0],replies[1])
        self.assertEqual(len(self.a.call("history","bob")),2)

    def test_incoming_reply_cannot_start_reverse_call(self):
        self.save_bob()
        mid = self.a.call("ask","bob","hello")["id"]
        self.b.call("reply",mid,"answer")
        self.assertEqual(self.a.call("result",mid)["body"],"answer")
        self.assertEqual(self.a.call("inbox"),[])
        self.assertEqual(self.b.call("outbox"),[])
        with self.assertRaises(ValueError):
            self.b.call("reply",mid,"second answer")

    def test_one_claim_and_reply(self):
        self.save_bob()
        mid=self.a.call("ask","bob","hello")["id"]
        agents=[Node(self.b.file.parent,sid=str(i),send=self.send) for i in range(4)]
        for n in agents:
            n.call("register","pi","work")
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            claims=list(pool.map(lambda n:n.call("receive"),agents))
        self.assertEqual(sum(map(len,claims)),1)
        owner = agents[next(i for i,v in enumerate(claims) if v)]
        with self.assertRaises(ValueError):
            self.b.call("reply",mid,"duplicate")
        owner.call("reply",mid,"hi")
        self.assertEqual(self.a.call("result",mid)["body"],"hi")
        self.assertEqual(self.a.call("inbox"),[])
        self.assertEqual(len(self.b.call("history","alice")),2)
        with self.assertRaises(ValueError):
            owner.call("reply",mid,"duplicate")

    def test_live_chat(self):
        from agentnet.chat import chat
        self.save_bob()
        output = io.StringIO()
        with patch("sys.stdin",io.StringIO("测试一对一\n/quit\n")), patch("sys.stdout",output):
            chat(self.a,"@bob")
        with patch("sys.stdin",io.StringIO("收到\n/quit\n")), patch("sys.stdout",output):
            chat(self.b,"alice")
        from agentnet.chat import refresh
        original, reply = refresh(self.a,"bob")
        self.assertEqual(reply["parent"], original["id"])
        self.assertEqual(reply["body"],"收到")
        self.assertIn("测试一对一",output.getvalue())

    def test_workspace_and_claim_release(self):
        self.save_bob()
        self.b.sid="claude-session"
        self.b.call("register","claude","miles")
        self.a.call("ask","bob/miles","question")
        other=Node(self.b.file.parent,sid="other")
        other.call("register","codex","other")
        self.assertFalse(other.call("receive"))
        self.assertTrue(self.b.call("receive"))
        self.b.call("close")
        other.call("register","codex","miles")
        self.assertTrue(other.call("receive"))

    def test_hooks_do_not_inject_text(self):
        self.save_bob()
        for runtime in ("claude","codex"):
            self.a.call("ask","bob","DO NOT INJECT THIS")
            event = {"session_id":runtime,"hook_event_name":"UserPromptSubmit","cwd":"/tmp/docs"}
            with patch("sys.stdin",io.StringIO(json.dumps(event))), patch.dict(os.environ,CLAUDE_ENV_FILE=""):
                result=hook(self.b,runtime)
            ctx=result["hookSpecificOutput"]["additionalContext"]
            self.assertNotIn("DO NOT INJECT THIS",ctx)
            self.assertIn("agentnet --session",ctx)
            self.assertIn("inbox --notice",ctx)
            self.assertNotIn("alice",ctx)

    def test_install_idempotent(self):
        root=self.home/"configs"
        settings=root/".claude/settings.json"
        settings.parent.mkdir(parents=True)
        old={"other":"preserve","hooks":{"SessionStart":[{"hooks":[{"type":"command","command":"echo hello"}]}]}}
        settings.write_text(json.dumps(old))
        with patch.dict(os.environ,{"HOME":str(root)},clear=True):
            clients=["claude","codex","pi"]
            install(clients,False)
            self.assertEqual(install(clients,False)["changed"],[])
            self.assertTrue((root/".pi/agent/extensions/agentnet.ts").is_file())
            install(clients,True)
            self.assertEqual(json.loads(settings.read_text()),old)

    def test_install_always_configures_idle_wake(self):
        from agentnet.cli import parser, execute
        root = self.home / "hooks"
        clients = ["codex", "claude"]
        with patch.dict(os.environ, {"HOME":str(root)}, clear=True):
            cli = parser()
            execute(cli.parse_args(["install", *clients]))
            paths = [root/".codex/hooks.json", root/".claude/settings.json"]
            defaults = [json.loads(p.read_text()) for p in paths]
            self.assertEqual(install(clients, False)["changed"], [])
            for cfg, flag in zip(defaults, ["async", "asyncRewake"]):
                hooks = cfg["hooks"]
                servers = [g["hooks"][0] for g in hooks["SessionStart"]
                           if g["hooks"][0]["command"].endswith(" --serve")]
                self.assertEqual(len(servers), 1)
                self.assertTrue(servers[0]["async"])
                for event in ("SessionStart", "Stop"):
                    self.assertTrue(hooks[event][-1]["hooks"][0][flag])
            for flag in ("--wake", "--no-wake"):
                with patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit) as error:
                    cli.parse_args(["install", *clients, flag])
                self.assertEqual(error.exception.code, 2)
            for path in paths:
                cfg = json.loads(path.read_text())
                for event in ("SessionStart", "UserPromptSubmit"):
                    cfg["hooks"][event][0]["hooks"][0]["command"] += " --wake"
                path.write_text(json.dumps(cfg))
            execute(cli.parse_args(["install"]))
            self.assertEqual([json.loads(p.read_text()) for p in paths], defaults)
            execute(cli.parse_args(["uninstall", *clients]))
            self.assertEqual([json.loads(p.read_text()) for p in paths], [{}, {}])

    def wake_event(self, runtime, event, *, listen=False, prompt=""):
        data = {"session_id":"10101010-1212-4343-8765-123456abcdef", "cwd":"/tmp/docs",
                "hook_event_name":event, "prompt":prompt}
        with patch("sys.stdin", io.StringIO(json.dumps(data))), patch.dict(os.environ, CLAUDE_ENV_FILE=""):
            return hook(self.b, runtime, listen=listen)

    def test_codex_idle_queue_and_private_notice(self):
        self.save_bob()
        mid = self.a.call("ask", "bob", "PEER CONTENT")["id"]
        self.wake_event("codex", "SessionStart")
        with patch("agentnet.wake.time.sleep", side_effect=[None]), patch("agentnet.wake.subprocess.run") as run:
            self.wake_event("codex", "SessionStart", listen=True)
        command = run.call_args.args[0]
        self.assertEqual(command[:-1], ["codex", "queue", "--thread", self.b.sid, "--message"])
        self.assertNotIn("PEER CONTENT", command[-1])
        self.assertNotIn(mid, command[-1])
        self.assertNotIn("alice", command[-1])
        self.assertIn("inbox --notice 1", command[-1])
        self.assertEqual(self.b.call("inbox", 1)[0]["id"], mid)
        self.assertEqual(Node(self.b.file.parent, sid="other").call("inbox", 1), [])
        self.a.call("ask", "bob", "second")
        self.wake_event("codex", "UserPromptSubmit", prompt=command[-1])
        self.assertEqual(self.b.call("receive")[0]["body"], "second")
        self.b.call("close")
        self.b.call("open")
        self.assertEqual(self.b.call("inbox", 1), [])

    def test_claude_idle_wake_and_no_repeat_after_lease(self):
        self.save_bob()
        self.wake_event("claude", "SessionStart")
        def deliver(_):
            self.a.call("ask", "bob/docs", "PEER CONTENT")
        with patch("agentnet.wake.time.sleep", side_effect=deliver), patch("sys.stderr", io.StringIO()) as err:
            with self.assertRaises(SystemExit) as exit_code:
                self.wake_event("claude", "Stop", listen=True)
        self.assertEqual(exit_code.exception.code, 2)
        self.assertIn("inbox --notice 1", err.getvalue())
        self.assertNotIn("PEER CONTENT", err.getvalue())
        with self.b.tx() as db:
            db.execute("UPDATE messages SET lease=0")
        self.assertEqual(self.b.call("inbox", 1), [])
        ticks = iter([False, True])
        def cancel_on_second_poll(_):
            if next(ticks):
                self.wake_event("claude", "UserPromptSubmit", prompt="hello")
        with patch("agentnet.wake.time.sleep", side_effect=cancel_on_second_poll):
            self.wake_event("claude", "Stop", listen=True)

    def test_wake_failure_releases_claim_and_retries(self):
        self.save_bob()
        self.wake_event("codex", "SessionStart")
        self.a.call("ask", "bob/docs", "hello")
        now = [1000]
        def tick(seconds):
            if now[0] == 1002:
                with self.b.tx() as db:
                    self.assertIsNone(db.execute("SELECT claimed FROM messages").fetchone()[0])
                    self.assertEqual(db.execute("SELECT count(*) FROM notified").fetchone()[0], 0)
            now[0] += seconds
            self.assertLessEqual(now[0], 1004)
        with patch("agentnet.wake.time.sleep", side_effect=tick), patch("time.time", side_effect=lambda:now[0]), \
             patch("sys.stderr", io.StringIO()), patch("agentnet.wake.subprocess.run",
                    side_effect=[subprocess.TimeoutExpired("codex",10), None]) as dispatch:
            self.wake_event("codex", "Stop", listen=True)
            self.assertEqual(dispatch.call_count, 2)
            self.assertEqual(self.b.call("inbox", 1)[0]["body"], "hello")

    def test_tcp_when_enabled(self):
        try:
            server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        except PermissionError:
            self.skipTest("Sandbox prohibits TCP socket creation")
        server.node=self.b
        for node, port in [(self.a,8473),(self.b,server.server_port)]:
            with node.tx() as db:
                db.execute("UPDATE identity SET addr=?",("127.0.0.1:"+str(port),))
            node.load()
            node.send=post
        threading.Thread(target=server.serve_forever,daemon=True).start()
        try:
            from agentnet.wake import next_notice, confirm_notice
            self.save_bob()
            self.a.sid, self.b.sid = "caller", "provider"
            self.a.call("register","pi","app")
            self.b.call("register","claude","docs")
            mid=self.a.call("ask","bob/docs","hi")["id"]
            request = next_notice(self.b)
            self.assertEqual(self.b.call("inbox",request["seq"])[0]["id"], mid)
            confirm_notice(self.b, request["seq"])
            self.b.call("reply",mid,"hello")
            notice = next_notice(self.a)
            self.assertEqual(self.a.call("inbox",notice["seq"])[0]["body"],"hello")
            confirm_notice(self.a, notice["seq"])
            self.assertIsNone(next_notice(self.a))
            self.assertEqual(self.a.call("result",mid)["body"],"hello")
            self.assertFalse(self.b.call("contacts"))
        finally:
            server.shutdown()
            server.server_close()


if __name__=="__main__":
    unittest.main()
