# Evidence First Skills

这是一个本地优先的 Codex Skill 集合，用于把混乱的操作输入转换成可审计
的产物。每个包保留完整脚本、参考资料、测试和界面元数据。

## 已实现的 Skill

| 包 | 适用场景 | 主要产出 |
| --- | --- | --- |
| `agent-run-postmortem` | 复盘已经结束的本地 Agent 运行 | 带源事件锚点的复盘和回归用例 |
| `agent-eval-integrity` | 审计 benchmark 的分母、自主性、超时、重试、延迟或条件漂移 | 完整性 JSON、Markdown 核对表和脱敏报告 |

## 快速开始

```bash
git clone https://github.com/Whxuan0701/evidence-first-skills.git
cd evidence-first-skills
```

请保留完整的 `skills/` 目录。只复制 `SKILL.md` 会丢失脚本、参考资料、
测试和界面元数据。

### Agent 运行复盘

```bash
python3 skills/agent-run-postmortem/scripts/analyze_run.py TRACE.jsonl \
  --output-dir ./postmortem-output --format auto
```

命令会生成 `postmortem.md`、`timeline.json`、`regression-cases.yaml` 和
`redaction-report.json`。已有文件必须使用 `--force`，并且应先取得明确的
替换授权。

### Agent 评测完整性

```bash
python3 skills/agent-eval-integrity/scripts/audit_eval_integrity.py episodes.jsonl \
  --spec evaluation-spec.json --output-dir ./evaluation-integrity \
  --fail-on-blocking --fail-on-unknown
```

审计会区分自主成功和人工协助成功，显式处理超时/删失，折叠已声明的 retry，
并检查冻结条件 fingerprint；retry 环和冲突的重复元数据会阻断审计；绝不会
执行输入内容。存在超时时选择一个明确政策，
例如 `--timeout-policy failure`、`--timeout-policy exclude` 或
`--timeout-policy censored`，只有确认替换已有产物时才使用 `--force`。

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

两个 Skill 都区分观察事实、有限推断和未知项；它们不会证明唯一根因、统计
显著性、模型质量，也不会把人工介入后的成功算成自主能力。

## 开发与贡献

```bash
python3 -m unittest discover -s skills/agent-run-postmortem/tests -p 'test_*.py' -v
python3 -m unittest discover -s skills/agent-eval-integrity/tests -p 'test_*.py' -v
python3 scripts/validate_all.py --root .
```

新增行为应先添加会失败的 fixture/test，再修改实现；所有派生产物都必须保
持脱敏。

## 路线图

- `renewal-deadline-auditor`（计划中）
- `creator-deal-auditor`（计划中）

以上名称目前不是已实现的 Skill 包。
