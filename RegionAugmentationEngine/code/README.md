# T3 目标区域增广

T3 在单张轴位 CT 上对已定位的病灶做局部增广。原图、候选和两侧标注共用同一栅格，保留源片提供的像素间距。每份结果记录完整倾向、来源、版本、同一病灶的对应关系、许可区、保护区和实际变化，供 T4 独立核验。当前结肠 CT 可用路径是随图提供病灶标注。无标注切片也可提交，系统会按定位评估结果给出依据，或提示补标、跳过该项。

## 阶段验收范围

| 验收项 | T3 可交付内容 | 核验依据 |
|---|---|---|
| A03 · F05 目标病灶 | 按原图观察选取同一病灶，在许可区同步形变 CT 与标注。核验候选毫米长径及邻灶保护 | [五病例对照](evidence/msd-colon-cohort/summary.json) · [漏检、错检及模型启用结论](evidence/functional-stage/localization/study-run.md) |
| A03 · F06、F07 逐条结果 | 独立记录原图、候选、完整倾向、版本和来源。可复测数值规则，定性征象保留独立判读状态 | [多病例实片读回](evidence/msd-colon-cohort/reproduction.json) · [定性、复合与强化任务](evidence/functional-stage/findings/summary.json) |
| A05 · F09、F10 批次交接 | 按倾向汇总候选与缺口，同版补生成、跨轮去重并共用总额度。可从每份候选读回原图、病灶和规则 | [按缺口定向补生成](evidence/functional-stage/replenish/report.json) · [固定计数用例](evidence/engineering/counts.json) |
| T2 求解能力回传 | 对具体素材试算控制变量范围，分别报告找到数值变体、待独立判读、预算用尽与素材不可用 | [两种官方包的工程读回](evidence/functional-stage/capability/summary.json) |

正式联调需要 T2 提供经过确认且允许派发的同版任务。完整医学征象、入选后的实际分布和最终图文对由 T4 独立核验。T4 提供真实筛选回执后，可沿用同一批次测试补生成及最终缺口。

正式审查累计 2/3 次。规划前的第一次审查记录在[执行计划](../../方案/子任务T3/T3目标区域增广执行计划.docx)。验收前的第二次审查结论如下。

> 判断：继续。风险：① 当前定位模型会漏检或误检。② 长径与空间约束达标的候选仍可能丢失定性征象。③ 真实 T4 的入选与分布回执尚待联调。

## 安装和试跑

在 `RegionAugmentationEngine/code` 使用 Python 3.11 或更新版本运行。示例采用虚拟环境。

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -r requirements.txt
python3 -m pip install 'opencv-python-headless>=4.8,<5'  # 论文整图 MSCEA 路径和对应测试
python3 -m unittest discover -s tests -v

python3 -m examples.make_engineering_inputs /tmp/t3-inputs
python3 -m region_augmentation single --materials /tmp/t3-inputs/materials.json \
  --example-rules /tmp/t3-inputs/rules.json --reference-id engine-01 --tendency-id example-widen \
  --method hybrid --seed 11 --out /tmp/t3-single
python3 -m region_augmentation verify --manifest /tmp/t3-single/manifest.json --out /tmp/t3-single/readback.json
```

本次完整回归共 86 项，全部通过，跳过 0 项。覆盖 T2 官方读回、定性与定量规则、缺尺度、自动定位回退、论文目标、同版补轮、并发及终止条件。阶段验收另在新目录独立复跑公开病例、候选归属和跨轮计数。[本次回归日志](evidence/functional-stage/test-run.txt) · [阶段验收记录](evidence/functional-stage/acceptance.json) · [先期 47 项回归](evidence/msd-colon-cohort/test-run.txt)

合成输入包含区间外基线、同层邻近病灶、边缘附近病灶和无病灶切片。`compare` 按方法、素材、倾向和种子独立运行，每组单独记录搜索评价与输出。`single` 和 `compare` 仅接收工程规则或 T2 预检包。真实派发由 `batch` 用持久账本约束累计候选额度。

## 输入约定

切片采用 NPZ，读取关闭 pickle。`image` 是有限值二维灰度数组。`spacing_mm` 如提供，必须包含行、列两个有限正毫米值。已标注素材的 `lesion_labels` 是同栅格的非负整数数组，零为背景，每个正标签对应一个 8 连通分量。已标注且本层没有目标时可提供全零标注。未标注素材使用 `material_kind: "unannotated_axial_ct"`，省略 `lesion_labels`。可同时提供同栅格的 `allowed_mask` 与 `protected_mask`。目标外的其他标注自动纳入保护区。

原片缺少像素间距时，长径与自动定位按该张记录 `source_spacing_missing`，可补充原影像的物理元数据或跳过，批内其他素材继续处理。有可靠标注和同灶观察的纯定性倾向仍可在原像素网格生成局部变体。读回将物理尺度记为缺失，毫米核验记为不适用。

材料列表格式如下，路径相对于材料 JSON。每个正标签须声明一次。在同一材料和倾向上，按材料文件中的病灶顺序取首个已记录为 `present` 的病灶，也可用 `--lesion-id` 指定。`absent`、`unverified` 或缺少相应观察时，跳过该匹配并记录原因。观察关联完整倾向。可带原始描述 `original_description`、标注来源 `annotation_source`、显示强度范围 `display_window` 及 `provenance`。`provenance` 可为对象、文字引用或同目录 JSON 文件，文件内容随候选归档。

```json
{
  "schema_version": "t3-materials-1",
  "materials": [
    {
      "id": "reference-1",
      "slice": "slice.npz",
      "material_kind": "annotated_axial_ct",
      "scope": "single_axial_slice",
      "modality": "CT",
      "lesions": [
        {"id": "lesion-1", "label": 1, "findings": {
          "example-size": {"status": "present", "basis": "已核对原图和配套病灶标注"}
        }}
      ]
    }
  ]
}
```

工程规则 `t3-example-rules-1` 的倾向带 `id`、`original_text`、`source` 和闭区间 `interval_mm`。`source.kind` 为 `engineering_example`，`source.reference` 记录示例出处。文本记录同一个预先设定的长径规则，执行入口以结构化区间为准。允许对合成影像和已标注实片运行工程试验，输出始终标记工程用途。示例模板见 [合成规则](evidence/engineering-2026-11-24/inputs/rules.json)。

## T2 预检和正式派发

`--t2-handoff` 调用同仓 T2 的官方读回器，核对确认事件、任务、配置、模型、规则与交接包摘要。预检读取 `preflight` 用途，正式 `batch` 和 `replenish` 默认要求 `dispatch`。可带 `--expected-binding` 提供调度端预期的版本字段。材料 `id` 及病灶 ID 与 T2 的 `id`、`lesionRef` 对齐，`t2_reference` 声明 T2 确认的 `imageRef`、`annotationRef`、`cancerType`，字段分别为 `image_ref`、`annotation_ref`、`cancer_type`。同时核对模态、尺度及轴位范围。

正式派发包须带通过 T2 校验的试算范围。首轮及补轮在生成候选、登记反馈或扣减累计额度前，逐一核对本轮所用的倾向、参考图、原片 NPZ 的 SHA-256、病灶 ID 和标注标签。开批时至少提供一张本轮适用且已覆盖的参考图。已有确认的参考图即使未预填 `npzSha256`，也可沿用同版复查包完成试算并重新导出派发包。对缺少试算范围的早期派发包，可沿用原确认补做试算。用于自动定位时，T3 还须独立核验定位审批及评估，再将实际使用的审批、评估、预测摘要和复核记录与派发包核对。

正式首轮和补轮默认使用试算通过的方法、控制点数、每轴最大位移和许可区余量。显式指定时需与试算一致。种子、评价预算和本轮候选申请可按批次需要设置。

有候选最大轴位长径规则时按毫米约束同一病灶。有明确原始观察及经确认的完整定性保持规则时，可在许可区内生成轮廓变体，提交 T4 逐图判读。没有数值要求时，独立读回中的 `passes_numeric_rules` 为 `null`。同时要求区间和定性征象时，两种结果分别记录。已确认的可测长径强化比较同灶原图和候选的实际毫米增量。超出已实现指标的强化要求会列出缺少的判据。整批占比随规则一并传给 T4，在入选集合上核验。

在同仓 T2 提供 Node 和本地依赖时，可重新生成预检包。该命令调用实际 T2 工作台走工程确认、建模与预检导出。

```sh
node examples/make_t2_preflight.mjs /tmp/t3-t2-preflight.json
python3 -m region_augmentation preflight --t2-handoff /tmp/t3-t2-preflight.json --out /tmp/t3-t2-readback.json
```

预检证据由 T3 和 T4 两种官方读回方式取得同版规则，`generation_ready` 为 `false`。所读完整句子包含椭圆形与边界清楚，定性仍交给独立复核。[预检原包](evidence/engineering-2026-11-24/t2/preflight-bundle.json) · [读回](evidence/engineering-2026-11-24/t2/readback.json)

建模后可用 `capability` 给 T2 回传各条倾向在具体素材上的试算结果。该入口接受官方 `review` 和 `preflight` 包，输出版本绑定、图像与规则摘要、实际可移动控制点范围、评价次数和独立复测结果。四类结果分别表示已找到数值达标候选、已找到待定性复核的变体、在预算内未找到可行候选、素材或规则不适用。T2 保留派发决定，试算候选不计入业务批次。真实结肠原片还通过了官方 `review` 载体的回退试验，当前模型未获启用，报告保留不可用的原因。[两种交接包的试算与读回](evidence/functional-stage/capability/summary.json) · [完整征象与强化验收样例](evidence/functional-stage/findings/summary.json) · [真实原片的审核报告与读回](evidence/functional-stage/localization/runtime/capability/rejected/readback.json)

```sh
cap_inputs=evidence/functional-stage/capability/review/inputs
python3 -m region_augmentation capability --t2-handoff "$cap_inputs/t2-review.json" \
  --materials "$cap_inputs/materials.json" --out /tmp/t3-capability
```

## 三法同预算

三个方法共享同一素材、许可区、毫米区间、控制点硬界及每组总评价预算。每个提案连同原样和后续种子搜索均计一次评价。候选长径取目标轮廓像素中心的最大二维物理距离。搜索最大化到闭区间中点绝对距离的负值，超出闭区间的毫米距离为违反量。区域外变化、保护区改变、折叠或目标标注失效的变形不可行。MHOA 扫描提案所得可行解，MSCEA 和联合方法在末代取可行解，各按目标排序。候选保存阶段以同参数直接从原图重放，记录保留搜索阶段已经完成的评价次数。标注使用同一逆映射作最近邻采样。

本项目默认将短轴对应的初始微尺度半径设为约 1 像素。`--alpha` 可显式设置比例，报告中可查实际比例、两轴初始半径和每个控制点的硬界。

论文原分类目标另用 CIFAR-10 官方测试集前五张猫类图像复算。MSCEA 使用已训练的 ResNet20 提供 64 维特征和原类别概率，五次搜索共 1,500 次评价。返回的 10 张图均满足概率约束，其中 9 张发生像素变化、1 张为原样。MHOA 对 20 组五图变形按类内二维熵均值和方差打分，最佳变形组损失 0.06676，高于原样组的 0.00114。分类器选用和样本量与论文的分类实验有区别。这里复核的是原目标的计算与搜索结果，结肠 CT 的方法取舍以实片对照为据。[论文指标试跑与复现命令](evidence/functional-stage/paper/README.md) · [实现、参数与论文对照](../research/论文方法实现对照.md)

```sh
python3 -m region_augmentation compare --materials /tmp/t3-inputs/materials.json \
  --example-rules /tmp/t3-inputs/rules.json --reference-id engine-01 --tendency-id example-widen \
  --seeds 11 23 37 --budget 60 --population 10 --out /tmp/t3-comparison
python3 -m region_augmentation verify --manifest /tmp/t3-comparison/manifest.json --out /tmp/t3-comparison/readback.json
```

合成对照的原样长径为 16.500 mm，工程区间为 17.6–19.0 mm。独立读回的 25 份候选长径为 17.850–18.692 mm，区外变化、保护区变化和错灶标签均为 0。三组各有 3/3 个种子生成可行候选，数值可行评价数分别为 MHOA 9/180、MSCEA 46/180、联合法 25/180。这组有限样例支持保留三法作对照，后续方法取舍仍待多病例复验。[逐次运行和候选](evidence/engineering-2026-11-24/comparison/manifest.json) · [独立读回](evidence/engineering-2026-11-24/comparison/readback.json)

### 已标注真实单片

MSD Task10_Colon 首例 `colon_219` 的最大标注面积轴位层已按上述格式归档。源切片索引为 42，网格 512×512，行列间距均为 0.703125 mm。示例闭区间 `[L0 + 0.5, L0 + 2.0]` 在比较前设定，`L0` 为原样长径。该运行沿用相同的候选生成与复测入口。

```sh
python3 -m region_augmentation compare --materials evidence/msd-colon-219/input/materials.json \
  --example-rules evidence/msd-colon-219/input/rules.json --reference-id colon_219-axial-42 \
  --lesion-id colon_219-lesion-1 --seeds 11 23 37 --budget 60 --population 10 \
  --alpha 0.001953125 --top-k 1 --out /tmp/t3-colon-219
python3 -m region_augmentation verify --manifest /tmp/t3-colon-219/manifest.json --out /tmp/t3-colon-219/readback.json
```

[来源、抽取与许可证](evidence/msd-colon-219/input/source.json) · [试验、逐候选原图和标注路径](evidence/msd-colon-219/comparison/manifest.json) · [独立读回](evidence/msd-colon-219/comparison/readback.json) · [独立审计](evidence/msd-colon-219/audit.json) · [标注对照图](evidence/msd-colon-219/comparison.png) · [复跑记录](evidence/msd-colon-219/reproduction.json)

### 五位新患者的长径对照

主队列取公开训练清单中紧随先导病例 `colon_219` 的五位患者，依次为 `colon_207`、`colon_215`、`colon_194`、`colon_098`、`colon_086`。每例取肿瘤标注总面积最大的轴位层，面积相同时取较低层索引。层内以最大的八连通标注分量为目标，其余分量受到保护。连续入组和选层均依据原标注，在运行搜索前确定。[MSD 公开数据登记](https://registry.opendata.aws/msd/)

三法各自用同样的 3 个种子，每个种子有 60 次评价，目标为各病例源长径增加 0.5–2.0 mm。每次最多保留一个候选。方法比较先看有达标候选的患者数，再看每位患者的三次运行各有几次返回。种子重复用于衡量同一切片上搜索的稳定性，患者数单独统计。另选一个含两个或更多标注分量、且其中至少两个分量各有 16 像素以上的层面检查保护效果，独立列出。同一患者的二维标注分量与临床病灶个数之间的对应仍需独立判读。

五例的原始标注长径为 22.479–59.631 mm，主队列共评价 2,700 次。每行的患者数和运行数均以返回至少一份达标候选计。

| 方法 | 患者 | 运行 | 达标提案 / 评价次数 | 几何检查拒绝的提案 |
|---|---:|---:|---:|---:|
| MHOA | 4/5 | 7/15 | 30/900 | 753 |
| MSCEA | 5/5 | 15/15 | 392/900 | 134 |
| MHOA + MSCEA | 5/5 | 13/15 | 147/900 | 544 |

35 份候选的像素内容互异，同一目标的独立长径复测全部落在各自的示例区间内。许可区外影像和标注的变化均为 0 像素。联合方法在各病例成功的种子数依次为 2、3、3、2、3，单独使用 MSCEA 均为 3。本轮将 MSCEA 作为后续相同长径任务的对照基线。病灶边界的临床表现、邻近未标注结构及完整医学倾向仍待独立复核。[逐例结果和失败原因](evidence/msd-colon-cohort/summary.json)

`colon_207` 的独立保护对照取第 39 层（索引从 0 开始）。第二分量共 58 像素，其中 42 个位于目标外扩 6 像素的邻域内。5 份达标候选中，整个保护分量的影像与标注均与原图逐像素一致。[保护对照图](evidence/msd-colon-cohort/cases/colon_207-protection/comparison.png) · [保护区独立复测](evidence/msd-colon-cohort/cases/colon_207-protection/audit.json)

原图的适用性另用同一患者验证。第 36 层有肿瘤标注，源长径 56.760 mm 在示例区间外，局部增广后量得 58.004 mm。第 43 层未标注肿瘤，系统跳过该层。另有一条工程倾向要求原图能证实肿瘤位于升结肠。源材料缺少结肠分段依据，该批共 0 次搜索、0 份候选。交接记录保留完整原文、出处、版本和逐图原因。[适用性对照及读回入口](evidence/msd-colon-cohort/applicability/applicability.json)

在本目录可直接用已归档的切片复跑。`reproduce` 把第二次运行写进新目录，核对每份候选的数组及归档文件。本轮在另一目录重跑，主队列和保护对照共 40 份候选的像素数组及归档摘要一致，140 个输入和结果文件逐字节一致。[独立复跑记录](evidence/msd-colon-cohort/reproduction.json)

```sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
cohort_replay_dir=$(mktemp -d /tmp/t3-colon-cohort.XXXXXX)
python3 -m examples.run_msd_colon_cohort reproduce --baseline evidence/msd-colon-cohort \
  --out "$cohort_replay_dir" --report "$cohort_replay_dir/reproduction.json"
python3 -m examples.run_msd_applicability --out /tmp/t3-colon-applicability
```

要从原始三维 CT 重新抽取切片，可先安装 `nibabel>=5,<6`，再运行 `python3 -m examples.prepare_msd_colon_cohort --source-dir /tmp/t3-msd-source --output-dir /tmp/t3-colon-inputs --fetch`。病例、层索引、物理坐标、许可和 SHA-256 可随输入追溯。[入组与素材索引](evidence/msd-colon-cohort/cohort.json)

## 无标注 CT 的自动定位

`localize` 先对原片定位，供上游取得模型版本、源切片摘要、预测标注引用及各分量编号。`single`、`compare`、`batch` 的材料清单可混合已标注与未标注切片。没有通过验证的定位依据时，输出逐张补标或跳过的原因，其余适用材料继续处理。下面的命令可用随库裸 CT 查看当前回退结果。

```sh
python3 -m region_augmentation localize \
  --slice evidence/functional-stage/localization/sources/examples/ct-only/colon_051-axial-0025.npz \
  --material-id colon_051-25 --source-id colon_051 --dataset msd-task10-colon \
  --cancer-type colon --out /tmp/t3-localization-source
```

本次工程盲测在另三位患者的全部 255 张轴位层上推理，先封存预测，再读取参考标注。轻量二维 U-Net 使用其他 9 例训练和 3 例选参。每层以 IoU 至少 0.50 做一对一匹配，独立分开评估定位和使用预测轮廓后的增广。所有定位和增广判据在打开留出标注前固定。[盲测协议](evidence/functional-stage/localization/protocol.json) · [模型、病例划分与推理复现](evidence/functional-stage/localization/model/model-run.md)

**该模型在真实结肠 CT 上保持关闭。** 35 个参考目标分量中匹配到 10 个，188 个预测分量中有 178 个错检。固定评价子集的 9 个参考目标，用参考标注驱动时全部获得独立核验达标的变体，用预测轮廓驱动时为 0 个。病例 `colon_143` 的轴位索引 44 展示了部分轮廓匹配后仍可能出现的问题，其中一份预测驱动候选在真实许可区外改变了 88 个 CT 像素。独立重跑得到相同的 255 张预测，增广对照的 416 个工件摘要全部一致。[盲测结果和复跑命令](evidence/functional-stage/localization/study-run.md) · [同层两种定位的增广对照](evidence/functional-stage/localization/comparison-examples/paired-reference-pass-prediction-fail/review.png) · [真实裸片的回退记录](evidence/functional-stage/localization/runtime/unconfigured/manifest.json)

## 批次、模拟反馈和验收证据

`batch` 的 `--out` 每批独用。真实派发的首轮、补轮和反馈均复用同一批号、同版绑定及相同的私有输出目录。批号、材料摘要、规则版本和历史轮次保存在 `ledger.sqlite`。同一轮号和请求重跑读取原结果，修改已提交请求时返回冲突。每轮申请可高于尚缺图文对数量，由累计剩余额度裁剪。补轮可用 `--tendency-id` 与 `--reference-id` 缩小范围，仍绑定原任务、规则、材料集。已提交同素材同倾向的相同候选内容从补轮输出中去重。`status.json` 的发布和账本写入串行，每轮摘要和整批倾向统计给出零结果原因。

`verify` 从候选及原图重算长径、许可区域与区外差异，核对源图、标注图、规则包等文件摘要。工程批次可另用 `--feedback-out` 导出模拟 T4 的选入列表，再由 `feedback` 提交。原样计一份候选、零份变化候选。累计入选只统计独立反馈中新增选入的唯一图文对。待反馈时的缺口是当前值。达标、额度耗尽或可用素材耗尽后给出最终状态。

正式 `feedback` 接收外部 T4 产生的 `t3-t4-feedback-1`。提供 `batch_id`、`round_id`、与该批完全一致的 `binding`、`simulated_t4: false`、`source: {"producer":"T4","review_record_ref":"…"}` 和 `selected: [{"candidate_id":"…","pair_id":"…"}]`。`review_record_ref` 引用该轮筛选记录。候选 ID 必须在该轮，配对 ID 跨轮维持稳定。通过 `python3 -m region_augmentation feedback --out <批次目录> --round-id <轮号> --input <T4反馈.json>` 提交。工程批次要求 `simulated_t4: true`。接收契约已通过测试，真实 T4 筛选服务仍待联调。

同一份反馈可带 `replenishment`，用 `replenish` 一次提交父轮入选并生成补轮。顶层 `round_id` 指已经筛选的一轮。`replenishment.round_id` 和 `round_number` 指新一轮。`missing_count` 以目标图文对数减累计唯一入选数核对，`requested_candidate_count` 是 T4 本轮申请的候选份数。没有明确申请时取缺口，仅给出分组申请时取全批缺口与各组申请总份数的较大值。实际可分配份数受整批剩余额度约束。可按优先顺序提供 `groups`，逐组绑定 `tendency_id` 和 `tendency_version`，按需指明素材 `reference_ids`。每轮保留按倾向统计的候选数与零结果原因。批次状态的 `tendencies[].selected_pair_count` 只累计已收到反馈的唯一入选对。

```sh
python3 -m region_augmentation replenish --out "$batch_dir" --materials "$materials" \
  --t2-handoff "$dispatch_bundle" --input "$feedback_file" --method mscea --seeds 11 23 37
python3 -m examples.replay_feedback_replenishment --out /tmp/t3-feedback-replay
```

第一条命令用于已创建的正式批次，四个变量分别指向原批次目录、原素材清单、同版派发包和 T4 回执。第二条命令从头建立工程批次，使用随库的真实 CT 切片和模拟筛选反馈。[反馈格式、实片补轮与复跑](evidence/functional-stage/replenish/README.md)

```sh
python3 -m examples.replay_engineering_batch --inputs /tmp/t3-inputs --out /tmp/t3-batch
python3 -m region_augmentation status --out /tmp/t3-batch
python3 -m examples.check_counts --out /tmp/t3-fixed-counts.json
```

两轮多图多倾向批次共生成 7 份候选，含 1 份原样。模拟 T4 累计入选 4 对，最终缺口为 0。全批第三项倾向因缺少适用素材保持零结果。固定计数用例首轮 100 份入选 80 对，补轮 30 份入选 18 对，累计 130 份、98 对，最终缺 2 对且余额为 0。[批次状态和轮次入口](evidence/engineering-2026-11-24/batch/status.json) · [固定计数用例](evidence/engineering/counts.json)
