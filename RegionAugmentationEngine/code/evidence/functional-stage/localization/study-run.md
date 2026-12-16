# T3 单层结肠 CT 自动定位盲测

冻结的二维定位模型未达到本次启用的定位和下游增广两道工程判据。定位覆盖 1/3 个阳性病例，下游预测组 0/9 个参考目标生成合格候选。当前部署决策为停用。医学有效性与正式派发仍待范围确认和独立审核。[冻结协议](protocol.json) · [全量评估](evaluation.json) · [运行时拒绝记录](runtime/rejected/manifest.json)

## 独立来源与盲态

MSD Task10 Colon 公共训练清单的零基索引 6、7、8 固定为留出集。三例 255 张 CT 全部进入定位评价。冻结模型只收到原始轴位 CT 强度及毫米行列距。训练和筛参共使用 12 个互异病例，与三例留出无交集。推理完成并封存于北京时间 11:17:46。访问记录覆盖全部 255 张 CT，参考目录于封存后才建立，后验参考清单签发于 11:18:25。二维标注实例按单层 8 连通分量计，跨层重复出现的肿瘤对应各层各自的二维检测任务。[训练及模型](model/model-run.md) · [纯 CT 清单](manifests/ct-inputs.json) · [盲态文件访问证明](sources/ct-only-freeze.json) · [冻结预测](predictions/predictions.json) · [披露参考](references/references.json)

## 定位

每层在 IoU ≥0.50 的边上先最大化一对一匹配数量，再最大化匹配总 IoU。匹配对的轮廓偏差使用四邻域边界像素中心和原行列间距。HD95 取两个方向各自第 95 百分位中的较大值。[逐层、逐实例与逐配对数据](evaluation.json)

| 病例 | 轴位层 | 参考阳性层 | 目标召回 | 目标精度 | 参考阴性层特异度 | 匹配 Dice 中位 | 匹配 HD95 中位 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| colon_051 | 51 | 11 | 0/11 | 0/44 | 23/40 | 无匹配 | 无匹配 |
| colon_032 | 102 | 7 | 0/8 | 0/55 | 63/95 | 无匹配 | 无匹配 |
| colon_143 | 102 | 15 | 10/16 | 10/89 | 60/87 | 0.8403 | 7.6231 mm |
| 合计 | 255 | 33 | 10/35 | 10/188 | 146/222 | 0.8403 | 7.6231 mm |

模型输出 104 张非空、151 张空。匹配 10 对，漏检 25 个参考实例，多检 178 个预测实例。76/222 张参考阴性层有预测。病例覆盖、召回和精度各要求至少 80%，阴性层特异度至少 90%，匹配 HD95 中位最多 5 mm。这五项未通过。匹配 Dice 中位 ≥0.80 和 255/255 次有效推理通过。[门槛及分母](evaluation.json)

## 下游配对

三个病例按轴位索引可被 4 整除选定 65 层，包含 9 个独立参考目标和 56 张参考阴性层。两组使用参考长径加 0.5–2.0 mm 的同一闭区间、固定种子 11、23、37 和每组件每次 60 次 MSCEA 评价。预测臂独立运行已冻结的每个预测组件。IoU 配对用于候选复测。因此两臂对每个组件的计算预算相等，实际总计算量随组件数量而变。另在有预测的阴性层执行固定 10–100 mm 的对照请求。[预设规则](protocol.json) · [全部搜索、候选与复测](evaluation.json)

| 组别 | 完成尝试 | 评价次数 | 返回候选 | 独立复测合格候选 | 空间异常候选 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 参考标注组 | 27/27 | 1,620 | 27 | 27 | 0 |
| 冻结预测组 | 45/45 | 2,700 | 3 | 0 | 3 |
| 阴性层预测对照 | 81/81 | 4,860 | 81 | 0 | 81 |

目标级分母为全部 9 个预设层参考实例，含 6 个在定位阶段漏检的目标。配对表中仅参考组通过 9 个，两组同时通过、仅预测组通过和两组均未通过各 0 个。预测组要求合格率 ≥80% 且空间异常为 0，实测为 0/9 和 84 个不合格候选。复测用候选实际逆场同步映射独立标签，重新评价目标长径、参考许可区外像素变化、其他真实分量和保护区的改变。参考许可区以真实目标的固定方形像素邻域构建，医学定性判读另有适用边界。[下游分层与配对计数](evaluation.json)

- `colon_143-axial-0044` 的配对 IoU 为 0.7137。种子 11 的参考组候选复测长径为 49.6115 mm，参考许可区外变化 0 像素。预测组候选在同一请求中复测长径为 49.3065 mm，仍有 88 个参考许可区外图像像素变化。该候选按独立空间约束判为失败。[同层配对图](comparison-examples/paired-reference-pass-prediction-fail/review.png) · [数值和原候指纹](comparison-examples/paired-reference-pass-prediction-fail/review.json)
- `colon_051-axial-0000` 的独立参考为背景。种子 11 的预测驱动候选改动 1,852 个 CT 像素，均为非目标变化。[阴性层对照图](comparison-examples/reference-negative-prediction-change/review.png) · [数值和原候指纹](comparison-examples/reference-negative-prediction-change/review.json)

## 复算与实际存档

仓库保存冻结预测和独立披露的全部二维标签、逐层影像摘要、预设协议、完整评价结果、两个原候对照的 NPZ 和图。全量 CT 强度阵列和其他运行中间图像由固定原始 NIfTI 成员重建。图像数据来源与授权沿用 MSD 数据发布条款。已重新导出 255 张 CT、复推全部预测，并从保存的预测和披露参考重新运行下游评价。全量报告逐字节一致，416 个输出文件路径和 SHA-256 一致。[原始 CT 成员和摘要](sources/ct-only-members.json) · [参考成员和摘要](sources/reference-members.json) · [预测重放](sources/replay.json) · [下游重放](augmentation-replay.json)

从 `RegionAugmentationEngine/code` 运行。此次复算使用 Python 3.12.3、NumPy 2.5.5、SciPy 1.18.1、Pillow 13.0.0、nibabel 5.5.0。全阶段纯 CT 预测与后验参考重建见模型运行说明。下列命令从重建的 CT 和已封存工件复算评价及示例。声明的源清单 SHA-256 会在评价入口校对。[全阶段重建](model/model-run.md)

```bash
work=$(mktemp -d /tmp/t3-localization-replay.XXXXXX)
evidence=evidence/functional-stage/localization
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1

python3 -m examples.prepare_msd_colon_localization ct-only \
  --cache-dir "$work/ct-source" --output-dir "$work/ct-inputs" --fetch

python3 -m examples.run_localization_study evaluate \
  --inputs "$work/ct-inputs/inputs.json" \
  --predictions "$evidence/predictions/predictions.json" \
  --references "$evidence/references/references.json" \
  --protocol "$evidence/protocol.json" --out "$work/evaluation.json" \
  --artifacts "$work/augmentation"

cmp "$evidence/evaluation.json" "$work/evaluation.json"

python3 -m examples.render_localization_examples \
  --evaluation "$work/evaluation.json" --inputs "$work/ct-inputs/inputs.json" \
  --references "$evidence/references/references.json" --prediction-dir "$evidence/predictions" \
  --artifact-dir "$work/augmentation" --out "$work/comparison-examples"
```

## 使用入口

`localize` 接受 `--slice` 原始 NPZ 或材料清单。原始 NPZ 提供 `image` 与 `spacing_mm`，应省略 `lesion_labels`。直接传切片时同时给 `--material-id`、`--source-id`、`--dataset` 和 `--cancer-type`。模型可用时输出原图、预测标签、供增广读取的派生 NPZ、稳定的 `image_ref` 与 `annotation_ref`、每个实例的 `auto-N`，供任务选择和 T2 引用。此次实测的裸 CT 无部署配置时给出补标或跳过。显式提供绑定到研究报告的试验配置仍按失败门槛跳过。[无部署配置结果](runtime/unconfigured/manifest.json) · [研究配置拒绝结果](runtime/rejected/manifest.json)

常规 `single`、`compare`、`batch` 的材料清单可混合 `annotated_axial_ct`、`unannotated_axial_ct`。无标注项用 `dataset`、`cancer_type`、`modality`、`scope` 和 `source_id` 描述来源，省略 `lesions` 和 `annotation_source`。可信部署端通过 `--localization-approval` 与独立取得的 `--localization-approval-sha256` 提供范围确认。配置绑定同一版本的模型、适用范围、两阶段工程报告及 `review_record_ref`。正式 T2 派发还需要真实病例的独立评估、正式用途的范围确认和 T2 对该图与预测实例的引用，保留原有候选限额。预测只提供目标定位证据。受控同域输入回归覆盖两门通过及真实推理，医学与正式生产审批状态待确认。

工程规则若仅要求模型覆盖的肿瘤存在及候选长径，可在倾向 `source` 对象声明与已审范围一致的字段。纯定性证据由独立来源提供。材料清单中的已标注项沿用原有征象核对。

```json
"automatic_localization": {
  "criterion": "model_target_presence_and_axial_diameter",
  "dataset": "msd-task10-colon",
  "cancer_type": "colon"
}
```

## T2 只读能力审核

用真实 `colon_143-axial-0044` 原始 CT 和该图已冻结的研究预测引用构造数值试算需求及整批占比条件。官方 T2 Workbench 生成 `mode=real` 的 `review` 包，模型结构有效，能力仍为待验证。试算匹配同一 T2 图像、病例、预测实例和规则版本。未配置定位时逐图建议补标，失败研究模型的试验部署配置同样按原报告门槛拒绝。两份结果均经 Node 官方 T2 Reader 独立读回。试算输出为能力报告和摘要，生产派发状态与业务额度均未触发。[真实 CT 与参考绑定](runtime/capability/source-binding.json) · [官方 T2 review 包](runtime/capability/t2-review.json) · [无配置 Node 读回](runtime/capability/unconfigured/readback.json) · [模型失败 Node 读回](runtime/capability/rejected/readback.json)

受控正例在测试进程内替代外部部署授权边界，使用已实际推理和通过独立双门槛的合成模型和官方 T2 review 入口。复用同一预测引用并完成候选独立回读，报告保留 `dispatch_authorized=false` 和 `counts_toward_candidate_limit=false`。[专项测试](test-run.txt)

```bash
cap=evidence/functional-stage/localization/runtime/capability
work=$(mktemp -d /tmp/t3-review-localization.XXXXXX)
policy_sha=$(sha256sum "$cap/rejected-review-policy.json" | cut -d ' ' -f 1)
no_policy_report=$(python3 -m region_augmentation capability \
  --t2-handoff "$cap/t2-review.json" --materials "$cap/materials.json" \
  --t2-purpose review --out "$work/unconfigured")
rejected_report=$(python3 -m region_augmentation capability \
  --t2-handoff "$cap/t2-review.json" --materials "$cap/materials.json" \
  --t2-purpose review --out "$work/rejected" \
  --localization-approval "$cap/rejected-review-policy.json" \
  --localization-approval-sha256 "$policy_sha")
node examples/check_t2_capability.mjs "$no_policy_report" "$cap/t2-review.json" "$cap/materials.json"
node examples/check_t2_capability.mjs "$rejected_report" "$cap/t2-review.json" "$cap/materials.json"
```
