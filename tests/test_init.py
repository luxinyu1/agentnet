"""One-command setup, using isolated config directories and disposable receivers."""
import errno
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch, Mock

from agentnet import service, transport
from agentnet.cli import execute, parser
from agentnet.core import Node


class Setup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = patch.dict(os.environ, {"HOME":tmp.name, "AGENTNET_HOME":str(self.home/"data")}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.node = Node(self.home/"data")
        self.cli = parser()

    def run_cli(self, *args):
        return execute(self.cli.parse_args(args))

    def test_detection_prefers_route_and_filters_public_and_loopback(self):
        with patch("socket.socket") as sock, patch("socket.getaddrinfo") as names:
            route = sock.return_value.__enter__.return_value
            route.getsockname.return_value = ("192.168.3.2", 9999)
            names.return_value = [(None,None,None,None,(ip,0)) for ip in
                                  ("127.0.0.1","8.8.8.8","100.74.0.12")]
            self.assertEqual(service.detect_ip(),"192.168.3.2")
            route.connect.side_effect = OSError()
            self.assertEqual(service.detect_ip(),"100.74.0.12")
            names.side_effect = OSError()
            self.assertEqual(service.detect_ip(),"127.0.0.1")

    def test_auto_setup_and_repeat_preserve_clients_and_contacts(self):
        for folder in [".pi/agent",".codex",".claude"]:
            (self.home/folder).mkdir(parents=True)
        with patch("agentnet.service.detect_ip",return_value="192.168.3.2") as detect, \
             patch("agentnet.service.start",return_value={"state":"running"}) as start:
            result = self.run_cli("init","alice")
            self.assertEqual(result["address"],"192.168.3.2:8473")
            self.assertEqual(set(result["clients"]), {"codex","claude","pi"})
            self.assertTrue((self.home/".pi/agent/extensions/agentnet.ts").exists())
            hooks = (self.home/".codex/hooks.json").read_text()
            self.run_cli("add","bob","192.168.3.3")
            self.run_cli("init","alice")
            self.assertEqual((self.home/".codex/hooks.json").read_text(), hooks)
            detect.assert_called_once()
            self.assertEqual(self.run_cli("contacts")[0]["name"],"bob")
            with self.assertRaisesRegex(ValueError,"belongs"):
                self.run_cli("init","other")
            self.assertEqual(start.call_count,2)

    def test_cli_only_and_explicit_address(self):
        with patch("agentnet.service.detect_ip") as detect, \
             patch("agentnet.service.start",return_value={"state":"running"}):
            result = self.run_cli("init","alice","127.0.0.1:9321")
            detect.assert_not_called()
            self.assertEqual(result["clients"],[])
            self.assertEqual(result["address"],"127.0.0.1:9321")
            self.assertIn("Loopback", " ".join(result["warnings"]))
            self.assertIn("CLI only", " ".join(result["warnings"]))

    def test_uninstall_preserves_profile_and_removes_shared_integrations(self):
        self.node.init("alice","127.0.0.1")
        self.run_cli("add","bob","127.0.0.2")
        self.run_cli("install","pi","codex","claude")
        with self.node.tx() as db:
            db.execute("INSERT INTO listeners VALUES ('sid','token')")
        result = self.run_cli("uninstall")
        self.assertFalse(result["purged"])
        self.assertEqual(set(result["clients"]), {"pi","codex","claude"})
        self.assertEqual(self.run_cli("whoami")["service"]["state"], "stopped")
        self.assertEqual(self.run_cli("contacts")[0]["name"], "bob")
        with self.node.tx() as db:
            self.assertIsNone(db.execute("SELECT * FROM listeners").fetchone())
        self.assertFalse((self.home/".pi/agent/extensions/agentnet.ts").exists())
        for base in (".pi/agent", ".codex", ".claude"):
            skills = self.home/base/"skills"
            self.assertTrue(skills.is_dir())
            self.assertFalse((skills/"agentnet").exists())
            self.assertIn(str(skills/"agentnet"), result["changed"])
        self.assertEqual(json.loads((self.home/".codex/hooks.json").read_text()), {})
        self.assertEqual(self.run_cli("uninstall")["changed"], [])

    def test_uninstall_keeps_custom_files_and_cleans_old_empty_skill_dirs(self):
        self.run_cli("install","codex")
        skill = self.home/".codex/skills/agentnet"
        notes = skill/".notes"
        notes.write_text("keep")
        old = self.home/".claude/skills/agentnet"
        old.mkdir(parents=True)
        self.run_cli("uninstall","codex")
        self.assertFalse((skill/"SKILL.md").exists())
        self.assertTrue(old.is_dir())
        self.assertEqual(self.run_cli("uninstall","--purge")["changed"], [str(old)])
        self.assertFalse(old.exists())
        self.assertEqual(notes.read_text(), "keep")

    def test_uninstall_refuses_linked_skill_directory(self):
        self.run_cli("install","codex")
        skill = self.home/".codex/skills/agentnet"
        target = self.home/"shared"
        skill.rename(target)
        skill.symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(ValueError,"symlink"):
            self.run_cli("uninstall","codex")
        self.assertTrue((target/"SKILL.md").is_file())
        self.assertTrue(skill.is_symlink())

    def test_purge_only_selected_profile_and_no_recreation(self):
        self.node.init("alice","127.0.0.1")
        other = Node(self.node.file.parent, "other")
        other.init("bob","127.0.0.2")
        keep = other.file.parent/"notes.txt"
        keep.write_text("keep")
        result = self.run_cli("--profile","other","uninstall","--purge")
        self.assertTrue(result["purged"])
        self.assertEqual(result["clients"], [])
        self.assertEqual(self.run_cli("whoami")["name"], "alice")
        self.assertEqual(keep.read_text(), "keep")
        with self.assertRaises(sqlite3.OperationalError):
            with other.tx():
                pass
        self.assertFalse(self.run_cli("--profile","other","uninstall","--purge")["purged"])
        self.assertFalse(other.file.exists())

    def test_uninstall_without_init_and_selective_removal(self):
        self.run_cli("install","pi","codex")
        self.run_cli("uninstall")
        self.assertFalse(self.node.file.exists())
        self.assertFalse((self.home/".pi/agent/extensions/agentnet.ts").exists())
        self.node.init("alice","127.0.0.1")
        self.run_cli("install","pi","codex")
        with patch("agentnet.service.stop") as stop:
            with self.assertRaisesRegex(ValueError,"without client names"):
                self.run_cli("uninstall","pi","--purge")
            self.assertTrue((self.home/".pi/agent/extensions/agentnet.ts").exists())
            self.run_cli("uninstall","pi")
            stop.assert_not_called()
        self.assertFalse((self.home/".pi/agent/extensions/agentnet.ts").exists())
        self.assertTrue((self.home/".codex/skills/agentnet/SKILL.md").exists())
        self.assertTrue(self.node.file.exists())

    def test_failed_uninstall_keeps_data(self):
        self.node.init("alice","127.0.0.1")
        self.run_cli("install","codex")
        skill = self.home/".codex/skills/agentnet/SKILL.md"
        with patch("agentnet.service.stop",side_effect=ValueError("timeout")):
            with self.assertRaisesRegex(ValueError,"timeout"):
                self.run_cli("uninstall","--purge")
        self.assertTrue(skill.exists())
        skill.write_text("custom")
        with self.assertRaisesRegex(ValueError,"modified file"):
            self.run_cli("uninstall","--purge")
        self.assertEqual(skill.read_text(),"custom")
        self.assertEqual(self.node.load()["name"],"alice")

    def test_purge_refuses_unrelated_database_and_symlink(self):
        self.node.file.parent.mkdir()
        db = sqlite3.connect(self.node.file)
        db.execute("CREATE TABLE other(value)")
        db.close()
        with self.assertRaisesRegex(ValueError,"Unrecognized"):
            self.run_cli("uninstall","--purge")
        self.assertTrue(self.node.file.exists())
        link = self.node.file.parent/"link.sqlite3"
        link.symlink_to(self.node.file)
        with self.assertRaisesRegex(ValueError,"symlink"):
            self.run_cli("--profile","link","uninstall","--purge")
        self.assertTrue(link.is_symlink())

    def test_modified_config_does_not_block_other_clients(self):
        path = self.home/".codex/skills/agentnet/SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text("keep me")
        (self.home/".claude").mkdir()
        with patch("agentnet.service.start",return_value={"state":"running"}):
            result = self.run_cli("init","alice","10.0.0.2")
        self.assertEqual(result["clients"],["claude"])
        self.assertIn("codex",result["warnings"][0])
        self.assertEqual(path.read_text(),"keep me")
        self.assertFalse((self.home/".codex/hooks.json").exists())

    def test_receiver_lifecycle_and_port_fallback(self):
        workers = []
        def spawn(node, token, flexible):
            worker = threading.Thread(target=service._run, args=(node,token,flexible),daemon=True)
            worker.start()
            workers.append(worker)
            return Mock(poll=lambda:None)

        receiver = Mock()
        receiver.server_address = ("10.0.0.1",32123)
        receiver.handle_request.side_effect = lambda:time.sleep(.01)
        cm = Mock()
        cm.__enter__ = Mock(return_value=receiver)
        cm.__exit__ = Mock(return_value=False)
        with patch("agentnet.service.detect_ip",return_value="10.0.0.1"), \
             patch("agentnet.service._spawn",side_effect=spawn) as launch, \
             patch("agentnet.transport.ThreadingHTTPServer",
                   side_effect=[OSError(errno.EADDRINUSE,"busy"),cm]) as bind:
            try:
                result = self.run_cli("init","alice")
                self.assertEqual(result["address"],"10.0.0.1:32123")
                self.assertEqual(self.run_cli("whoami")["service"]["state"],"running")
                self.assertEqual(bind.call_args.args[0],("10.0.0.1",0))
                self.assertEqual(self.run_cli("init","alice")["address"],result["address"])
                with self.assertRaisesRegex(ValueError,"stop"):
                    self.run_cli("init","alice","10.0.0.2")
                transport.serve_session(self.node,"codex")
                launch.assert_called_once()
            finally:
                self.assertEqual(self.run_cli("stop")["state"],"stopped")
                for worker in workers:
                    worker.join(2)
                    self.assertFalse(worker.is_alive())
            transport.serve_session(self.node,"codex")
            launch.assert_called_once()

    def test_port_conflict_with_explicit_address(self):
        self.node.init("alice","10.0.0.1")
        with patch("agentnet.transport.ThreadingHTTPServer",
                   side_effect=OSError(errno.EADDRINUSE,"busy")) as bind:
            with self.assertRaisesRegex(ValueError,"already in use"):
                service._bind(self.node,False)
            bind.assert_called_once()

    def test_spawn_error_is_recoverable(self):
        with patch("agentnet.service._spawn",side_effect=PermissionError("denied")):
            with self.assertRaisesRegex(ValueError,"denied"):
                self.run_cli("init","alice","10.0.0.1")
        self.assertEqual(self.run_cli("whoami")["service"]["state"],"failed")
        self.assertEqual(self.run_cli("stop")["state"],"stopped")

    def test_installed_style_lifecycle_when_tcp_available(self):
        try:
            with socket.socket() as probe:
                probe.bind(("127.0.0.1",0))
                address = "127.0.0.1:" + str(probe.getsockname()[1])
        except PermissionError:
            self.skipTest("Sandbox prohibits TCP socket creation")

        def run(*args):
            return json.loads(subprocess.check_output(
                [sys.executable,"-B","-m","agentnet","--json",*args],
                cwd=Path(__file__).resolve().parents[1],timeout=20))
        try:
            first = run("init","alice",address)
            second = run("init","alice")
            self.assertEqual(first["service"]["pid"], second["service"]["pid"])
            peer = Node(self.home/"bob")
            peer.init("bob","127.0.0.1:8473" if address!="127.0.0.1:8473" else "127.0.0.1:8474")
            peer.call("add","alice",address)
            self.assertEqual(peer.call("discover","alice"),[])
            self.assertEqual(run("uninstall")["service"]["state"],"stopped")
            self.assertEqual(run("whoami")["service"]["state"],"stopped")
            run("init","alice",address)
            self.assertTrue(run("uninstall","--purge")["purged"])
        finally:
            if self.node.file.exists():
                run("stop")
        self.assertFalse(self.node.file.exists())
