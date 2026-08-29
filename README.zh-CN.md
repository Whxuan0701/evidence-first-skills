# Evidence First Skills

这是一个本地优先的 Codex Skill 集合，用于把混乱的操作输入转换成可审计
的产物。每个 Skill 都保留自己的确定性脚本、参考资料、测试和界面元数据，
可以完整安装和复用。

## 已实现的 Skill

| 包 | 适用场景 | 主要产出 |
| --- | --- | --- |
| `agent-run-postmortem` | 需要复盘已经结束的本地 Agent 运行，并严格区分事实与因果判断 | 带源事件锚点的复盘报告和回归用例 |
| `supplement-integrity` | 投稿或返修前核对主文与 Supplementary/Extended Data 上传包 | Markdown 核对表、JSON findings 和 SHA-256 清单 |

新增包应包含 `manifest.yaml`，并在顶层声明 `required_files` 和/或
`required_directories` 列表。路径必须相对于包目录，`SKILL.md` 始终必需。
没有清单的旧包继续使用兼容性的历史校验规则。

## 快速开始

请保留完整的 `skills/` 目录。只复制 `SKILL.md` 会丢失脚本、参考资料、
测试和元数据，无法得到完整可用的 Skill 包。

### Agent 运行复盘

```bash
python3 skills/agent-run-postmortem/scripts/analyze_run.py TRACE.jsonl \
  --output-dir ./postmortem-output --format auto
```

命令会生成 `postmortem.md`、`timeline.json`、`regression-cases.yaml` 和
`redaction-report.json`。已有文件必须使用 `--force`，并先取得明确替换授权。

### Supplement 完整性

```bash
python3 skills/supplement-integrity/scripts/audit_supplement_integrity.py \
  --manuscript manuscript.tex \
  --supplement-dir Supplementary \
  --output-dir ./supplement-integrity
```

投稿门禁建议同时追加 `--fail-on-blocking --fail-on-unknown`，让未知项也使门禁
失败；其他工具需要从标准输出读取完整报告时可追加 `--json`。已有报告需要
`--force` 才会替换。工具只读，并拒绝把输出目录放进待上传的补充材料目录；支持
`S1.png` 裸命名和跨行（multi-line）图注，`UNKNOWN` 不能当作通过。

## 证据边界

生成的报告可能含有正文摘录、文件名、图注、绝对路径或其他私密材料；分享前
必须审查并脱敏，不要把真实私人材料报告提交到这个公开仓库。

这些 Skill 会区分观察事实、有限解释和明确未知项。主文或补充文件哈希失败时会标为
`UNKNOWN`，不会给出完整性通过结论。它们不会执行输入文件中
出现的命令，不会上传或改写原始材料，不会把症状证明成唯一根因，也不会推断
科学有效性或替代人工核对期刊规则与渲染稿。

运行复盘支持本地 Codex、Claude Code、Cursor、OpenTelemetry JSON、通用 JSONL
和 Markdown trace。OTLP protobuf、gzip、实时 Collector、网络采集和纯 Cursor
UI 文本尚未实现。

## 开发

```bash
python3 -m unittest discover -s skills/agent-run-postmortem/tests -p 'test_*.py' -v
python3 -m unittest discover -s skills/supplement-integrity/tests -p 'test_*.py' -v
python3 scripts/validate_all.py --root .
```

新增行为应先添加会失败的 fixture 或契约测试，再修改实现；提交派生产物前必须
去除密钥和个人路径。

## 路线图

以下只是探索中的名称，目前不是已实现的包：

- `submission-preflight`
- `repro-pack`
- `editorial-status`
- `figure-provenance`
- `author-metadata-audit`
