"""One-command setup, using isolated config directories and disposable receivers."""
import errno
import json
import os
from pathlib import Path
import socket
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
        finally:
            run("stop")
        self.assertEqual(run("whoami")["service"]["state"],"stopped")
