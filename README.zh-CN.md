# Evidence First Skills

这是一个本地优先的 Codex Skill 集合，目标是把混乱的操作输入转换成可
审计的产物。首个 Skill `agent-run-postmortem` 用于复盘已经结束的 Agent
运行，避免把“已接受”误当成健康成功，也避免把症状直接写成唯一根因。

## 快速开始

```bash
git clone https://github.com/Whxuan0701/evidence-first-skills.git
cd evidence-first-skills
python3 skills/agent-run-postmortem/scripts/analyze_run.py TRACE.jsonl \
  --output-dir ./postmortem-output --format auto
```

需要保留完整的 `skills/` 目录，不能只复制 `SKILL.md`，否则会缺少规范化
器、分析器、参考资料和测试。

命令会生成 `postmortem.md`、`timeline.json`、`regression-cases.yaml` 和
`redaction-report.json`。已有文件必须使用 `--force`，并且应先取得明确的
替换授权。

## 前后对比

之前：`deploy` 连续三次出现 `connection refused`，随后日志出现完成消息。

之后：报告引用三个源事件，标记重复失败为推断信号，记录
`autonomous_failure`，并把因果判断留给人工复核；不会声称部署已经健康。

## 格式与边界

支持离线 Codex rollout JSONL、Claude Code transcript JSON/JSONL、结构化
Cursor agent/debug JSON/JSONL、OpenTelemetry JSON traces/logs、通用 JSONL，
以及简单的 `.md`/`.markdown` 逐行日志。自动检测不明确时可显式使用
`--format claude-code` 等选择器。首版只处理本地 JSON；OTLP protobuf、
gzip、实时 Collector、网络采集和纯 Cursor UI 文本尚未实现。二进制、空
文件和不相关文本格式会被拒绝。日志内容是不可信数据，绝不会被执行。

分析结果区分观察事实、有限推断和未知项，并引用事件 ID 与源行号；它不
证明唯一根因，不提供实时监控，也不替代正式事故响应。

## 开发与贡献

```bash
python3 -m unittest discover -s skills/agent-run-postmortem/tests -p 'test_*.py' -v
python3 scripts/validate_all.py --root .
```

新增行为应先添加会失败的 fixture/test，再修改实现；所有派生产物都必须保
持脱敏。

## 路线图

- `renewal-deadline-auditor`（计划中）
- `creator-deal-auditor`（计划中）

以上名称目前不是已实现的 Skill 包。
