# T3 反馈驱动补生成复跑

本证据使用 MSD Task10_Colon 已标注轴位 CT 切片，包含经检查肿瘤标注全为零的同源对照层。筛选由独立像素、区域与长径读回模拟，反馈标记为 `simulated_t4: true`。正式 T4 服务联调待进行。[队列和数据许可](../../msd-colon-cohort/cohort.json)

在 `RegionAugmentationEngine/code/` 中执行以下命令。复跑会启动独立 CLI 进程，并保留每轮候选、独立读回、反馈文件、SQLite 账本与最终状态。

```sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
replay_dir=$(mktemp -d /tmp/t3-feedback-replay.XXXXXX)
python3 -m examples.replay_feedback_replenishment --out "$replay_dir"
```

同一批次、反馈和求解参数可直接重放。此命令会回读已提交补轮并发布当前批次状态。

```sh
python3 -m region_augmentation replenish \
  --out "$replay_dir/successful" \
  --materials "$replay_dir/inputs/materials.json" \
  --example-rules "$replay_dir/inputs/open-rules.json" \
  --input "$replay_dir/successful/initial-t4-simulated.json" \
  --budget 60 --population 10 --methods mscea hybrid --seeds 11 23 37
```

## T4 反馈字段

复用 `t3-t4-feedback-1`。`round_id` 是被筛选的父轮，`batch_id` 和 `binding` 与该批完全一致，`selected` 提供父轮已入选的 `candidate_id` 和跨轮稳定的 `pair_id`。正式批次提供 `simulated_t4: false` 和 `source` 对象，`source.producer` 为 `T4`，`source.review_record_ref` 引用外部 T4 的筛选记录。实际输入示例来自工程模拟。[逐字段样例](feedback.example.json)

| `replenishment` 字段 | 用法 |
| --- | --- |
| `round_id`、`round_number` | 补轮唯一 ID 与紧接父轮的序号。 |
| `missing_count` | T4 筛选后的全批图文对缺口。账本从已确认目标和累计唯一入选复核。 |
| `requested_candidate_count` | 可选候选申请份数，可大于图文对缺口。省略时取全批缺对数与明确组候选请求总和中的较大值。 |
| `groups` | 可选优先组，按数组顺序使用剩余候选额度。每组提供绑定的 `tendency_id` 和 `tendency_version`，并提供 `missing_count` 或 `requested_candidate_count`。两项都给时优先采用后者作为该组的候选意向数。每条倾向至多一组。 |
| `groups[].reference_ids` | 可选参考图 ID 列表，限定该组可使用的素材。每个种子、方法下按数组顺序尝试。省略时按原合同匹配。 |
| `parent_manifest_sha256` | 可选。提供时与父轮已提交候选清单的文件摘要严格核对。 |

未划入优先组的候选额度可由其他符合原合同的倾向与素材补充。组级缺口可只覆盖部分倾向。这里记录 T4 的申请意向、T3 实际生成和模拟筛选入选。整批医学占比由 T4 按同版规则独立复核。`--budget` 限定每个实际搜索的函数评价次数，`--seeds` 最多提供 16 个不同的非负种子。每个输出记录所属方法、种子和实际 FE。配额按全批已生成内容结算，原样计候选一份、入选零对。补轮按原图摘要、完整倾向版本与候选内容排除已发出内容。

`status.json` 每条倾向列出累计候选、实际唯一入选对数和零结果原因。只缺请求范围内的素材时，补轮清单记录 `requested_material_unavailable`，整批仍可接受下一条适用请求。目标已达、全批额度已尽或全批已无素材时，入口发布已结状态，账本维持现有轮次。

## 实际运行

| 场景 | 补轮申请 / 额度 / 实际候选 | 补轮实际 FE | 最终累计与原因 |
| --- | ---: | ---: | --- |
| 定向补足 | 4 / 4 / 3 | 180 | 5 候选、4 对、缺 0。满足目标。 |
| 最后一个名额 | 4 / 1 / 1 | 60 | 3 候选、2 对、缺 2。最高优先组使用最后一个名额。 |
| 指定参考层的标注中无目标 | 4 / 4 / 0 | 0 | 2 候选、1 对、缺 3。同批保留其他可用素材。 |
| 全批标注中无目标 | 3 / 0 / 0 | 0 | 0 候选、0 对、缺 4。全批停在首轮。 |

两个并行补轮进程只提交一份记录。重启重放、重复反馈和三种全批终态的不同新轮号具有同样的 SQLite 计数与状态摘要。逐份输出可核对源图摘要、候选内容、毫米读回、空间检查及模拟入选。[运行记录](report.json) · [独立复跑摘要](reproduction.json)
