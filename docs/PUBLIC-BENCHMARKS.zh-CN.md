# Memlayer 公开数据集评测

[English](PUBLIC-BENCHMARKS.md) · [逐题对照 CSV](evaluation/public-beta8-paired.csv) · [汇总数据 JSON](evaluation/public-beta8.json) · [复跑检索](#复跑检索)

**在 LongMemEval-S 上，beta.8 默认召回比 beta.7 多答对 79 题，送给模型的证据文本减少了 34.6%。** 在 LoCoMo 上，可答题词元 F1 从 0.4733 升至 0.5587，证据文本减少了 16.3%。

我们选用两个公开数据集的 2,486 道题，在七种检索配置下统一使用 **Gemini Helium 中档** 作答。每题最多提供 7,500 个字符的证据。下表是 Memlayer 项目组按同一套流程测得的结果。

## 七组结果

| 检索配置 | LongMemEval-S 答对 /500 | 其中跨会话 /121 | LoCoMo 可答题 F1 | 正确拒答 /446 |
|---|---:|---:|---:|---:|
| Memlayer beta.7 默认 | 232 (46.4%) | 18 | 0.4733 | 431 |
| Memlayer beta.8 默认 | 311 (62.2%) | 38 | 0.5587 | 431 |
| Memlayer beta.7 专用证据 | 362 (72.4%) | 64 | 0.4704 | 434 |
| Memlayer beta.8 专用证据 | 362 (72.4%) | 64 | 0.4704 | 434 |
| Resurface 本地词法 + 相邻轮 | 298 (59.6%) | 35 | 0.5176 | 426 |
| Mem0 OSS 原文向量 | 392 (78.4%) | 79 | 0.5387 | 429 |
| Hindsight 分块缓存¹ | 113 (22.6%) | 11 | 0.0586 | 443 |

¹ Hindsight 使用之前保存的分块检索结果。我们核对了问题和证据指纹，再交给本轮的 Helium 重新作答。

在 121 道跨会话题中，使用 beta.8 专用证据检索时答对 64 道，使用默认召回时答对 38 道。在 LoCoMo 可答题上，beta.8 默认召回的 F1 在本轮七组配置中最高。

LongMemEval-S 按答对题数计算准确率，跨会话题是其中的一个子集。LoCoMo 对 1,540 道可答题计算回答和参考答案的词元 F1，另对 446 道无答案题统计正确拒答次数。四列都是数值越高越好。

## 默认召回改进在哪些地方？

| 指标 | beta.7 | beta.8 |
|---|---:|---:|
| LongMemEval-S 时间推理 | 41/127 | 76/127 |
| LongMemEval-S 跨会话推理 | 18/121 | 38/121 |
| LongMemEval-S 信息更新 | 54/72 | 58/72 |
| LongMemEval-S 用户偏好 | 1/30 | 9/30 |
| LoCoMo 可答题中带有“未提及”等表述的回答 | 480 | 328 |
| LongMemEval-S 平均每题证据字符数 | 6,233 | 4,077 |
| LoCoMo 平均每题证据字符数 | 5,071 | 4,243 |

逐题核对 LongMemEval-S，**99 题从答错变为答对，20 题从答对变为答错**。LoCoMo 上，两版都正确拒答了 431 道无答案题。在可答题中，含有“not mentioned”或“no information available”的回答减少 152 次。这个指标也计入回答了一部分、同时指出另一部分未知的情况。

### 哪些问题找齐了标注原文？

我们逐条核对标注内容是否完整出现在所属会话的返回片段里，比较前统一空白字符。只返回关键短句也可能足以答题。LoCoMo 有 9 道可答题无法对应到标注原文，保留在 F1 统计中，原文覆盖率按其余 1,531 题计算。

平均字符数按每套数据集的全部问题计算，包含无答案题。

| 检索配置 | LongMemEval-S /470 | LoCoMo /1,531 | 平均证据字符数 · LongMemEval-S | 平均证据字符数 · LoCoMo |
|---|---:|---:|---:|---:|
| Memlayer beta.7 默认 | 154 | 856 | 6,233 | 5,071 |
| Memlayer beta.8 默认 | 238 | 1,037 | 4,077 | 4,243 |
| Memlayer beta.7 专用证据 | 286 | 790 | 6,144 | 5,512 |
| Memlayer beta.8 专用证据 | 286 | 790 | 6,144 | 5,512 |
| Resurface 本地词法 + 相邻轮 | 260 | 920 | 7,452 | 7,442 |
| Mem0 OSS 原文向量 | 351 | 1,005 | 7,312 | 7,277 |
| Hindsight 分块缓存¹ | 44 | 65 | 7,362 | 7,278 |

### 检索速度

我们把每组历史写入本地 Markdown 和 SQLite，关库重开后，通过本机 HTTP 桥接逐题调用两个版本。下表含数据库访问时间，排除启动、stdio 传输和生成答案的时间。测试期间同机有模型在运行。P95 表示约 95% 的请求在这一时间内完成。

| 默认路径 | beta.7 中位数 | beta.8 中位数 | beta.7 P95 | beta.8 P95 |
|---|---:|---:|---:|---:|
| LongMemEval-S 首查，500 个库 | 93.79 ms | 64.98 ms | 115.23 ms | 84.29 ms |
| LoCoMo 首查，10 个库 | 28.74 ms | 30.37 ms | 37.99 ms | 40.01 ms |
| LoCoMo 后续查询，1,976 次 | 26.21 ms | 14.48 ms | 39.07 ms | 26.81 ms |

9,944 次实库调用中，9,942 次的上下文与冻结的内核结果逐字一致，默认路径全部一致。两次差异来自同一道题。两个版本的专用路径都在桥接时按编号预筛，依然保留了两段必需证据。作答表全程使用最初冻结的上下文。

## 评测方法

- **输入。** 各组读取相同的公开历史，用原问题执行一轮检索。模型收到的证据上限相同，作答时看不到参考答案和系统名。证据长度计入日期和分隔符，不包括问题及提示词。
- **Memlayer。** [beta.7](https://github.com/chilayt/memlayer/releases/tag/v0.4.0-beta.7) 和 [beta.8](https://github.com/chilayt/memlayer/releases/tag/v0.4.0-beta.8) 使用相同分段，关闭可选语义向量。默认路径最多返回五条记忆。专用证据路径仅用原问题检索，两个版本生成的上下文逐题相同。两条路径独立计分。
- **对照配置。** [Resurface](https://github.com/lilysttail/Resurface/commit/2e56bdbc9908b3798b08fde87f03a17ef9e4bc7a) 使用本地词法搜索和前后各一轮对话。[Mem0 OSS](https://github.com/mem0ai/mem0) 2.2.1 使用 `infer=False` 保存原文，配合本地 Qdrant 和预先计算的 BGE-small-en-v1.5 向量，未启用可选 BM25 和模型事实抽取。[Hindsight](https://github.com/hindsightai/hindsight) 1.3.1 使用 1,800 字符分块、BGE 向量和倒数排名融合。比较范围限于表中配置。
- **作答和判分。** 2,486 题乘以七组配置共 17,402 个评分位置。完全相同的提示共用回答，实际生成 14,844 份。Antigravity CLI 新开 1,560 个独立会话，每批 8 至 10 题，来自不同历史。同一道题的不同上下文分开作答。只接受无工具调用的单轮回执。LongMemEval-S 使用相同模型在另 59 个会话按上游分类提示匿名判定 1,163 个不同的评分请求。LoCoMo 用上游词元 F1 函数评 1 至 4 类，第 5 类单独统计拒答。
- **差异区间。** 按相同问题配对，重复抽样 3,000 次。LongMemEval-S 按问题抽样，LoCoMo 按 10 组完整对话抽样。下表反映这批样本的波动。批内问题共用上下文，LongMemEval-S 的作答和判分采用同一模型。

| 配对差值 | 估计值 | 95% 区间 |
|---|---:|---:|
| 默认 beta.8 减 beta.7 · LongMemEval-S 准确率 | +15.8 个百分点 | +11.8 至 +19.8 个百分点 |
| 默认 beta.8 减 beta.7 · LoCoMo F1 | +0.0854 | +0.0678 至 +0.0996 |
| 默认 beta.8 减 Mem0 原文模式 · LoCoMo F1 | +0.0200 | −0.0058 至 +0.0450 |
| 默认 beta.8 减 Resurface 词法模式 · LoCoMo F1 | +0.0411 | +0.0273 至 +0.0549 |

Memlayer 与 Mem0 在 LoCoMo 上的差值区间包含零。两套题、两条路径的配对明细见[汇总文件](evaluation/public-beta8.json)。

## 直接核对分数

从仓库根目录运行 [逐题核算脚本](../eval/verify_public_scores.py)，只需要 Python 标准库。它会从 CSV 重新计算七组得分、分题型成绩、正确拒答数、证据覆盖和平均字符数，并与 JSON 核对。它复核已经记录的判分，不会重新调用模型。

```sh
python eval/verify_public_scores.py
```

## 复跑检索

准备 Python 3.11 以上版本、两个发布标签的可信源码和上游数据文件 [LongMemEval-S](https://github.com/xiaowu0162/LongMemEval)、[LoCoMo-10](https://github.com/snap-research/locomo)。从本仓库根目录运行[离线脚本](../eval/reproduce_public_benchmark.py)，选择新的或空的输出目录。

```sh
python -B -X utf8 eval/reproduce_public_benchmark.py \
  --beta7-dir /path/to/memlayer-beta7 \
  --beta8-dir /path/to/memlayer-beta8 \
  --longmemeval-json /path/to/longmemeval_s_cleaned.json \
  --locomo-json /path/to/locomo10.json \
  --out-dir /path/to/fresh-results \
  --verify-report docs/evaluation/public-beta8.json
```

脚本复跑 Memlayer 两个版本的两条检索路径，核对数据集指纹、题数和上下文摘要。完全一致时，输出中可看到 `"report_match": true`。要先试跑每套前 10 题，可把 `--verify-report docs/evaluation/public-beta8.json` 换成 `--max-questions 10`。脚本仅运行检索，生成的原文和答案标注请保留在本机。

[逐题表](evaluation/public-beta8-paired.csv) 只包含公开题号和测量值。按 `metric` 分组后，再对各配置的分数列取平均值。`accuracy` 表示 LongMemEval-S 答对情况，`token_f1` 表示 LoCoMo 可答题 F1，`abstention` 表示正确拒答。`originals_complete` 留空表示没有可用的原文标注。汇总文件的上下文指纹是将按题号排序的“题号、空格、上下文 SHA-256、换行符”拼接后再计算 SHA-256。
