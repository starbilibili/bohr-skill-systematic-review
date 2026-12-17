<!-- ILLUSTRATIVE_SYNTHETIC_EXAMPLE_ONLY -->
<!-- 精选摘录，非完整 report.md；完整产物由 contract_compiler.py 生成。 -->

# 校园树荫与午间地表温度

## 1. 问题与主结论
两份匹配地面且校准仪器的夏季报告记录了午间降温。 [C01] S01:p1:l6 S06:p1:l4
东侧草坪记录到午间升温 1 摄氏度。 [C02] S03:p1:l4
无法从纳入的夏季测量确定冬季效果。 [C03] S01:p1:l5 S06:p1:l3

## 2. 检索与规则
PICO: P=campus, I=tree shade, C=open, O=temperature

| strategy_id | database | boolean_blocks | executed | hits |
| --- | --- | --- | --- | --- |
| DB01 | Scopus | [I] tree shade/canopy (TITLE-ABS-KEY); [O] temperature/thermal (TITLE-ABS-KEY) | False | null |
| DB02 | Web of Science | [I] tree shade/canopy (TS); [P] campus/school (TS) | False | null |

## 3. 两轮筛选
| Stage | Count / reasons |
| --- | --- |
| records_identified_total | 10 |
| records_removed_before_screening_duplicates | 2 |
| records_excluded_r1 | 3 |
| r1_exclusion_reasons | E1:2, E2:1 |
| studies_included_records | 3 |
| studies_included_unique_clusters | 3 |

## 4. 可比证据与偏倚
| record_id | study_cluster_id | outcome | finding | overall_quality |
| --- | --- | --- | --- | --- |
| R01 | ST_R01 | noon surface temperature | lowered 3 C | high |
| R06 | ST_R06 | noon surface temperature | lowered 2 C | moderate |
| R03 | ST_R03 | noon surface temperature | increased 1 C | low |

## 5. 综合与冲突
| id | left | right | adjudication |
| --- | --- | --- | --- |
| CF01 | C01 | C02 | 测量条件不同，保留双方，不合并 |

## 6. 空白与下一步
| id | exclusion | next_test |
| --- | --- | --- |
| G01 | R07 [S07:p1:l3] "Only night readings in winter." | 冬季同日同步实测 |
