# Task rules · 任务规则

[中文说明](#用法) · [General MCP setup](MCP.md) · [Evaluation](EVALUATION.md)

A release handoff and a code review can mention the same service. If your workflow already knows which operation it is running, it can tell Memlayer exactly which rule bindings to look up. The action comes from a trusted launch configuration. No language model is needed to decide which binding matches.

## Run an example before connecting anything

From the source root, with Python 3.11 or later:

```bash
python eval/task-rule-matrix.py
python -m pip install -r requirements-mcp.txt
python tests/task-rules-stdio-check.py
```

The first command needs only the standard library. The second test starts actual MCP processes. Both use temporary data and simulate operator confirmations for synthetic records. Neither connects to your running agent or needs a model key.

## Bind one rule

1. Start the **beta.7 bridge** and connect the [general memory adapter](MCP.md) to the same project. For this example use project `p_demo` and subject `author-note`.

   ```bash
   python memlayer/bridge.py --root ./data/mcp-demo --port 8770
   ```

2. Ask the agent to propose “For a billing API release handoff, put the smoke test command first.” Use a unique explicit `source_ref` from the conversation. Review the candidate in your terminal. Substitute the actual candidate ID, then use the **fact ID** returned by approval. To find an existing fact ID, call `list_current_memories` on the general adapter.

   ```bash
   python memlayer/mcp_stdio.py --project p_demo pending
   python memlayer/mcp_stdio.py --project p_demo approve c_0123456789abcdef
   ```

3. Choose a private operator-controlled directory outside any agent-writable workspace. The commands below use a POSIX shell. Replace the sample ID with your own. The parent directory must exist.

   ```bash
   mkdir -p "$HOME/.memlayer"
   rules="$HOME/.memlayer/billing-rules.json"
   id=f_0123456789abcdef
   python memlayer/task_rules.py --project p_demo --receipts "$rules" --action release.handoff --object billing bind "$id"
   ```

   Check the full wording, source, destination and scope before typing the exact confirmation. Omitting `--object` binds every object for that action. IDs are case-sensitive. Action and object IDs use up to 128 ASCII characters, start with a letter or digit and may include `.`, `_`, `:`, `/` and `-`.

4. Verify the difference. The first lookup should return your rule. The second should return an empty `rules` array for a fresh receipt file. The third omits this ID once. A subsequent handoff lookup can use it again.

   ```bash
   python memlayer/task_rules.py --project p_demo --receipts "$rules" --action release.handoff --object billing lookup
   python memlayer/task_rules.py --project p_demo --receipts "$rules" --action code.review --object billing lookup
   python memlayer/task_rules.py --project p_demo --receipts "$rules" --action release.handoff --object billing lookup --skip "$id"
   ```

## Connect the read-only tool

Use absolute paths in the client configuration. For example, a dedicated Codex handoff profile can use this TOML entry.

```toml
[mcp_servers.billing_handoff]
command = "/absolute/path/to/python"
args = [
  "/absolute/path/to/memlayer/task_rules.py",
  "--bridge", "http://127.0.0.1:8770",
  "--project", "p_demo", "--subject", "author-note",
  "--receipts", "/absolute/operator/path/billing-rules.json",
  "--action", "release.handoff", "--object", "billing", "serve",
]
```

Ask the agent to call `lookup_task_rules` with `{}`. It returns the configured scope, original text, fact IDs and source references. The only input is an optional `skip` list of fact IDs for **that call**. A skipped rule may still be in a prior message. The host must choose the correct profile when the task changes. Starting multiple profiles and exposing all of them to the same agent lets the agent query all of them.

The operator can remove one binding without deleting its original fact:

```bash
python memlayer/task_rules.py --project p_demo --receipts "$rules" --action release.handoff --object billing unbind "$id"
```

Use the exact original scope. A separate all-object binding continues to apply until it too is removed. To stop general recall, use the existing withdrawal process.

## Limits and trust

- This tool filters what it returns. The general adapter, HTTP APIs and any direct file access remain independent. An agent with access to the bridge or the receipt file can bypass workflow restrictions. Give the workflow only the interfaces it needs.
- A receipt contains scope, fact ID and version digest. It is a local configuration record, not a signature. Keep it and the adjacent lock file under operator control. It contains identifiers even after a rule is withdrawn.
- Lookup verifies the approval and current fact together. Unapproved, relayed, inferred, expired, withdrawn or replaced versions cannot supply a rule. A newly approved replacement needs a new binding. A scheduled change may temporarily leave a binding unavailable. A free-text scope note, a conditional exception bundle or an automatic `mcp:auto:` source cannot be bound in this release. Use general recall to inspect such records.
- The file holds up to 256 bindings. Each serialized rule is capped at 12,000 bytes. Oversized rules are omitted, not truncated. Missing receipts yield no rules. Invalid files or a failed bridge lookup produce an error. Keep normal user instructions and higher-priority constraints in force. No automatic language classifier is enabled.

## 用法

适合已经知道当前操作的工作流。例如同一件商品，填写规格时用厘米，处理售后时就不需要这条规则。

1. 先运行本文开头的演示。第一条命令只需要 Python 标准库。实际接入时，启动 beta.7 本地桥接，用[通用 MCP 入口](MCP.md)提交带明确来源的候选并在终端批准。记录批准后的 `f_` 开头的事实 ID。
2. 用 `bind` 绑定这条规则。终端会显示原文、来源、作用范围和文件位置。确认后才写入本地绑定文件。动作由宿主指定，省略对象则适用于该动作的全部对象。下面是 PowerShell 示例。

   ```powershell
   $folder = Join-Path $HOME '.memlayer'
   New-Item -ItemType Directory -Force -Path $folder | Out-Null
   $rules = Join-Path $folder 'billing-rules.json'
   $id = 'f_0123456789abcdef'
   python memlayer/task_rules.py --project p_demo --receipts $rules --action release.handoff --object billing bind $id
   python memlayer/task_rules.py --project p_demo --receipts $rules --action release.handoff --object billing lookup
   python memlayer/task_rules.py --project p_demo --receipts $rules --action code.review --object billing lookup
   ```

3. 用上面的 TOML 配置专用 MCP 服务，把路径和 ID 换成自己的。唯一工具 `lookup_task_rules` 可接受 `skip` 列表，只跳过本次查询。更换工作时由宿主选用对应的操作配置。用 `unbind` 解除精确绑定，原记忆保留。撤回或替换原文后旧绑定不再返回，替换后的版本需重新核对。
4. 操作标识区分大小写。绑定文件只交给可信操作者保管，不含记忆正文，但含项目和对象等标识。它不改变通用 MCP、HTTP 或文件读取权限。自动来源、转述、无审批凭据、自由文本范围及含条件例外组合的记录暂不支持。每个文件最多 256 条绑定，每条序列化结果上限 12,000 字节。
