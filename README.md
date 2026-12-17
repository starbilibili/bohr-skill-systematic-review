# Systematic Literature Review · 2.0

面向固定问题和有限语料的系统综述工作流。支持中英文，Python 3.9+，MIT 许可。
复制整个目录即可离线运行。必需代码只使用标准库，无外链、数据库账号或模型 API 依赖。

## 本地合成演练

在仓库中进入含 SKILL.md 的目录执行以下命令。

```sh
python3 -B examples/run_minimal_demo.py --stdlib-only --keep-out /tmp/s6_demo
python3 -B scripts/self_check.py
python3 -B -S scripts/self_check.py --stdlib-only
```

演练使用虚构校园树荫资料，9 个来源，10 条题录，另有一份合成评审意见。
--keep-out 把 work/ 与 output/ 留存到指定目录便于查看；--pretty 美化 JSON 输出。
examples/minimal_case 是输入，minimal_case_replay.json 提供人为编写的协议、证据与草稿。
sample_outputs/expected_result_example.json 是加示例标志的结果快照，只有自检做对照。
自检验证内容、双模式等价与 v2 探针；公开发布后可用 --strict-github 要求单行仓库链接并匿名核对双 HTTP 200。

## 3 步换成你自己的科研语料

1. 把案例材料放进 /input（case.json、task.md、实际来源与可选评审意见），在 case.json 用严格 JSON 声明 output_contract。
2. 设 SKILL_DIR 指向本目录，按 SKILL.md 六步运行；每条命令独立自举 S/I/W/O，可用 --input/--work/--output 覆盖默认路径。
3. 先跑 corpus_digest.py --bootstrap 保底，再 --emit-skeleton 生成双空骨架；超 25 条用 evidence.part-*.json 分批后 --merge-parts 合并。

无状态命令示例（任意目录可跑）：

```sh
export PYTHONDONTWRITEBYTECODE=1
S="${SKILL_DIR:-/skills/weekly-skill}"
[ -d "$S/scripts" ] || { echo "Invalid SKILL_DIR: $S" >&2; exit 2; }
I="${INPUT_DIR:-/input}"; W="${WORK_DIR:-/app/work}"; O="${OUTPUT_DIR:-/app/output}"
mkdir -p "$W" "$O"
python3 -B "$S/scripts/corpus_digest.py" --bootstrap --input "$I" --work "$W" --output "$O" --max-chars 3500
```

## 六步使用

1. 按 SKILL.md 阅读任务和 case.json，运行 corpus_digest.py --bootstrap 写启动保底。
2. 运行 corpus_digest.py --emit-skeleton，用 inspect_corpus.py --summary/--case/--conflicts/--fixtures 分页精查。
3. 按 schemas/review_protocol.schema.json 填 review_protocol.json，运行 protocol_validator.py 冻结条款锁。
4. 将冻结版本与摘要带入 review_evidence.json，完成语义判断，运行 screening_and_appraisal.py（可 --merge-parts/--allow-partial-skeleton）。
5. 用 resources/report_template.md 写 draft.md，运行 contract_compiler.py --scaffold-draft --append-missing-claims。
6. 运行 consistency_auditor.py，读 gate_report.json。退 0 才完成，退 2 保留 partial 并从受影响步骤重跑。

工作目录保留 criteria_lock.json、protocol.json、audit.json、candidate.json、partial_diagnostics.json 与 tool_trace.jsonl。
每轮产物按文件原子替换；单个工作目录串行写入，避免同时跑两个案例。
输入优先提供 sources 与 records 清单，逐条指定 source_id、record_id、相对路径、availability 和已知 study_cluster_id。
可选 PDF 后端按 PyMuPDF、系统 pdftotext、pypdf、pdfminer.six、pdfplumber 顺序探测；--stdlib-only 或 SLR_STDLIB_ONLY=1 仅用标准库。

## 六份产物

|文件|用途|
|---|---|
|result.json|按输入契约发布，缺省见 schemas/result_fallback.schema.json|
|report.md|综述、原句、方案与条款、质量和敏感性、两幅 Mermaid 图|
|evidence_matrix.csv|全量题录、判定、条款、理由、引句、版本簇与反向论断|
|subquestion_trace.csv|问题、依赖、范围命中与对应结论|
|tool_trace.json|本工作流命令、时间、重试、摘要与复跑参数|
|final_reply_brief.md|交付状态、计数、句链及限制（<= 1100 字符）|

封闭契约未允许的内容保留在正文、CSV 和摘要；封闭无 case_id/status 时绝不强插，诊断存 partial_diagnostics.json。
校验器覆盖常见 2020-12 子集，支持懒式 $ref 与深度 >= 2 的树形递归 $defs；保持原 case_id，遇互斥约束说明冲突。
工具日志包含运行目录与调用参数，禁止把凭证放进命令行；tool_runner 仅运行经过检查的命令。
量表为工作流改编的评价提示；方法边界及更新约定见 resources 两份指南，修订时同时更新示例和 Schema。
