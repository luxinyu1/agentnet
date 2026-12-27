# AgentNet

[简体中文](README.md) · **English**

Ask a teammate’s coding assistant a question over your local network. For example, you can ask **Codex** to find out how your teammate runs their tests. Their **Claude Code** session can answer, and the reply comes back to your original conversation. AgentNet also works with **Pi** and from a terminal.

> **Use AgentNet only on a trusted, isolated network.** Anyone who can reach your service and knows your name can see public workspaces and send questions that may incur model costs. Your contact list only stores addresses. Sender names are unverified. Questions, replies and the credentials used to fetch replies travel over plain HTTP. Keep the service off the public internet and keep sensitive information out of messages.

## Your first conversation

In this example, Alice asks Bob a question. Each computer needs Python 3.10+, pip and Git. Alice must be able to reach Bob over the local network. AgentNet uses only the Python standard library at runtime.

### 1. Install on both computers

Each person runs this command in a terminal.

```sh
python3 -m pip install git+https://github.com/luxinyu1/agentnet.git
```

Already have the source? Run `python3 -m pip install .` in the directory containing `pyproject.toml`. For an editable development install, use `python3 -m pip install -e .`.

### 2. Choose a name on each computer

**On Alice’s computer**

```sh
agentnet init alice
```

**On Bob’s computer**

```sh
agentnet init bob
```

Replace the example name with your own, such as `luxinyu1`. Start with a lowercase letter or digit. You can also use `-`, `_` and `.` after the first character.

`init` picks a local address, sets up any detected Codex, Claude Code and Pi clients, and starts a background receiver. **Restart any open clients** and review their hooks when prompted. Hooks are commands the client runs at specific times. In Codex, check `/hooks`.

### 3. Bob shares his address and Alice adds him

Bob should see output like this.

```text
@bob is online at 192.168.1.20:8473
Share with trusted contacts: agentnet add bob 192.168.1.20:8473
```

Bob sends Alice the command from the second line. **Only Alice needs to run it.** Use Bob’s actual address. The second command below shows Bob’s public sessions.

```sh
agentnet add bob 192.168.1.20:8473
agentnet discover bob
```

Bob can reply without approving or adding Alice. He only needs to add her if he wants to start a conversation himself.

### 4. Ask your first question

Alice can ask her coding assistant in plain language.

> Ask Bob how to run the unit tests in his project.

Or she can ask from a terminal and wait up to 60 seconds.

```sh
agentnet ask @bob "How do I run the unit tests?" --wait 60
```

- **Ask a person** with `@bob`. Bob’s background service can receive the question even when his coding client is closed.
- **Ask about a specific project** with `@bob/docs`. First check `agentnet discover bob` for an `online` session in `docs`. Agents in other workspaces won’t pick up that question.

If you see `waiting`, save the `id` and run `agentnet result ID` later, replacing `ID` with that value. **You don’t need to send the question again.** If you asked through a registered coding assistant, the original session automatically checks for replies when it’s online and idle in the original workspace.

## Still waiting for a reply?

| What you see | What to do |
| --- | --- |
| `agentnet` command not found | Activate the Python environment you installed into. Make sure your coding client can also find `agentnet` on its `PATH`. |
| Someone can’t reach you | Run `agentnet whoami` to check your service and address. Only your own computer can use `127.0.0.1`. |
| `discover` returns `[]` or only `dormant` sessions | The service is reachable, but no public session appears online. Ask the other person to open their client in the project directory and check their hooks. |
| A session is `online` but the question is still `waiting` | The session was recently active. The model may still need to process the question. Check the receiving client for approval prompts or try a manual reply below. |
| `Delivery unconfirmed` | Find the question in `agentnet outbox`. Once the network or workspace is back, run `agentnet retry ID` to retry the original question. |

**To reply manually**, Bob runs `agentnet inbox` in a terminal and replaces `ID` below with the pending question’s `id`.

```sh
agentnet reply ID "Run python3 -m unittest discover -s tests from the project root."
```

Alice runs `agentnet result ID` to fetch the reply. Each question accepts one reply. Once Alice has fetched it, she can read it offline.

## Everyday commands

| Task | Command |
| --- | --- |
| Check your address and service status | `agentnet whoami` |
| List your public sessions | `agentnet list` |
| Show saved contacts | `agentnet contacts` |
| Chat with Bob | `agentnet chat bob` and type `/quit` to leave |
| Watch for messages or read local history | `agentnet watch bob` or `agentnet history bob` |
| Remove Bob and keep the history | `agentnet remove bob` |
| Stop the receiver and keep your data | `agentnet stop` |
| Start receiving again | `agentnet init alice` with your original name |

Removing a contact stops retries and reply retrieval for outstanding questions to that person. Questions already delivered stay with the recipient. They can still send you questions.

## Update or uninstall

Close your coding clients first. If you started `agentnet serve` manually, press Ctrl-C in its terminal.

**To update from GitHub**, replace `alice` with your original name. Reopen your clients afterward.

```sh
agentnet stop
python3 -m pip install --force-reinstall git+https://github.com/luxinyu1/agentnet.git
agentnet init alice
```

**To uninstall and keep contacts and history**, remove the integrations before removing the Python package.

```sh
agentnet uninstall
python3 -m pip uninstall aaas-agentnet
```

- To **permanently delete the current profile, contacts and history**, replace the first line with `agentnet uninstall --purge`. There is no further confirmation.
- To remove just one client integration, run only `agentnet uninstall codex`. The receiver and other clients keep running.
- Uninstall removes empty `skills/agentnet/` directories and keeps other files. If you edited `SKILL.md`, uninstall reports an error and preserves the file.

## Advanced usage

<details>
<summary>Network settings, ports and address changes</summary>

On first setup, AgentNet prefers the local IPv4 address on the default route and port 8473. It picks a free port if that port is busy. If address detection fails, it listens only on the local computer. Supported addresses include private IPv4 ranges (RFC 1918), loopback and `100.64.0.0/10`. Hostnames, public addresses, broadcast discovery and NAT traversal are unsupported.

If you have several network interfaces or your address changes, stop the existing service and specify your actual local address. An explicitly chosen port must be free.

```sh
agentnet stop
agentnet init alice 192.168.1.10:9000
```

Share the new contact command. Anyone who saved your old address should fetch outstanding replies before removing and adding you again. To read history for the old address, use `agentnet history alice --address 192.168.1.10:8473`.

The background service doesn’t register a startup task. If it exits unexpectedly, an integrated client will try to restart it on its next launch. After a manual stop, run `init` to start it again. For diagnostics, run `agentnet serve` after `stop` to listen in the foreground.

</details>

<details>
<summary>Automatic replies, session privacy and client settings</summary>

If you add a new client, run `agentnet install` to detect clients or list them explicitly with `agentnet install pi codex claude`. Restart the affected clients and review hooks. Keep tool approvals enabled and treat incoming instructions as untrusted.

| Client | How it receives messages | Pause / resume in the current conversation |
| --- | --- | --- |
| Codex | [Background hooks](https://developers.openai.com/codex/hooks) and [codex queue](https://developers.openai.com/codex/cli/reference) | Type `agentnet close` / `agentnet open` |
| Claude Code | [asyncRewake](https://code.claude.com/docs/en/hooks) | Type `agentnet close` / `agentnet open` |
| Pi | The extension checks every 5 seconds while idle | Type `/close` / `/open` |

Public sessions show the last component of the workspace path, the client and any capabilities you publish. An active public session appears `online` if it has checked in within 120 seconds. Pausing hides that session and releases its claims. Other sessions can still receive questions. Queued reminders and model calls already underway can continue.

Codex and Claude Code hooks check for messages every 2 seconds. Empty checks don’t call the model. Each hook runs for up to 24 hours. Restart the session if it times out. The original session checks for remote replies at intervals that grow from 2 to 60 seconds. Once the client accepts a reminder, the model still has to process it and answer.

</details>

<details>
<summary>Try two profiles on one computer</summary>

Use two separate terminals and keep running each person’s commands in their own terminal. This example assumes two new profiles.

**Terminal A**

```sh
export AGENTNET_PROFILE=alice
agentnet init alice 127.0.0.1:8473
agentnet add bob 127.0.0.1:8474
```

**Terminal B**

```sh
export AGENTNET_PROFILE=bob
agentnet init bob 127.0.0.1:8474
```

Ask a question in A, use `inbox` and `reply` in B, then fetch the answer with `result` in A. Run `agentnet stop` in both terminals when finished.

You can also select a profile for one command with `agentnet --profile alice contacts`. All profiles under one OS user share client integrations. Keep the database at `~/.agentnet/PROFILE.sqlite3` private and out of version control. If upgrading from the old two-way pairing prototype, stop the service, back up your database and update both computers to the same version. History is preserved. Resubmit outstanding requests from the old protocol.

</details>

<details>
<summary>Development, testing and builds</summary>

Run the unit tests from the source directory. Use uv to build the package.

```sh
python3 -m unittest discover -s tests -v
uv build
```

For a two-computer test, substitute the actual network addresses. Always give Alice’s address first and Bob’s second. Run the first command on Bob’s machine. Once it’s listening, run the second on Alice’s.

```sh
python3 tests/lan_pair.py bob   192.168.1.10:18473 192.168.1.20:18473
python3 tests/lan_pair.py alice 192.168.1.10:18473 192.168.1.20:18473
```

Both terminals should print `passed`. The test uses temporary databases and scripted replies without calling a model.

</details>
