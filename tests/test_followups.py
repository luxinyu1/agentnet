"""Two isolated profiles, with scriptable agent turns and the real HTTP codec."""
from concurrent.futures import ThreadPoolExecutor
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from agentnet.cli import execute, parser
from agentnet.core import Node
from agentnet.transport import endpoint
from agentnet.wake import listen_for_request, next_notice
if __package__:
    from .test_agentnet import MemorySocket
else:
    from test_agentnet import MemorySocket


class Followups(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.alice = Node(self.root, 'alice', '10101010-1212-4343-8765-123456abcdef')
        self.bob = Node(self.root, 'bob', 'claude1')
        self.alice.init('alice','10.0.0.1')
        self.bob.init('bob','10.0.0.2')
        self.alice.call('register','codex','app')
        self.bob.call('register','claude','docs')
        self.alice.call('add','bob','10.0.0.2')

        def connect(conn):
            self.assertEqual((conn.host, conn.port), endpoint(self.bob.addr))
            conn.sock = MemorySocket(self.bob, conn.source_address)

        http = patch('http.client.HTTPConnection.connect',connect)
        http.start()
        self.addCleanup(http.stop)

    def test_late_answer_wakes_only_the_original_session(self):
        args = parser().parse_args(['ask','@bob/docs','private question','--wait','20'])
        with patch('agentnet.cli.Node',return_value=self.alice), patch('time.monotonic',side_effect=[0,21]):
            sent = execute(args)
        self.assertEqual(sent['answer'], {'status':'waiting'})
        with patch('agentnet.wake.time.sleep',side_effect=[None]), patch('sys.stderr',io.StringIO()) as stderr:
            with self.assertRaises(SystemExit) as wake:
                listen_for_request(self.bob,'claude')
            self.assertEqual(wake.exception.code,2)
            self.assertNotIn('private question',stderr.getvalue())
        request, = self.bob.call('inbox',1)
        self.assertEqual(request['id'],sent['id'])
        self.bob.call('reply', request['id'], 'private reply')
        other = Node(self.root,'alice','other')
        other.call('register','pi','app')
        self.assertIsNone(next_notice(other))
        # A fresh hook process has only the database and its own session id.
        caller = Node(self.root,'alice',self.alice.sid)
        with patch('agentnet.wake.time.sleep',side_effect=[None]), patch('agentnet.wake.subprocess.run') as queue:
            listen_for_request(caller,'codex')
        command = queue.call_args.args[0]
        self.assertEqual(command[:-1], ['codex','queue','--thread',caller.sid,'--message'])
        self.assertIn('inbox --notice 2', command[-1])
        self.assertNotIn('private reply',command[-1])
        self.assertNotIn('private question',command[-1])
        self.assertNotIn('bob',command[-1])
        self.assertEqual(other.call('inbox',2),[])
        answer, = caller.call('inbox',2)
        self.assertEqual((answer['kind'],answer['question'],answer['body']),
                         ('answer','private question','private reply'))
        self.assertEqual(caller.call('inbox'),[])
        self.assertIsNone(next_notice(caller))
        self.assertEqual(self.bob.call('contacts'),[])

    def test_sync_result_does_not_wake(self):
        mid = self.alice.call('ask','bob','question')['id']
        self.bob.call('reply', mid, 'ready')
        self.assertEqual(self.alice.call('result',mid)['body'],'ready')
        self.assertIsNone(next_notice(self.alice))

    def test_two_process_http_roundtrip(self):
        """Send HTTP bytes to a separate Bob process over standard input/output."""
        server = """
import sys
from pathlib import Path
from types import SimpleNamespace
from agentnet.core import Node
from agentnet.transport import Handler
from agentnet.wake import next_notice

bob = Node(Path(sys.argv[1]), 'bob', 'claude1')
bob.load()
stream = SimpleNamespace(settimeout=lambda t: None, makefile=lambda *a: sys.stdin.buffer,
                         sendall=sys.stdout.buffer.write)
Handler(stream, ('10.0.0.1', 1234), SimpleNamespace(node=bob))
notice = next_notice(bob)
if notice:
    question, = bob.call('inbox', notice['seq'])
    bob.call('reply', question['id'], 'received ' + question['body'])
"""
        root = self.root
        class PipeRequest(io.BytesIO):
            def sendall(self, data):
                self.write(data)

            def makefile(self, *args):
                response = subprocess.check_output(
                    [sys.executable, '-B', '-c', server, str(root)], input=self.getvalue(),
                    timeout=10, cwd=Path(__file__).resolve().parents[1])
                return io.BytesIO(response)

        def connect(conn):
            self.assertEqual((conn.host, conn.port), endpoint(self.bob.addr))
            conn.sock = PipeRequest()
        with patch('http.client.HTTPConnection.connect', connect):
            self.alice.call('ask','bob/docs','异步问答')
            notice = next_notice(self.alice)
            answer, = self.alice.call('inbox',notice['seq'])
            self.assertEqual(answer['body'], 'received 异步问答')

    def test_pi_event_retries_only_failed_dispatch(self):
        self.alice.call('register','pi','app')
        mid = self.alice.call('ask','bob','question')['id']
        self.bob.call('reply',mid,'answer')
        cli = parser()
        with patch('agentnet.cli.Node',return_value=self.alice), patch('time.time',return_value=1000) as clock:
            event = execute(cli.parse_args(['receive','--event']))
            self.assertEqual(event['seq'],2)
            self.assertIn('Do not reply',event['message'])
            execute(cli.parse_args(['receive','--failed','2']))
            self.assertIsNone(next_notice(self.alice))
            clock.return_value = 1002
            self.assertEqual(next_notice(self.alice),event)
            execute(cli.parse_args(['receive','--confirmed','2']))
            clock.return_value = 1400
            self.assertIsNone(next_notice(self.alice))

    def test_transient_error_does_not_block_inbound_or_resend(self):
        mid = self.alice.call('ask','bob','q')['id']
        self.bob.call('reply',mid,'a')
        self.alice.incoming('message',dict(sender='bob',to='alice',address=self.bob.addr,
                                           id='1'*24,body='other question'),'2'*64,'10.0.0.2')
        with patch('time.time',return_value=1000) as clock:
            with patch.object(self.alice,'send',side_effect=TimeoutError()) as send:
                self.assertIn('reply ID',next_notice(self.alice)['message'])
                self.assertIsNone(next_notice(self.alice))
                self.assertEqual([c.args[1] for c in send.call_args_list],['result'])
            clock.return_value = 1002
            self.assertIn('earlier question',next_notice(self.alice)['message'])
            self.assertEqual(len(self.bob.call('history','alice')),2)

    def test_private_or_changed_workspace_cannot_take_answer(self):
        mid = self.alice.call('ask','bob','q')['id']
        self.bob.call('reply',mid,'a')
        self.alice.call('close')
        with self.assertRaises(PermissionError):
            next_notice(self.alice)
        self.alice.call('open')
        self.alice.call('register','codex','different')
        self.assertIsNone(next_notice(self.alice))
        self.alice.call('register','codex','app')
        self.assertIsNotNone(next_notice(self.alice))
        self.alice.call('remove','bob')
        self.assertEqual(self.alice.call('inbox',2),[])

    def test_concurrent_listeners_claim_once(self):
        mid = self.alice.call('ask','bob','q')['id']
        self.bob.call('reply',mid,'a')
        with ThreadPoolExecutor(max_workers=4) as pool:
            events = list(pool.map(next_notice, [self.alice]*4))
        self.assertEqual(sum(map(bool,events)),1)

    def test_dormant_target_rejected_then_retry(self):
        self.bob.call('leave')
        with self.assertRaisesRegex(ValueError,'offline'):
            self.alice.call('ask','bob/docs','not delivered')
        self.assertEqual(self.bob.call('open')['status'],'online')
        self.assertEqual(self.bob.call('inbox'),[])
        mid = self.alice.call('outbox')[0]['id']
        with self.bob.tx() as db:
            db.execute('UPDATE sessions SET seen=0')
        with self.assertRaisesRegex(ValueError,'offline'):
            self.alice.call('retry',mid)
        self.bob.call('register','claude','docs')
        self.alice.call('retry',mid)
        self.bob.call('leave')
        # A lost delivery acknowledgement can still be confirmed after logout.
        with self.alice.tx() as db:
            db.execute("UPDATE messages SET state='pending' WHERE id=?",(mid,))
        self.alice.call('retry',mid)
        self.assertEqual(len(Node(self.root,'bob').call('inbox')),1)

    def test_rebound_contact_history_and_pending_followups(self):
        self.alice.call('ask','bob','old')
        self.alice.call('remove','bob')
        self.alice.call('add','bob','10.0.0.3')
        self.assertEqual(self.alice.call('history','bob'),[])
        self.assertEqual(self.alice.call('history','bob','10.0.0.2')[0]['body'],'old')
        with patch.object(self.alice,'send',side_effect=AssertionError('old question polled')):
            self.assertIsNone(next_notice(self.alice))
        self.alice.incoming('message',dict(sender='bob',to='alice',address='10.0.0.3:8473',
                                           id='2'*24,body='new'),'1'*64,'10.0.0.3')
        self.assertEqual([x['body'] for x in self.alice.call('history','bob')],['new'])
        self.alice.call('remove','bob')
        with self.assertRaisesRegex(ValueError,'Multiple addresses'):
            self.alice.call('history','bob')
