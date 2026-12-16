# Systematic Literature Review · 1.0

面向固定问题和有限语料的系统综述工作流。支持中英文，Python 3.9+，MIT 许可。
复制整个目录即可离线运行。必需代码只使用标准库，无外链、数据库账号或模型 API 依赖。

## 本地合成演练

在仓库中进入含 SKILL.md 的目录执行以下命令。

```sh
python3 -B examples/run_minimal_demo.py
python3 -B examples/run_minimal_demo.py --stdlib-only
python3 -B scripts/self_check.py
```

演练使用虚构校园树荫资料，9 个来源，10 条题录，另有一份合成评审意见。
包含预印本、错标、同源重复题录、相反观测、季节外推限制和参考区干扰。
examples/minimal_case 是输入，minimal_case_replay.json 提供人为编写的协议、证据与草稿。
演练脚本在临时目录逐步调用真实 CLI，结束后清理。它不读取 sample_outputs。
sample_outputs/expected_result_example.json 是加示例标志的结果快照，只有自检做对照。
要保留产物，可在空目录下调用 examples/run_minimal_demo.py 中的 replay(Path(...))。
自检验证内容和双模式等价性。公开发布后可用 --strict-github 要求两行链接文件。
本地检查只验证链接格式和包内目标存在性，匿名公开可读性需要另行验证。

## 六步使用

1. 按 SKILL.md 阅读任务和 case.json。默认输入 /input，工作 /app/work，交付 /app/output。可给每条命令传 --input、--work、--output。
2. 运行 python3 -B scripts/corpus_digest.py，读 corpus_summary.md，按需用 inspect_corpus.py 精查原文和夹具。
3. 按 schemas/review_protocol.schema.json 写 review_protocol.json，运行 python3 -B scripts/protocol_validator.py。
4. 将冻结版本与摘要带入 review_evidence.json，按 schemas/review_evidence.schema.json 完成人工语义判断，运行 python3 -B scripts/screening_and_appraisal.py。
5. 用 resources/report_template.md 写 draft.md，运行 python3 -B scripts/contract_compiler.py --append-missing-claims。
6. 运行 python3 -B scripts/consistency_auditor.py，读 gate_report.json。退 0 才完成，退 2 根据阻断项从受影响步骤重跑。

工作目录保留 criteria_lock.json、protocol.json、audit.json、candidate.json 和 tool_trace.jsonl。请勿手动修改生成物。
每轮产物按文件原子替换。单个工作目录串行写入，避免同时跑两个案例。
输入优先提供 sources 与 records 清单，逐条指定 source_id、record_id、相对路径、availability 和已知 study_cluster_id。
未显式列记录的 CSV、TSV、JSONL 题录表及简单 BibTeX、RIS 导出可按行段拆分。复杂同源多题录须给出记录映射。来源使用实际文件，题录及评审夹具结构参见示例。
可选 PDF 后端按 PyMuPDF、系统 pdftotext、pypdf、pdfminer.six、pdfplumber 顺序探测已安装版本。
不同后端的行号可能变化，复核时保留同一环境和提取日志。纯标准库仅支持简单文本流与部分 CMap，页序为文本流序。
无可用文字层、复杂字体、密码保护、图片或扫描件可能需要获授权的人工提取，此时保留 partial。

## 六份产物

|文件|用途|
|---|---|
|result.json|按输入契约发布，缺省见 schemas/result_fallback.schema.json|
|report.md|综述、原句、方案与条款、质量和敏感性、两幅 Mermaid 图|
|evidence_matrix.csv|全量题录、判定、条款、理由、引句、版本簇与反向论断|
|subquestion_trace.csv|问题、依赖、范围命中与对应结论|
|tool_trace.json|本工作流命令、时间、重试、摘要与复跑参数|
|final_reply_brief.md|交付状态、计数、句链及限制|

封闭契约未允许的内容保留在正文、CSV 和摘要。文本契约与未知注解需人工核对。
校验器覆盖常见 2020-12 子集，不解析外部或递归引用。保持原 case_id，遇互斥约束时说明冲突。
工具日志包含运行目录与调用参数，禁止把凭证放进命令行。tool_runner 仅运行经过检查的命令。
量表为工作流改编的评价提示。方法边界及更新约定见 resources 两份指南，修订时同时更新示例和 Schema。
