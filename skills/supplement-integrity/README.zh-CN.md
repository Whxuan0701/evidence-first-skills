# `supplement-integrity`

[English](README.md)

`supplement-integrity` 是一个离线、只读的投稿包预检工具：把主文根文件和真正要上传的 Supplementary/Extended Data 目录放在一起检查，尽早发现“正文写了 Supplementary Fig. 2，但包里没有对应文件”这类低级却高成本的问题。

## 适合用它做什么

- 核对 `Supplementary Figure/Table/Methods`、`Extended Data Fig./Table` 和 `Fig. S1`/`Table S1` 的正文引用；也识别 `S1.png`、`S1_Fig...` 这类裸文件名。
- 找出缺失引用目标、未被引用的孤儿文件、重复编号和内部编号跳号。
- 在可抽取文本的主文/补充材料中比较重复图注和同一标签附近的关键数值候选，支持跨行（multi-line）图注。
- 为每个补充文件记录相对路径、字节数和 SHA-256，方便审计或交接。

## 典型请求

- “投稿前帮我核对正文里的 Supplementary Fig. 1–6 是否都在上传目录里。”
- “这次返修只改了补充图，检查有没有孤儿文件、编号跳号或图注数值漂移。”

## 你需要提供

- 一个主文根文件（LaTeX、Markdown、TXT、DOCX 或可检索 PDF）。
- 真实投稿包中的 Supplementary/Extended Data 文件夹；目标期刊名称可选。

## 产出

- Markdown 人工核对表和 JSON 机器报告。
- 每条 finding 的状态、来源行证据、文件哈希和未能检查的边界。

## 快速开始

```bash
python3 skills/supplement-integrity/scripts/audit_supplement_integrity.py \
  --manuscript manuscript.tex \
  --supplement-dir Supplementary \
  --output-dir supplement-integrity
```

CI 或投稿门禁建议同时追加 `--fail-on-blocking --fail-on-unknown`，这样 `UNKNOWN` 也会阻止门禁；其他工具需要从 stdout 读取报告时追加 `--json`。已有报告默认不会覆盖，确认替换时追加 `--force`。输出目录会生成：

- `supplement-integrity.md`：先读的人工核对清单。
- `supplement-integrity.json`：机器可读的稳定报告，适合归档或接入 CI。

## 状态解释

| 状态 | 含义 |
|---|---|
| `BLOCKING` | 引用目标缺失、同一标签对应多个文件等，提交前必须处理。 |
| `WARNING` | 孤儿文件、跳号、图注重复或数值候选不一致，需要作者核对。 |
| `INFO` | 记录哈希等审计事实。 |
| `UNKNOWN` | 无法可靠抽取文本、推断标签或记录哈希；不能当作通过。 |

## 运行和依赖

脚本只依赖 Python 标准库。可检索 PDF 需要系统提供 `pdftotext`；没有它时 PDF 仍会被哈希和清点，但文本相关结论会标为 `UNKNOWN`。图片和表格文件不会被猜测内部图注。单个 `Supplementary_Information.pdf` 容器在可抽取文本时会读取内部标签；不可读时标为 `UNKNOWN`，不会误报为缺失图。一个文件承载多个资产的复合文件名（例如 `Supplementary_Figure_1_and_2.pdf`）不会被拆成多个标签；请改用明确的聚合容器命名，或人工复核映射。只用文件名识别标签时，建议采用 `Supplementary_Figure_1.pdf`、`SI_Fig1.png`、`Supplementary_Table_2.xlsx`、`Supplementary_Methods.docx` 等稳定命名。

## 边界

报告可能复制正文摘录、图注、文件名和绝对路径；分享前必须脱敏，绝不要把真实报告提交到公开仓库。

报告目录必须放在补充材料目录之外；命令行会拒绝可能污染待上传包的路径。
工具不会替代图像视觉审查、统计审查、数据可用性政策或返修回复，也不会解析只有 `\ref{...}` 的隐式 LaTeX 标签。

工具不会修改、重命名、删除或上传任何原稿/补充材料，也不会补写缺失数字或期刊规则。LaTeX 里只有 `\ref{...}` 而没有可见 `Supplementary`/`Extended Data` 文本时，需要人工检查渲染稿。

静态 LaTeX `\input`/`\include` 只读取项目根目录内的可读文本；缺失、不支持或越出根目录的目标会标为 `UNKNOWN`，不会为了检查而读取包外文件。生成报告含输入文件的绝对路径，分享或提交前请检查其中是否有个人目录名。

只有 `.tex` 和 `.latex` 源文件会按 LaTeX 规则去除注释；TXT、Markdown、DOCX 和 PDF 文本中的百分号会保留为普通内容。

## 相邻检查

图件视觉检查、统计报告审查、数据可用性审查和返修信件 QA 需要另行
执行。本工具不会推断科学有效性或某一期刊的合规结论。

JSON 字段和 finding code 见 [references/output-contract.md](references/output-contract.md)。
