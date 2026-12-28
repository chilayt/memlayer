# Memlayer

**让 Agent 记住你确认过的决定，也知道这次该用哪一条。** Memlayer 把记忆保存在本机 Markdown 文件里。换个会话，依然可以查到原话和来源。支持 Codex 和其他本地 MCP 客户端。

[版本下载](https://github.com/chilayt/memlayer/releases) · [接入 MCP](docs/MCP.md) · [实测结果与方法](docs/EVALUATION.md) · [English](README.md)

## 2,486 道公开题上的记忆表现

在 LongMemEval-S 上，使用默认召回时，**beta.8 比 beta.7 多答对 79 题，送给模型的证据文本减少了 34.6%**。其中，121 道跨会话题的答对数从 18 道增至 38 道。

| 默认召回 | beta.7 | beta.8 |
|---|---:|---:|
| LongMemEval-S 准确率 · 500 题 | 46.4% | **62.2%** |
| LoCoMo 词元 F1 · 1,540 道可答题 | 0.4733 | **0.5587** |
| LoCoMo 正确拒答数 · 446 道无答案题 | 431 | 431 |

[七组对照与评测方法](docs/PUBLIC-BENCHMARKS.zh-CN.md) · [复跑检索](docs/PUBLIC-BENCHMARKS.zh-CN.md#复跑检索) · [逐题对照 CSV](docs/evaluation/public-beta8-paired.csv)

## 两条记录只差一个小数点，能都找回来吗？

一份记录写着 `1.5 mm`，另一份写着 `15 mm`。你可以让 Agent 先找出两份原文，再核对哪条适用。[Beta 8](https://github.com/chilayt/memlayer/releases/tag/v0.4.0-beta.8) 把检索匹配和事实判重分开处理。判重会保留大小写、标点、作用范围和来源的差异。

在源码根目录运行 `python eval/recall-pairs.py`，即可用临时库复测 108 个案例，无需模型密钥。另一组 360 道合成题中，138 道需要多条证据，**133 道找齐了全部记录**。90 道无关题中，带入记忆的题数从 68 道降到 44 道。[查看测试数据和方法](docs/EVALUATION.md#beta-8-recall)。

## 同一个项目，换个任务就换一套规则

你说过“发布交接时，第一行写冒烟测试命令”。下次让 Agent 审查同一个项目的代码，还要带上这条要求吗？

**[v0.4.0-beta.7](https://github.com/chilayt/memlayer/releases/tag/v0.4.0-beta.7)** 新增独立的只读 MCP 工具。你可以把一条已确认的规则绑定到指定操作，还能限定具体对象。宿主程序提供操作标识，查询无需模型或 API 密钥。

| 工作流 | 专用工具返回的内容 |
|---|---|
| 为计费服务写发布交接 | 已批准的交接要求和来源 |
| 审查同一服务的代码 | 不带交接要求 |
| 这一次跳过交接要求 | 本次不带，下次恢复 |
| 换了新版交接要求 | 旧绑定失效，重新确认适用范围后再用 |

在源码根目录用 Python 3.11 或更高版本运行下面的演示。它会建立临时库、模拟人工确认，验证工程、创作、电商共 60 次查找。

```bash
python eval/task-rule-matrix.py
```

[任务规则接入](docs/TASK-RULES.md) · [实测方法与历史记录](docs/EVALUATION.md) · [通用记忆接入](docs/MCP.md)

**60 次受控查找全部符合预期，模型调用 0 次。** 这些检查覆盖了指定任务、切换任务、切换对象、临时跳过和下次恢复。另用真实 MCP 进程验证了新会话、替换、重新绑定和撤回。

这项功能依赖宿主明确指定操作，以上成绩不代表模型能自动猜对你的意图。通用记忆工具仍按原有项目和主题召回。如果某个工作流只能看指定任务的规则，请只给它接入任务规则服务。

## 是什么

memlayer 给 LLM agent 提供跨会话长期记忆，核心特点：

- **Markdown 真相源**：事实存为可读、可 diff、可重建的 `.md` 台账；SQLite 仅作可丢弃索引。
- **人工审批门**：批准后候选才可召回。可确认新增、替换现行偏好，或只在指定条件增加例外。
- **可撤回**：墓碑 + 撤回账本 + 同源级联 + store 外镜像 + 启动重放，防备份回灌复活。
- **项目隔离**：调用方使用独立项目命名空间。DSH 插件从项目根目录派生存储键。
- **双时间效度**：valid_from / valid_to + recorded_at。
- **检索**：词项 + 语义混合（RRF 融合），语义层可开关、shadow 对比。

## 架构

| 组件 | 文件 | 说明 |
|---|---|---|
| 存储引擎 | `memlayer/memlayer.py` | 台账/索引/写队列/幂等/撤回/重放 |
| HTTP 桥 | `memlayer/bridge.py` | loopback-only，单写者，召回/撤回/候选 API |
| 语义层 | `memlayer/semantic.py` | 嵌入客户端 + 缓存 + RRF（可选，默认关） |
| DSH 插件 | `plugin/` | TypeScript，shadow 捕获 + active 召回注入 |
| 测试 | `tests/` | 存储、审批、撤回和重启回归 |
| 评测 | `eval/` | 合成中文检索题集与本机评测 |

详见 [docs/DESIGN.md](docs/DESIGN.md)。

## 快速开始

需要 Python 3.11 或以上。DSH 适配器另需 Node.js 22 或以上。

```bash
# 存储引擎自测（纯标准库）
python tests/test_phase1.py
python tests/forget-test.py

# 起桥（loopback）
python memlayer/bridge.py --root ./data/store --retraction-mirror ./data/mirror --port 8770
```

客户端可按 [HTTP API](docs/API.md) 接入。支持本地 MCP 的 Agent 可使用 [MCP 接入、审批和实测说明](docs/MCP.md)，其中包括 Codex CLI、OpenCode v2 和 Claude Code 的配置示例。DSH 用户可从 [适配器说明](plugin/README.md) 开始。

### 本机中文语义召回

准备 BGE-small-zh-v1.5 的 ONNX 模型和 tokenizer，在同一个目录放入 `model_quantized.onnx` 和 `tokenizer.json`。安装 CPU 版 `onnxruntime` 与 `tokenizers` 到运行桥的 Python，也可以用 `pip install --target <模型目录>/packages onnxruntime tokenizers` 安装到独立目录。[原始模型](https://huggingface.co/BAAI/bge-small-zh-v1.5) · [量化 ONNX](https://huggingface.co/Xenova/bge-small-zh-v1.5/tree/75c43b069aac4d136ba6bc1122f995fedcfd2781)

起桥时加 `--local-embedding <模型目录>` 即可。运行 `python eval/eval-local-semantic.py <模型目录>` 验证。这个选项通过 CPU 在本机计算向量，默认部署仍可使用纯词法。

可选启用本机重排。将 BGE-reranker-v2-m3 的 INT8 ONNX 文件取名为 `reranker/model_quantized.onnx`，并将对应 tokenizer 放到 `reranker/tokenizer.json`。两个路径相对于本机向量模型目录。重启本机桥后，`/health` 的 `semantic.reranker` 会显示 `ready`。[原始模型](https://huggingface.co/BAAI/bge-reranker-v2-m3) · [INT8 ONNX](https://huggingface.co/onnx-community/bge-reranker-v2-m3-ONNX/tree/6f5ff65298512715a1e669753bc754d2bc8f367b)

运行 `python eval/eval-local-semantic.py <模型目录> --holdout --require-reranker` 可验证原回归样例和补充的改写与无关问题。

## 重要边界（务必读）

**撤回 ≠ 彻底遗忘。** 撤回停止召回，但不删除原文/日志/备份/已发上下文/外部副本。详见 [docs/SAFETY-BOUNDARIES.md](docs/SAFETY-BOUNDARIES.md)。

显式设置 MEMLAYER_SEMANTIC=1 和 MEMLAYER_EMB_KEY 后可启用外部嵌入。查询和候选事实文本会发给该服务，含 shadow 模式。本机桥只接受本机原生客户端，启动它的账户和机器上的可信进程共享这一服务边界。

## 许可

Apache-2.0（代码）。见 [LICENSE](LICENSE)。
