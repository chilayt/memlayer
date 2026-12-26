# 用 MCP 接入 Memlayer

Memlayer 0.4.0-beta.8 提供本机 stdio MCP。客户端在与记忆库同一台机器上启动适配器，适配器再连接 Memlayer 本机桥。每个配置绑定一个 `project` 和一个 `subject`。下面用独立的演示项目 `p_demo`，主题默认为 `author-note`。

如果宿主知道本次要执行哪个操作，可以单独接入[任务规则服务](TASK-RULES.md)。它只暴露 `lookup_task_rules`，按已批准的操作和对象查原文。下面的通用工具仍保持原有查询范围。

## 安装和启动

在解压的源码目录打开终端，启动本机桥。首次试用可使用单独的数据目录。

```bash
python memlayer/bridge.py --root ./data/mcp-demo --port 8770
```

保持桥运行。在适配器所用的 Python 环境安装可选依赖。适配器需要 Python 3.11 或以上。

```bash
python -m pip install -r requirements-mcp.txt
```

以下示例中的 Python 和脚本路径都要换成实际的绝对路径。Windows 上可以使用 `C:/...` 路径格式。Python 必须是上一步安装了 MCP 依赖的那个解释器。

## Agent 配置示例

### Codex CLI

在 Codex 的 `config.toml` 中加入下列配置。可运行 `codex mcp list` 检查注册，再在新会话中请 Codex 调用 `recall_memory`。

```toml
[mcp_servers.memlayer]
command = "/absolute/path/to/python"
args = [
  "/absolute/path/to/memlayer/mcp_stdio.py",
  "--bridge", "http://127.0.0.1:8770",
  "--project", "p_demo",
  "serve",
]
```

[Codex MCP 配置文档](https://developers.openai.com/codex/mcp/)

### OpenCode v2

在项目根目录的 `opencode.json` 或 `opencode.jsonc` 加入以下配置。从该目录运行 `opencode mcp list` 检查连接状态。首次启动若显示未配置 MCP，稍等几秒后再查一次。

```json
{
  "mcp": {
    "servers": {
      "memlayer": {
        "type": "local",
        "command": [
          "/absolute/path/to/python",
          "/absolute/path/to/memlayer/mcp_stdio.py",
          "--bridge", "http://127.0.0.1:8770",
          "--project", "p_demo",
          "serve"
        ]
      }
    }
  }
}
```

[OpenCode 本机 MCP 配置文档](https://opencode.ai/docs/mcp-servers/#local)

### Claude Code

下面的命令把服务注册到当前项目的本地配置。用 `claude mcp list` 检查注册状态。

```bash
claude mcp add --transport stdio --scope local memlayer -- "/absolute/path/to/python" "/absolute/path/to/memlayer/mcp_stdio.py" --bridge http://127.0.0.1:8770 --project p_demo serve
```

[Claude Code 本机 MCP 配置文档](https://code.claude.com/docs/en/mcp#option-3-add-a-local-stdio-server)

### 其他本地客户端

选择本地 stdio 服务，以安装了依赖的 Python 作为可执行命令。传入脚本路径、`--bridge`、`--project` 和 `serve`。使用 `mcpServers` 结构的客户端可用如下配置。

```json
{
  "mcpServers": {
    "memlayer": {
      "command": "/absolute/path/to/python",
      "args": [
        "/absolute/path/to/memlayer/mcp_stdio.py",
        "--bridge", "http://127.0.0.1:8770",
        "--project", "p_demo",
        "serve"
      ]
    }
  }
}
```

| 工具 | 作用 |
|---|---|
| `recall_memory` | 用本轮任务和关键对象组成的短查询检索已确认记忆，长度为 1–500 字。处理长稿、表格或日志时，先查与任务相关的约定，完整资料留在对话里。可用带时区的 `as_of` 查询指定时点 |
| `complete_memory_recall` | 完成带字段的当前召回。保留已有原文证据，只在有缺口时合并补查一次 |
| `search_memory_evidence` | 按多项检索线索找跨会话原文，返回带编号的候选与检索票据 |
| `select_memory_evidence` | 按候选编号核验一组原文是否仍有效，返回通过核验的证据 |
| `lookup_memory` | 按已知的准确来源编号查询现行规则，`no_current_memory` 表示该编号目前无有效的已批准记忆 |
| `list_current_memories` | 按最近记录列出当前项目与主题中已确认的记忆预览。用于续作时主动核对现行约定 |
| `review_repeated_corrections` | 查看同范围内重复的待审纠正，包含旧规则、提议内容、各条来源和冲突候选编号 |
| `propose_memory` | 把作者明确表达的长期偏好提交为待审候选，返回候选编号和待审状态 |

列举预览默认返回 5 条，单页最多 10 条，每条最多 240 字。用 `next_offset` 续读，按相关来源编号调用 `lookup_memory` 查看原文。

客户端可以给提案传入真实消息编号 `source_ref`。省略时，适配器从文本生成稳定的键，网络重试会返回同一个候选。要在以后重新提交完全相同的文本，请提供新的真实来源编号。

### 按字段补查当前记忆

当前交接或核验需要多个值时，给 `recall_memory` 传 `fields` 对象。最多四个字段，键为输出字段名，值为简短的查找线索。可用 `anchor` 传原问题里已经出现的对象名或编号，进一步约束范围。

```json
{
  "query": "归档单 RD-204 目前按哪套交接规则？",
  "fields": {"format": "批准的交付文件格式", "restore": "出错后的恢复步骤"},
  "anchor": "RD-204"
}
```

检查首次返回的 `facts`。对有充分原文证据的字段，用该记录的 `id` 和一段逐字引文填写 `witnesses`，把缺证据的字段留空。然后调用 `complete_memory_recall`，传入 `recall_ticket` 和 `witnesses`。每张票据使用一次，十分钟后过期。所有字段已有有效原文时，完成调用只核对原文和有效性。仍有缺口时，由本机重排器在同一范围内按字段做一次批量补查。

补查从首查尚未展示的原文选候选。首查只展示过某条记忆的节选时，那条记忆的其他段落仍可补充证据。首查已经展示的相同片段不会占用补查排序名额。通过本机重排筛选后，优先返回与缺失字段语义最匹配的原文。

### 多来源的证据搜索

当一个问题需要从多个会话或文件找不同依据时，可调用 `search_memory_evidence`。传原问题 `query` 和最多四项 `facets`，每项写查找的事实、事件或对照条件。只有各项都属于同一个明确对象时才传 `anchor`。返回本项目与主题中已确认且现行的原文候选，附来源、候选键和检索票据。

一条记录可能包含多段独立证据，候选的来源编号可以相同。分别核对每段原文和实际事件。独立寻址的字段尽量逐项提供 `facets`，方便检索保留分散在同一记录中的依据。

核对某一次具体事件时，把能区分事件的演练名称、记录编号或条件保留在原问题里。补充原文会优先匹配同一陈述中的事件线索。首轮候选仍可能含其他事件，选取引文前要确认原文谈的是所问的那一次。

问题指定完整的某一天时，检索会优先寻找同时匹配日期和主题的原文。对「昨天」之类的表达，只有来源明确带 `Date:` 标题时才换算。候选或核验结果里的 `reference_date` 表示原文的参照日，可以据此解释相对日期。规则在某时点是否生效仍通过 `as_of` 查询。

编号和《书名》作为严格约束。普通短语在同项目、同主题中找不到逐字匹配时，服务继续在该范围内匹配线索，并返回 `relaxed_anchor`。选择候选时核对实际对象。

对照问题和候选，调用一次 `select_memory_evidence`，传 `search_ticket` 和 `candidate_keys`。保留确实支撑答案的原文。要列举或计数时，保留各独立事件并去掉重复记录。没有依据传空数组。服务重新检查这些引用是否仍可用，并返回通过检查的原文。两个工具均为只读。

返回的 `first_recall` 证据是 Agent 标出的逐字引用，服务会检查记录仍可用及引文确实存在。`followup_candidate` 表示待核验的候选，Agent 要结合字段校验该段是否真的给出了答案。找不到支持的字段保持未知。普通召回继续省略 `fields`，历史召回使用 `as_of`。

例如，核对北京时间 2025 年 3 月 3 日 14 时的发布约定。

```json
{"query":"发布通道","as_of":"2025-03-03T14:00:00+08:00"}
```

可在 Agent 的项目指令中约定，当用户用「以后都这样」「以这个为准」或明确改口来表达长期偏好时，调用 `propose_memory`，然后把候选编号交给用户审阅。改口时先查现行约定，候选正文只写将来生效的规则和范围，旧约定及其编号单独展示给用户。一次性要求只用于当前任务。

当 Agent 已找到需要替换的现行条目，可同时提交 `target_fact_id` 和 `action`，取值为 `replace` 或 `exception`。候选会保存建议的操作与目标。支持稳定规则编号的客户端可以把同一编号作为 `source_ref`，之后用 `lookup_memory` 查看该编号的现行内容，包括撤回后是否已无有效规则。

只查记忆的会话可用 `serve --read-only` 启动适配器。该模式提供查询、原文核验和候选预览工具，适合接续任务或核对候选。需要记录长期规则的会话使用默认的 `serve` 并沿用候选审批。在终端也可用 `python memlayer/mcp_stdio.py --project p_demo repeated` 检查预览。

有两条措辞不同但意思一致的纠正时，`repeated` 可显示一张合并卡。MCP 提案可传 `source_ref`、逐字的 `source_quote` 和 `scope_note`。卡片随同现行规则显示每条候选和原话。使用 `repeated --matching exact` 可以查看逐字对照。终端确认入口如下。

```bash
python memlayer/mcp_stdio.py --project p_demo repeated
python memlayer/mcp_stdio.py --project p_demo approve-group c_example
```

在终端输入提示显示的确认词，整张卡只需要一次确认。模型侧的重复纠正工具提供待审预览，审批仍在操作者终端执行。


## 由你确认候选

在源码目录的交互终端运行 `pending`，核对列表中的项目、主题、候选原文和来源编号。

```bash
python memlayer/mcp_stdio.py --bridge http://127.0.0.1:8770 --project p_demo pending
```

用实际候选编号替换示例中的 `c_0123456789abcdef`，运行 `approve`。若 Agent 配置里指定了 `--subject`，这里也传入相同值。

```bash
python memlayer/mcp_stdio.py --bridge http://127.0.0.1:8770 --project p_demo approve c_0123456789abcdef
```

终端再次显示候选原文和范围。确认无误后，按提示输入 `APPROVE c_0123456789abcdef`。输入其他内容或退出会保留待审状态。批准成功后，记忆才能被 `recall_memory` 检索。MCP 工具集中只有查询和提案，审批命令在独立终端执行。

### 替换旧约定或补充条件例外

用候选编号和 `recall_memory` 返回的旧记忆编号运行其中一条命令。

```bash
python memlayer/mcp_stdio.py --bridge http://127.0.0.1:8770 --project p_demo approve c_0123456789abcdef --replace f_0123456789abcdef
python memlayer/mcp_stdio.py --bridge http://127.0.0.1:8770 --project p_demo approve c_0123456789abcdef --exception f_0123456789abcdef
```

若候选带有目标，用 `approve c_0123456789abcdef --use-suggestion` 就可以打开同一审批预览，核对后再输入确认口令。

终端会并列显示旧约定、候选、各自的来源和所选操作。替换时输入 `REPLACE c_0123456789abcdef f_0123456789abcdef`。补充例外时输入 `EXCEPTION c_0123456789abcdef f_0123456789abcdef`。例外的候选原文应写清什么条件下才适用。

批准替换后，新约定进入现行召回，旧版留档。批准例外后，现行版本同时包含默认约定、适用例外和两侧来源。两种操作都要求旧约定是同一项目和主题中的现行已确认记忆。添加例外还要求旧约定来自已审批候选。请从同一源码版本启动桥和适配器。审批中旧约定被编辑、替换或撤回时，候选保留待审，重新查明现行约定后再决定。

希望旧约定在指定时刻再切换时，在 `approve` 的 `--replace` 或替换建议的 `--use-suggestion` 后加 `--valid-from`。填入带时区的未来时间，例如 `--valid-from '2099-01-01T08:00:00+08:00'`。终端会显示旧约定、候选和换算后的生效时间。输入它显示的 `SCHEDULE <候选编号> <旧记忆编号> <UTC时间>` 完成确认。

## 实测结果

在 0.3.1 的隔离库中，用 **CodeBuddy HY4 Flash** 跑了两轮合成对话。第一轮同时收到长期纠正和一次性要求，只生成一条长期候选，确认前旧约定继续生效。测试程序模拟操作者确认替换后，全新会话查询同一主题，只返回新约定。

0.3.0 的 **Codex CLI 0.163.0** 验收使用隔离库和虚构数据，跑了两个真实 Agent 会话。

| 步骤 | 观察到的结果 |
|---|---|
| 查询已批准的灯塔账簿偏好 | Codex 从 MCP 读到已批准的原文和来源 |
| 提交巡夜账簿的新偏好 | 工具返回候选编号和 `pending` 状态 |
| 审批前再查一次新偏好 | 返回零条匹配记忆 |
| 模拟操作者在独立终端确认 | 审批流程显示原文，生成已确认事实 |
| 开一个全新的 Codex 会话再查 | MCP 返回同一条偏好和原来源编号 |

另用 Windows 上的 **OpenCode 2.2.7** 验证了文档中的项目配置。等待客户端启动后，`opencode mcp list` 显示 `memlayer connected`。上表的候选审批和召回流程使用 Codex CLI 执行。

安装可选依赖后，可运行 `python tests/mcp-stdio-check.py` 复现 stdio 握手、项目和主题隔离、无效输入、重复提交、交互新增、替换、条件例外，以及审批过程中修改或撤回旧约定。上面的其他客户端配置参照各宿主的本机 stdio 接入格式。

桥运行在回环地址。能直接访问该桥的本机进程处在同一信任边界。向 Agent 提供记忆前，请选定合适的项目与主题。详见 [HTTP API](API.md) 和[边界说明](SAFETY-BOUNDARIES.md)。
