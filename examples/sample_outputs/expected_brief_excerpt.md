<!-- ILLUSTRATIVE_SYNTHETIC_EXAMPLE_ONLY -->
<!-- 精选摘录：complete 与 partial 降级双样板，均 <= 1100 字符。 -->

## complete 样板

```text
# synthetic-courtyard · complete
问题: 在模拟校园中，树荫相对露天能否降低午间地表温度，证据能外推到冬季吗？
PRISMA: 识别10 / 重复2 / R1排3 / R2排2 / 不可得0 / 纳入3(簇3) | 一致率0.9 κ=0.84375
结论: 夏季配对实测支持降温，冬季效果未知。
论断: [C01] 两份匹配地面且校准仪器的夏季报告记录了午间降温。 [S01:p1:l6] (high)
质量与敏感性: high:1, low:1, moderate:1 | 稳健=False
冲突/空白: CF01 | G01
门禁: 8/8
产物: result.json · report.md · evidence_matrix.csv · subquestion_trace.csv · tool_trace.json · final_reply_brief.md
```

## partial 降级样板

```text
# synthetic-courtyard · partial
问题: 在模拟校园中，树荫相对露天能否降低午间地表温度，证据能外推到冬季吗？
PRISMA: 识别10 / 重复2 / R1排3 / R2排2 / 不可得0 / 纳入0(簇0) | 一致率0.9 κ=0.84375
门禁未过(Gate 4): Zero included records. No synthesis possible
产物: result.json · report.md · evidence_matrix.csv · subquestion_trace.csv · tool_trace.json · final_reply_brief.md | 诊断: $W/partial_diagnostics.json
```
