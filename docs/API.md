# 本机 HTTP API

启动 bridge.py 后，从同一台机器使用 Python、Node.js 或其他原生客户端调用下列接口。POST 的媒体类型为 application/json。选择固定的 project 和 subject，可将应用的记录分区。示例使用虚构项目 p_demo 和主题 author-note。

| 操作 | 端点 | 关键字段 |
|---|---|---|
| 探活 | GET /health | 返回桥版本、写队列和语义状态 |
| 核对任务规则 | POST /v1/task-rules/resolve | 提供 project、subject 和 1–256 个不重复的 fact_ids。在同一个只读快照核对事实、来源与审批，返回 result.rules 中的 id、text、source_ids、version。操作和对象的匹配由[任务适配器](TASK-RULES.md)在本地完成。此端点不限制其他 API。 |
| 读现行记忆 | GET /v1/facts | project、可选 subject、q、limit。省略 q 或传 `q=` 时返回最近的现行事实，显式空白或标点查询返回空列表。列表模式 `offset=0` 可用 `source_ref` 按来源编号精确筛选 |
| 读指定时点的记忆 | GET /v1/facts | 加 `as_of`，例如 `2025-03-03T14:00:00+08:00`。可用 q 检索，或用 offset 和 source_ref 分页核对来源 |
| 提交候选 | POST /v1/candidates | project、subject、text、source_event_id。可提供逐字的 source_quote 和 scope_note |
| 核对候选 | GET /v1/candidates | project、可选 status=pending |
| 查看重复纠正 | GET /v1/candidates/repeated | 必填 project、subject。可用 matching=exact 做逐字对照。返回分组提案、未合并候选、旧规则和来源 |
| 一次确认一组纠正 | POST /v1/candidates/approve-group | project、subject、candidate_id、group_hash。用刚核对的卡片第一条来源候选 ID，匹配模式与预览一致 |
| 确认新增 | POST /v1/candidates/approve | candidate_id、expected_hash，取自候选的 id 和 content_hash |
| 确认替换 | POST /v1/candidates/approve-replacement | 加 supersedes_fact_id，指向同一项目和主题的现行已确认事实 |
| 确认预约替换 | POST /v1/candidates/approve-scheduled-replacement | 同替换字段，再加未来的 `valid_from`，须带时区。回执含 UTC 生效时间 |
| 确认例外 | POST /v1/candidates/approve-exception | 同替换字段。候选正文写明条件和例外做法 |
| 拒绝 | POST /v1/candidates/reject | candidate_id、expected_hash、可选 note |
| 撤回 | POST /v1/facts/retract | fact_id、可选 reason。可同时提供 project 和 subject 约束范围 |

候选提交不会改变现行召回。批准时校验内容哈希，重复批准同一个决定返回相同事实 ID。发现版本变更时返回 409，重新读取后由作者核对。默认规则和已批准的适用例外在同一条现行记录中，保留双方来源。撤回影响见[边界说明](SAFETY-BOUNDARIES.md)。

重复纠正预览要求同项目、同主题、同一现行规则、同一操作、相同范围说明，并有至少两个独立的显式来源。默认用保守的措辞归一识别已支持的等义表达，保留否定、次数、顺序和条件。不同范围、替换与例外分开。临时要求、已拒绝的同一提案、失效目标和撤回来源会从分组预览排除。

卡片给出每条候选的正文、来源编号及已提供的原话。确认整组时，服务会重新校验成员、原话、范围和现行规则。校验通过后生成一条记忆，关联所有来源，并关闭卡片中的待审候选。确认回执列出全部已处理的候选 ID。卡片过期返回 409，重复确认同一张已处理的卡返回原事实 ID。

`as_of` 按当前台账中的生效区间筛选，包含 `valid_from`，截止于 `valid_to` 之前。参数须带时区，响应回显规范化后的 UTC 时间。请用客户端的查询参数编码函数传入时间戳。历史检索使用词法，沿用项目、主题与确认过滤。已撤回的事实从所有时点排除。`as_of` 与 `mode=all` 同时使用会返回 400。

预约确认后，旧规则持续有效到交接时点，新规则从该时点起进入现行召回。普通的替换、例外和新增审批入口遇到 `valid_from` 返回 400。再次确认同一预约返回原来的记录，改用另一日期或对同一旧规则提交竞争预约会返回 409。撤回按来源级联，单独撤回预约的新规则时，旧规则仍按原定时点截止。

分页读取现行事实时，可加 `review_hash=true` 获取每条事实的 `review_hash`。替换和例外审批可通过 `expected_target_hash` 传回旧约定的核对值。桥在写入前核对旧约定的正文、来源和状态。

桥只绑定本机回环地址。项目是应用层的数据范围，能访问该端口的本机进程可调用 API。上层应用负责保护用户权限、决定哪些内容进入模型，以及呈现审批和撤回操作。
