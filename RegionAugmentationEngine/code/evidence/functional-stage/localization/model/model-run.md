# MSD 结肠 CT 定位模型

自训练模型从单个完整轴位 CT 层的 HU 和行列间距生成原网格上的二维实例掩膜。输入使用两个固定 HU 窗和全视野重采样，轻量二维 U-Net 包含三层下采样及跳接。CPU 推理使用 NumPy 和 SciPy。权重为 117 KiB 的 NPZ，SHA-256 为 `d871b93eedc32a705f9b16f738ab70175e1d9908d37e93718052cfdded44677f`。PyTorch 与 NumPy 在同一个开发层的最大 logit 绝对差为 `6.68e-6`。[模型清单](model.json) · [训练日志摘要](training.json)

拟合使用 MSD 清单索引 0–5、9–11 的九个病例，开发选择使用索引 12–14 的三例。固定种子 241124。在开发组上按病例均值体积 Dice 排序的结果为第 1200 步、概率阈值 0.35，开发宏 Dice 为 0.01990。独立评估使用同一数据集索引 6–8 的三例 `colon_051`、`colon_032`、`colon_143`，分别纳入 51、102、102 个原采集轴位层。早期工程例及开发筛参病例均与评估病例集合无交集。[训练协议](../training-protocol.json) · [MSD 数据来源](https://registry.opendata.aws/msd/) · [数据集论文](https://doi.org/10.1038/s41467-022-30695-9)

官方 nnU-Net v1 结肠发布包有四种配置及各自的五折检查点。按官方默认算法可推定三例所在的折，发布元数据缺少可核对的实际训练与验证病例名单。实际发布的 2D 计划内有该公开清单全部 126 例的标注前景强度统计，含三例留出病例。此次独立评估使用上面的自训练模型。[官方模型核查](../sources/official-nnunet-review.json) · [nnU-Net 发布记录](https://zenodo.org/records/4003545)

预测冻结于 2026-11-24 03:17:46 UTC。255 个模型调用均产生可读工件，其中 104 层有预测实例、151 层为空。留出参考目录在预测退出且封存文件复核时尚未建立。`strace` 记录了全部 255 个 CT 输入及模型权重路径，参考和开发源文件访问数为 0。待预测文件绑定经 SHA-256 逐层复核后，再提取三例留出病例标注。评估参考的每层网格都与冻结 CT 对齐。[盲推理记录](../sources/ct-only-freeze.json) · [文件访问轨迹](../sources/prediction-file-access.log.gz) · [逐层评估](../evaluation.json)

## 复现

从 `RegionAugmentationEngine/code` 运行下列命令。提取依赖 nibabel，数据获取按固定 S3 对象版本、tar 头、字节范围和 SHA-256 校验。可向缓存目录放入索引中同名原始成员，并去掉 `--fetch` 以离线运行。`--out` 使用新的预测输出目录。[训练源成员](../sources/development-members.json) · [纯 CT 源成员](../sources/ct-only-members.json) · [后验参考源成员](../sources/reference-members.json)

已从核实的 NIfTI 缓存重新导出 CT 输入并运行冻结模型。重放的 CT 清单、255 条推理绑定及对应掩膜文件均与原运行一致。[重放证据](../sources/replay.json)

```bash
work=$(mktemp -d /tmp/t3-colon-localization.XXXXXX)
evidence=evidence/functional-stage/localization
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1

python3 -m examples.prepare_msd_colon_localization ct-only \
  --cache-dir "$work/ct-source" --output-dir "$work/ct-inputs" --fetch

python3 -m examples.run_localization_study predict \
  --inputs "$work/ct-inputs/inputs.json" --model "$evidence/model/model.json" \
  --protocol "$evidence/protocol.json" --out "$work/predictions"

python3 -m examples.prepare_msd_colon_localization references \
  --cache-dir "$work/references-source" --output-dir "$work/references" \
  --ct-inputs "$work/ct-inputs/inputs.json" \
  --predictions "$work/predictions/predictions.json" --fetch
```

单层离线复核可使用随仓库保存的三个病例的中位轴位层。样本按 CT 层数的整数下取整一半固定，影像、封存预测和后验参考分目录存放。导出的二维派生数据沿用 CC BY-SA 4.0。[切片示例及指纹](../sources/examples/examples.json)

```bash
python3 -m examples.predict_msd_colon_locator \
  --input "$evidence/sources/examples/ct-only/colon_051-axial-0025.npz" \
  --weights "$evidence/model/colon-locator-weights.npz" \
  --output "$work/colon_051-axial-0025-prediction.npz"
```

从头拟合另需 PyTorch CPU 2.8.0，使用 `training.json` 记录的 Python、NumPy、SciPy 和 nibabel 版本。以下命令将独立输出一份模型，以便校验记录的训练和加载接口。评估复现可直接读取库中冻结权重。

```bash
python3 -m examples.prepare_msd_colon_localization development \
  --cache-dir "$work/development-source" --fetch

OMP_NUM_THREADS=3 python3 -m examples.train_msd_colon_locator \
  --cache-dir "$work/development-source" --output-dir "$work/refitted-model"
```
