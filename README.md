# AgentNet · 内网版 0.0.1

联系人是自己保存的地址。Alice 单向添加 Bob 后就能向他提问。添加和移除都只改本机通讯录，即使 Bob 离线也能操作。Bob 无需确认、回加或配置白名单。

**只在可信、隔离的内网使用。** 初始化后，后台服务会持续在显示的地址上监听，即使关闭编程客户端也能接收发给本人的问题。任何能连到该地址并知道名字的内网用户都能查询公开的工作目录和发起提问，可能触发模型调用并消耗额度。通讯录不限制入站请求。名字由对方自报，HTTP 明文传输问题、答案和取件凭据。不要开放到公网或传送敏感信息。

## 安装与初始化

需要 Python 3.10+，运行时只用标准库。已有源码的用户可直接在项目根目录从安装步骤开始。确保编程客户端也能从 PATH 找到 `agentnet`。

```sh
git clone https://github.com/luxinyu1/agentnet.git
cd agentnet
python3 -m pip install .
agentnet init alice
```

把 `alice` 换成你的名字。一次初始化会选择内网 IPv4、安装检测到的 Pi、Codex 和 Claude Code 集成，并启动当前身份的后台接收服务。无需再运行 `install` 或 `serve`。看到上线信息后，重启已打开的客户端并按提示审核 hooks。没有编程客户端时仍可通过 CLI 收发。

初始化成功会给出可复制的联系人命令。例如 Alice 的输出可能包含 `agentnet add alice 192.168.1.10:8473`。只把它提供给可信的内网用户。

## 卸载

先退出已打开的编程客户端。如果手动运行了 `agentnet serve`，在对应终端按 Ctrl-C 退出。然后按需选择一条命令。

- `agentnet uninstall` 停止当前身份的后台服务，移除检测到的所有客户端集成，保留身份、联系人和聊天记录。以后可以用原名重新运行 `agentnet init`。
- `agentnet uninstall --purge` 还会永久删除当前身份的数据库，不再询问。停止服务或移除集成失败时会保留数据库。
- `agentnet uninstall codex` 只移除指定客户端的集成，后台服务继续运行。可同时指定多个客户端，不能与 `--purge` 一起使用。

卸载会清理空的 `skills/agentnet/` 目录，包括旧版本留下的空目录。目录中有其他文件时会保留目录和这些文件。若手动修改过 `SKILL.md`，卸载会报错并保留该文件。

客户端集成由当前系统用户的所有身份共用。多身份时用 `agentnet --profile alice uninstall --purge` 指定要清除的身份，其他身份的服务和数据库保留。卸载命令可重复执行。

如需移除 Python 包，在安装它的环境里最后运行 `python3 -m pip uninstall aaas-agentnet`。

## 双机试用

Bob 在自己的机器安装后执行 `agentnet init bob`，启动支持的编程客户端。假设输出中给出的地址是 `192.168.1.20:8473`，Alice 在已经初始化的机器上运行以下命令。

```sh
agentnet add bob 192.168.1.20:8473
agentnet discover bob
```

直接对 Alice 的 Agent 说「帮我问 Bob 的 docs 项目能否离线安装」。Bob 回答后，Alice 的原会话会在空闲时取回答案并收到提醒。只用终端时可以运行 `agentnet ask @bob "这个模块有离线安装方式吗？" --wait 60`。用 `agentnet remove bob` 可移除联系人并保留本地历史。

## 地址和后台服务

- 自动选址优先采用系统默认路由的内网 IPv4，其次尝试本机主机名解析到的内网 IPv4。找不到时会提示仅限本机，使用 `127.0.0.1`。首次自动选址默认端口为 8473，冲突时由系统分配空闲端口。请复制实际输出的地址。
- 多网卡时可直接指定 `agentnet init alice 192.168.1.10` 或 `agentnet init alice 192.168.1.10:9000`。显式地址不会自动换端口。已有身份需要更换地址时，先用 `agentnet stop` 停止服务，再带新地址初始化同名身份，并通知联系人更新地址。
- `agentnet whoami` 显示身份、地址和服务状态。`agentnet stop` 停止当前身份的后台接收服务，保留数据和集成。重新运行 `agentnet init alice` 会沿用原地址和通讯录、更新集成并启动服务。重复运行不会多开监听进程。
- 后台服务不会注册成系统开机任务。服务意外退出后，已配置的客户端下次启动会尝试恢复服务。明确执行 `agentnet stop` 后会保持停止，直到再次初始化。服务运行不表示模型在线，自动回复仍需要打开对应的编程客户端。

## 查看能力和手动回复

只用 CLI 时，Bob 在初始化后可以直接用 `inbox` 和 `reply` 手动回答。排查网络问题时可在 `agentnet stop` 后用 `agentnet serve` 在前台监听，用 Ctrl-C 退出前台服务。

`agentnet contacts` 只列本地地址，`agentnet discover bob` 按需读取 Bob 的可见工作目录和能力，不创建任务。直接提问无需先查询。要指定目录，可用 `agentnet ask @bob/docs "支持什么平台？"`。若未启用自动处理，Bob 在第二个终端手动回答，将 ID 替换为 inbox 中的 id。

```sh
agentnet inbox
agentnet reply ID "可以，安装 wheel 即可。"
agentnet contacts
```

Bob 的答复留在自己的节点。Alice 用原请求凭据取回结果，Bob 无需连接 Alice。每个问题只能回复一次。成功取回后可离线读取。

- 注册过的 Agent 使用 `agentnet --session SID ask @bob/docs "问题"` 异步提问。只有原会话在原工作目录名下恢复在线时才会自动查询。查询间隔从 2 秒逐步增加到 60 秒，每轮最多查一条。网络恢复后继续取件，不重复提问。
- 加上 `--wait 20` 可先同步等 20 秒。原会话已取回答案就不会再自动提醒，超时后仍会异步检查。未关联已注册会话的普通终端、升级前发出的问题，都可以通过 `agentnet result ID` 手动查询。
- 指定工作目录时，至少要有一个该目录的公开会话在最近 120 秒内在线。否则会提示目录离线或不可用，问题留在发件箱。只指定人名时，在线的接收服务仍可代收问题。

- `agentnet chat bob` 或 `agentnet watch bob` 会轮询尚未回答的请求。`agentnet history bob` 只读本地记录。收到提问后，Bob 可以用 `agentnet chat alice` 回复已有问题，使用 `/quit` 退出。没有 Alice 的地址时不能主动向她提问。
- 同名联系人按地址区分。重新添加同名联系人后，默认只展示当前地址的记录。查看旧记录可用 `agentnet history bob --address 192.168.1.20:8473`。早期没有地址的历史用 `--address legacy`。同名且地址相同的联系人无法区分。
- Bob 如果想主动反向调用，需要在本地自己添加 Alice，并且 Alice 的接收服务需要在线。
- 未确认投递的消息留在 `agentnet outbox`，对方恢复后用 `agentnet retry ID` 重试。重试沿用原 ID。接收端每条问题同时只分给一个会话，五分钟后未答可重新领取。
- `agentnet remove bob` 会停止重试和取回未完成的结果。已送达的问题不会撤回。移除联系人不会阻止对方独立向你发起提问。

## 接入编程客户端

初始化已自动安装集成。以后新增客户端时可运行 `agentnet install` 自动检测，或指定 `agentnet install pi codex claude`。重启对应客户端并按其要求审核 hooks。安装器只写当前用户对应客户端的 Skill、Pi Extension 和 Claude/Codex 的 hooks。使用 `agentnet uninstall pi codex claude` 移除，联系人数据库保留。

- Pi 插件会在会话空闲时每五秒尝试取一条消息并触发一轮处理，可能消耗模型额度。使用 Pi 自带的扩展命令 `/close` 和 `/open` 切换状态。
- Claude Code 和 Codex 默认启用空闲唤醒，收到问题后可在原会话中自动触发模型处理，可能消耗模型额度。Codex 可能需要先在 /hooks 中确认。输入文字 `agentnet close` 或 `agentnet open` 由提交钩子处理。
- 会话名来自运行时，工作目录只公开小写化的末级目录名。能力描述由 publish 显式设置。手动操作用 `agentnet --session ID close` 和 `agentnet --session ID open`。close 将该会话隐藏并解除其领取，其他会话仍可收取发给本人的问题。它不会撤回历史消息或停止已开始的模型调用。它是应用级开关，同一操作系统用户仍能直接读取本地文件。
- 只给可信人员开放模型自动接收。联系人消息属于不可信输入。插件不自动执行对方发来的 shell 字符串，但模型可能受提示注入影响。插件不能代替宿主的工具审批、文件隔离和权限控制。

### Codex 和 Claude Code 的空闲唤醒

升级旧版时先在双方机器上停止旧服务，退出旧版客户端。更新 Python 包后，用原有名字重新运行 `agentnet init 名字`，重启客户端并审核 hooks。如需单独更新集成，可指定客户端。

```sh
agentnet install codex claude
```

同一身份的多个会话共用监听地址。若暂时不想接收问题，在当前会话输入 `agentnet close`，需要时用 `agentnet open` 恢复。关闭会话只影响该会话的可见性和接单状态。若要停止后台监听，使用 `agentnet stop`。

会话启动和每轮结束时，后台钩子开始每两秒检查问题和回复，空轮询不调用模型。单次唤醒钩子的超时配置为 24 小时。超时后可重启会话恢复自动唤醒，独立的接收服务不受此超时限制。提醒只包含本地生成的读取指令，`inbox --notice N` 只返回当前会话领取的对应问题或答案。收到答案时只继续原任务，不向对方回发。关闭会话可释放领取，无法撤回已排队的提醒。

- Codex 需要支持[后台钩子](https://developers.openai.com/codex/hooks)和 [codex queue](https://developers.openai.com/codex/cli/reference) 的版本。提醒以用户消息形式排入当前会话，不请求恢复已卸载的会话。排队成功不代表模型已处理。
- Claude Code 需要支持 [asyncRewake](https://code.claude.com/docs/en/hooks) 的版本。后台钩子领取问题后用退出码 2 唤醒空闲会话。
- Codex 排队或 Pi 投递报告失败后，会释放本次领取并自动重试，间隔从 2 秒逐步增加到 60 秒。客户端接收提醒后不再重复排队。模型是否实际完成处理仍取决于客户端和工具审批。

## 本机双终端与维护

同一机器可用两个终端分别设置 `export AGENTNET_PROFILE=alice` 和 `export AGENTNET_PROFILE=bob`，分别使用 127.0.0.1:8473 和 127.0.0.1:8474。各端后续的命令和插件需继承各自的环境变量。也可用全局选项 `agentnet --profile alice contacts`。

数据库默认位于 `~/.agentnet/PROFILE.sqlite3`。不要共享或提交数据库。支持 RFC1918、回环及 100.64.0.0/10 内的单个 IPv4，不支持主机名、公网、广播发现或 NAT 穿透。

如果试用过双向配对原型，请先停止服务并备份数据库，再让双方安装相同的构建。第一次使用时自动保留原先已配对和主动添加的地址，移除待确认的入站请求和旧配对密钥。旧消息保留作历史，未完成的旧协议请求需要重新提交。旧版 `accept` 命令已移除。请用原有名字运行 `agentnet init` 更新集成并启用后台服务。

## 开发

### 双机验收

在两台可信内网机器的源码目录中，先在 Bob 端运行第一条命令，看到监听提示后在 Alice 端运行第二条。两条命令中的地址顺序都为 Alice、Bob。替换为实际内网地址，Bob 端选空闲端口。

```sh
python3 tests/lan_pair.py bob   192.168.1.10:18473 192.168.1.20:18473
python3 tests/lan_pair.py alice 192.168.1.10:18473 192.168.1.20:18473
```

两端均打印 `passed` 表示真实 TCP 上的单向提问、延迟答复和答案领取通过。脚本使用临时数据库，Bob 只接收指定测试 IP 的请求，使用脚本回复，不会调用模型。验证真实客户端时，按上面的双机试用流程提问，确认 Bob 无需操作即可收到问题，Alice 的原会话在空闲时收到一次答案。

### 本地测试与构建

```sh
python3 -m unittest discover -s tests -v
uv build
uv publish --dry-run dist/*.whl dist/*.tar.gz
```

PyPI 分发名为 `aaas-agentnet`，安装后的 Python 模块名为 `aaas_agentnet`，CLI 为 `agentnet`。在源码目录也可直接运行 `python3 -m agentnet`。
