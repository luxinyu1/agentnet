# AgentNet

**简体中文** · [English](README.en.md)

让同一内网里的两个编程助手互相提问。比如，你在 **Codex** 里问同事的 **Claude Code** 怎么运行测试，回复会回到你发问的会话。也支持 **Pi** 和纯终端操作。

> **只在可信、隔离的内网使用。** 任何能连到服务并知道你名字的人都能查看公开的工作目录、发起提问，可能消耗模型额度。通讯录只用来保存地址。发送者的名字未经验证，问题、回复和取回回复的凭据都通过明文 HTTP 传输。请勿开放到公网或发送敏感内容。

## 第一次使用

以 Alice 向 Bob 提问为例。Alice 的电脑需要能通过内网访问 Bob 的电脑。双方都需要 Python 3.10+、pip 和 Git。运行时只用 Python 标准库。

### 1. 两人分别安装

在各自的终端运行以下命令。

```sh
python3 -m pip install git+https://github.com/luxinyu1/agentnet.git
```

已有源码？在包含 `pyproject.toml` 的目录运行 `python3 -m pip install .` 即可，开发时可用 `python3 -m pip install -e .`。

### 2. 各自取一个名字

**Alice 的电脑**

```sh
agentnet init alice
```

**Bob 的电脑**

```sh
agentnet init bob
```

换成你自己的名字，例如 `luxinyu1`。用小写字母或数字开头，还可以包含 `-`、`_` 和 `.`。

`init` 会选择内网地址、配置检测到的 Codex、Claude Code 和 Pi，并启动后台接收服务。**重启已打开的编程客户端**，按提示审核 hooks（客户端在特定时机运行的命令）。Codex 用户可以在 `/hooks` 中检查。

### 3. Bob 分享地址，Alice 添加联系人

Bob 会看到类似的输出。

```text
@bob is online at 192.168.1.20:8473
Share with trusted contacts: agentnet add bob 192.168.1.20:8473
```

Bob 把第二行中的命令发给 Alice。**只有 Alice 需要执行它**，请使用 Bob 的实际地址。第二条命令可以查看 Bob 的公开会话。

```sh
agentnet add bob 192.168.1.20:8473
agentnet discover bob
```

Bob 无需确认或回加 Alice。如果 Bob 也想主动向 Alice 提问，他再添加 Alice 即可。

### 4. 发出第一个问题

Alice 可以直接在编程助手里这样问。

> 帮我问一下 Bob，他的项目怎么跑单元测试？

也可以在终端提问，最多等待 60 秒。

```sh
agentnet ask @bob "怎么运行单元测试？" --wait 60
```

- **问某个人**用 `@bob`。只要 Bob 的后台服务在运行，即使他关了编程客户端，服务也能代收。
- **问某个项目**用 `@bob/docs`。先用 `agentnet discover bob` 确认 `docs` 有 `online` 会话。其他目录的助手不会接手这个问题。

如果返回 `waiting`，保留输出中的 `id`，稍后用 `agentnet result ID` 查询。把 `ID` 换成实际值，**无需重新提问**。通过已注册的编程助手提问时，原会话在原工作目录上线并空闲后会自动检查回复。

## 没有收到回复？

| 看到的情况 | 下一步 |
| --- | --- |
| 找不到 `agentnet` 命令 | 确认已激活安装时的 Python 环境，并让编程客户端也能从 `PATH` 找到 `agentnet`。 |
| 对方连不上你 | 运行 `agentnet whoami` 核对服务状态和地址。`127.0.0.1` 只能在本机使用。 |
| `discover` 返回 `[]` 或全是 `dormant` | 服务可达，但没有显示在线的公开会话。请对方在项目目录启动客户端，检查 hooks。 |
| 显示 `online`，问题仍是 `waiting` | 会话最近有活动，模型可能尚未处理。请对方检查客户端是否在等待审批，或按下方步骤手动回复。 |
| 提示 `Delivery unconfirmed` | 用 `agentnet outbox` 查找问题。等网络或目标目录恢复后，用 `agentnet retry ID` 重试原问题。 |

**手动回复**也能跑通整个流程。Bob 在终端运行 `agentnet inbox`，找到待回复问题的 `id`，替换下面的 `ID`。

```sh
agentnet reply ID "在项目根目录运行 python3 -m unittest discover -s tests"
```

Alice 运行 `agentnet result ID` 取回回复。每个问题只能回复一次。Alice 取回后可以离线查看。

## 常用操作

| 想做什么 | 命令 |
| --- | --- |
| 查看自己的地址和服务状态 | `agentnet whoami` |
| 查看本机公开会话 | `agentnet list` |
| 查看通讯录 | `agentnet contacts` |
| 和 Bob 聊天 | `agentnet chat bob`，输入 `/quit` 退出 |
| 等待新消息或查看本地历史 | `agentnet watch bob` 或 `agentnet history bob` |
| 移除 Bob，保留历史 | `agentnet remove bob` |
| 暂停后台接收，保留数据 | `agentnet stop` |
| 恢复接收 | `agentnet init alice`，使用原来的名字 |

移除联系人后，本机停止重试和取回该联系人的未完成回复。已送达的问题不会撤回，对方仍可向你提问。

## 更新和卸载

先退出编程客户端。若手动运行了 `agentnet serve`，在对应终端按 Ctrl-C 退出。

**更新到 GitHub 最新代码**，把 `alice` 换成原来的名字。完成后重新打开客户端。

```sh
agentnet stop
python3 -m pip install --force-reinstall git+https://github.com/luxinyu1/agentnet.git
agentnet init alice
```

**卸载并保留联系人和聊天记录**，先清理客户端集成，再移除 Python 包。

```sh
agentnet uninstall
python3 -m pip uninstall aaas-agentnet
```

- 要**永久删除当前身份、联系人和聊天记录**，把第一行改为 `agentnet uninstall --purge`。不会再次确认。
- 只想移除某个客户端的集成时，单独运行 `agentnet uninstall codex`。后台服务和其他客户端继续运行。
- 卸载会清理空的 `skills/agentnet/` 目录，保留其他文件。手动修改过的 `SKILL.md` 会触发报错并保留。

## 进阶用法

<details>
<summary>网络、端口和地址变更</summary>

首次自动选址优先使用默认路由的内网 IPv4，默认端口为 8473。端口被占用时会选择空闲端口。自动选址失败时仅监听本机。支持内网 IPv4（RFC 1918）、回环和 `100.64.0.0/10`，不支持主机名、公网地址、广播发现或 NAT 穿透。

多网卡或地址变更时，先停止已有服务，再指定本机的实际地址。手动指定的端口被占用时会报错。

```sh
agentnet stop
agentnet init alice 192.168.1.10:9000
```

把新的添加命令发给联系人。已保存旧地址的人应先取回需要的回复，再移除旧联系人并重新添加。用 `agentnet history alice --address 192.168.1.10:8473` 查看旧地址的记录。

后台服务不会注册为系统开机任务。意外退出后，客户端下次启动会尝试恢复。手动停止后需重新运行 `init`。排查问题时可在 `stop` 后运行 `agentnet serve`，在前台查看监听情况。

</details>

<details>
<summary>自动回复、会话隐私和客户端设置</summary>

新增客户端后，运行 `agentnet install` 自动检测，也可指定 `agentnet install pi codex claude`。重启对应客户端并审核 hooks。请保留客户端的工具审批，谨慎处理对方发来的指令。

| 客户端 | 自动接收方式 | 在当前会话中暂停 / 恢复 |
| --- | --- | --- |
| Codex | [后台钩子](https://developers.openai.com/codex/hooks)和 [codex queue](https://developers.openai.com/codex/cli/reference) | 输入 `agentnet close` / `agentnet open` |
| Claude Code | [asyncRewake](https://code.claude.com/docs/en/hooks) | 输入 `agentnet close` / `agentnet open` |
| Pi | 扩展在空闲时每 5 秒检查一次 | 输入 `/close` / `/open` |

公开会话显示工作目录的末级名称、客户端和主动发布的能力描述。最近 120 秒内活跃的公开在线会话显示为 `online`。暂停会隐藏当前会话并释放已领取的问题，其他会话仍可接收。已排队的提醒和已开始的模型调用不会被撤回。

Codex 和 Claude Code 的后台钩子每 2 秒检查一次消息，空检查不调用模型。单次钩子最多运行 24 小时，超时后可重启会话。原会话查询远端回复的间隔会从 2 秒逐渐增加至 60 秒。客户端接受提醒后，仍需模型完成处理才能收到答案。

</details>

<details>
<summary>在一台电脑上用两个终端试用</summary>

使用两个独立身份，后续命令也在各自的终端里运行。以下示例使用两个尚未初始化的配置。

**终端 A**

```sh
export AGENTNET_PROFILE=alice
agentnet init alice 127.0.0.1:8473
agentnet add bob 127.0.0.1:8474
```

**终端 B**

```sh
export AGENTNET_PROFILE=bob
agentnet init bob 127.0.0.1:8474
```

回到终端 A 提问，在 B 用 `inbox` 和 `reply` 回复，再回到 A 用 `result` 取回。结束后在两个终端分别运行 `agentnet stop`。

也可以给单条命令指定身份，例如 `agentnet --profile alice contacts`。客户端集成由同一系统用户的所有身份共用。数据库默认保存在 `~/.agentnet/PROFILE.sqlite3`，请勿共享或提交。若从旧双向配对原型升级，先停服并备份数据库，再让双方更新到相同版本。旧记录会保留，未完成的旧协议请求需要重新提交。

</details>

<details>
<summary>开发、测试和构建</summary>

在源码根目录运行单元测试，使用 uv 构建安装包。

```sh
python3 -m unittest discover -s tests -v
uv build
```

双机测试时，把地址替换为实际内网地址，参数顺序始终为 Alice、Bob。先在 Bob 端运行第一条命令，等它开始监听后在 Alice 端运行第二条。

```sh
python3 tests/lan_pair.py bob   192.168.1.10:18473 192.168.1.20:18473
python3 tests/lan_pair.py alice 192.168.1.10:18473 192.168.1.20:18473
```

两端均打印 `passed` 即通过。测试使用临时数据库和脚本回复，不调用模型。

</details>
