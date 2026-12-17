# StudyService v1 前端接入契约

后端版本 ef493e8。schema.json 使用 JSON Schema 2020-12，约束以下六种响应的必需字段，允许增加展示字段。接口是本地 Python 服务。后续 HTTP 适配器需单独定义鉴权、错误和文件传输协议。服务端持有会话身份，示例中的编号只在示例库内有效。

| 方法与样例 | 客户端处理 |
|---|---|
| parse_question · [normal](normal.json) | 仅当 candidate.status 为 executable 或 executable_with_defaults 且 validation.ok 为真时，展示口径、默认值和确认按钮 |
| parse_question · [clarify](clarify.json) | 读取 pending_clarification.question、options。沿用原研究和快照，将选择作为下一次输入，不执行 |
| parse_question · [missing_data](missing_data.json) | 显示 candidate.missing 中的字段、年份和原因，不把缺失补为零 |
| parse_question · [rejected](rejected.json) | 显示 candidate.rejection，清除旧候选确认入口 |
| get_latest_agent_run · [degraded](degraded.json) | 只用于读取旧研究助手的历史记录。展示 stop_explanation 和 mandatory_checks，保留 primary_result_id，区分支持、反向、替代视角和证据不足 |
| open_workspace · [restored](restored.json) | 重建服务后读回同一研究。按 last_result_id 定位 parent_execution，辅助执行不改变追问对象 |

## 调用顺序

1. 服务端从已授权快照构造 context。按 session_id、snapshot_id、dataset_key 和可选 study_id 打开工作区。五类任务按 plan.task 分派，复合筛选读取 conditions。
2. 调用 parse_question。编辑问题、切换数据或切换父结果时使旧候选失效。invalid_plan、backend_error 和未知状态均不允许确认。
3. 用户确认后原样传递 candidate_digest、operation_id、expected_revision 给 confirm_and_execute，并带回同一工作区参数。重复操作可返回 already_executed。遇到 StaleCandidateError 时重新加载并提示重新解析，禁止自动确认新版方案。
4. 确认成功后才开放 run_mandatory_checks。旧研究助手已删除，run_research_agent 不再提供。默认针对最新用户结果，显式回看时传 target_result_id。调用 list_mandatory_checks 和 get_latest_agent_run 获取已保存记录，按结果编号关联。
5. 导出使用 export_study。客户端用 get_export_signature 与 export_sig 检查是否过期，序列化后统一数组类型。zip_bytes 走二进制下载。模型原始输出和内部会话字段不面向公开页面展示。

示例使用 C15 规则解析，normal、degraded、restored 来自同一次研究。运行以下测试同时验证静态样例、动态服务响应和恢复后的结果归属。

```sh
.isolated/bin/python -m pytest -q tests/test_service_contract_v1.py
```

## 在线验收留档

online_summary.json 记录改进前后六份本地报告的 SHA-256、分数、失败题号和调用统计。原始运行文件在 reports 目录中，按仓库约定不入库。前后报告沿用了相同 prompt_version，复验时需同时记录代码版本和提示文件摘要。评分仅适用于本次固定题库。
