# Agent Evaluation Integrity

在发布 Agent benchmark 的成功率或延迟结论前，审计评测导出是否能支撑这类
声明。这个包本地优先、只读，会把分母、自主成功与人工协助成功、超时/删失
政策、重试去重、延迟百分位口径和冻结运行条件明确写出来。

## 快速开始

```bash
python3 skills/agent-eval-integrity/scripts/audit_eval_integrity.py episodes.jsonl \
  --spec evaluation-spec.json --output-dir ./evaluation-integrity \
  --fail-on-blocking --fail-on-unknown
```

没有 spec 时，明确的布尔 `success` 可以直接使用；常见状态词会标为推断。
存在超时但没有 `--timeout-policy`（或 spec 中的政策）时会阻断并隐藏速率。
机器读取可加 `--json`，只有在明确授权替换已有产物时才使用 `--force`。

## 检查内容

- episode ID、显式资格字段、重复 attempt 和 retry 链；
- 成功/失败/超时/未知结果与分母；
- 自主成功、人工协助成功和自主性未知；
- 有限非负毫秒时长的 nearest-rank P50/P95；
- 模型、提示词、数据集、seed 等条件的 fingerprint、缺失与漂移；
- 源行证据、有限脱敏和安全写出。

报告区分观察事实、推断映射和未知项；`null` 指标不是零。工具不会执行输入
中的命令，不联网、不重跑评测、不计算置信区间，也不会提交 leaderboard。

输入形状见 `references/input-schema.md`，finding 和退出码见
`references/output-contract.md`。
