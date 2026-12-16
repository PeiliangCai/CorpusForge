# CIFAR-10 分类目标小试

2026-11-24 在 CIFAR-10 官方留出 `test_batch.bin` 上验证 MSCEA 和 MHOA 的分类论文目标。以零基索引 0 的官方标签确定类，从整个批次按原顺序取该类前五张图，得到猫类（标签 3）的记录 0、8、46、53、61。两法使用相同的五张 `32×32×3` 原生 RGB `uint8` 图。这是单类五图的候选生成与目标复算实验。分类器准确率仅供核对原图预处理。 [完整逐图、逐组运行记录](cifar10-paper.json) · [公式与方法差异](../../../../research/论文方法实现对照.md)

## 原图推理和 MSCEA

按权重作者的训练配置，以 `(0.4914, 0.4822, 0.4465)` 为 RGB 均值、`(0.2023, 0.1994, 0.2010)` 为标准差，对 `/255` 后的张量标准化。CPU 上实际推理官方全留出集 10,000 张，Top-1 正确 9,260 张（92.60%），Top-5 正确 9,981 张（99.81%）。两项与权重仓库发布的 ResNet20 读数一致。 [作者训练配置](https://github.com/chenyaofo/image-classification-codebase/blob/610e6523ab462351700aaf629e6c739a9a30e903/conf/cifar10.conf) · [权重作者的训练日志](https://cdn.jsdelivr.net/gh/chenyaofo/pytorch-cifar-models@logs/logs/cifar10/resnet20/default.log) · [权重仓库](https://github.com/chenyaofo/pytorch-cifar-models)

用预训练 ResNet20 代替 TEVC 主实验的 GoogLeNet。末层全连接的 64 维输入作为特征，从实际分类 logits 算出原标签的 softmax 概率。Canny 阈值为 50/150，使用各源图的全部 Canny 边缘和整图仿射 MLS。每张图群体 30、预算 300 次、`α=0.07`，种子为 `20261124 + 零基记录索引`。重复推理入选图，直接对五条同类特征加候选行后逐列用 `ddof=0` 算方差，再逐列累加。严格检查候选原类别概率 `≥` 源图同类别概率。 [MSCEA 主文](https://doi.org/10.1109/TEVC.2026.3706679)

| 留出索引 | 原图类别概率（猫） | 原图预测 | 终代可行输出 | 有像素变化且预测为猫 |
| ---: | ---: | --- | --- | ---: |
| 0 | 0.9999999971 | 猫 | 1 张恒等 | 0 |
| 8 | 0.9998520882 | 猫 | 3 张形变 | 3 |
| 46 | 0.9700074235 | 猫 | 1 张形变 | 1 |
| 53 | 0.9989141268 | 猫 | 2 张形变 | 2 |
| 61 | 0.0202060198 | 狗 | 3 张形变 | 0 |

五张原图共做 1,500 次搜索评价。10 张返回影像都通过原类概率约束与方差复算。9 张形变影像各改变 987–1,022 个 RGB 像素，8 张的目标高于各自恒等提案，1 张低于恒等提案。另有索引 0 的恒等结果。以三通道平均绝对像素值变化小于 1 灰阶定义近恒等，本次为 0 张。索引 61 原图已被误分类为狗，三张形变均来自该源，原类概率分别为 0.02025572、0.12808797、0.02689538，仍分别被预测为蛙、蛙、鹿。该概率约束允许原类概率增加后仍低于其他类别。 [入选影像概率、目标与变形摘要](cifar10-paper.json)

## MHOA 组目标

每图从自身的 Canny 边缘随机选至多 16 点，阈值为 75/225。每点取 100 个方邻域整数位置，独立抽取三个不同索引，差分因子 0.5，向零截断差值，裁剪到每坐标距原点至多 2 像素及原图网格内。逐图执行同一整图仿射 MLS，再为每张变形影像计算灰度与补零四邻均值的二维熵。每次须完成整个五图组才打分。种子 `20261124` 生成 20 组，全部完成，共 100 次逐图渲染，保留损失最小的三组。 [MHOA 主文](https://doi.org/10.1109/TPAMI.2026.3657249) · [本地算法归档](../../../third_party/MHOA/实验整合-2024-0315-公开版.zip)

独立复算以灰度、邻域均值构成的整数对直接计频，然后计算两组各自的总体均值和方差。原组熵均值为 9.71730916 位，方差为 0.01136354。`Δ=0.1` 对应目标方差 0.01249989。归档对照按 65535 槽分箱并在原组和形变组合并集合上计算矩，保留组按 TPAMI 公式（6）–（9）的增强组自身统计排序。

| 试验序号 | 变形组均值 | 变形组方差 | 论文组损失（复算） | 归档合并组损失 |
| ---: | ---: | ---: | ---: | ---: |
| 5 | 9.65363462 | 0.00941214 | 0.06676230 | 0.03293571 |
| 18 | 9.65518851 | 0.00783531 | 0.06678522 | 0.03299605 |
| 16 | 9.65569805 | 0.00423380 | 0.06987721 | 0.03455780 |

入选组的 15 张影像均有像素变化。三组的方差均低于目标。原图恒等参考损失为 0.00113635，优于当前 20 个形变组。本次验证了真实图像的独立形变、组目标计算和排序。TPAMI 分类实验使用了 Mini-ImageNet、CUB-200 和 CIFAR-FS，本次选用现成的 CIFAR-10 同类留出组。增广后重新训练及准确率收益没有测量。 [全部 20 次组损失及保留成员](cifar10-paper.json)

## 独立复跑

输入 SHA-256 验证通过后连续启动了两个独立 Python 进程，每次从原始公开文件完成全部推理、搜索和复算。两个 JSON 逐字节一致，SHA-256 均为 `a4e9d874e204e2a93d1517e63e4aaf4411bd3f22ae32be7bab68d3b5d38b2813`。同一运行中独立复算的差异在 `1.8×10⁻¹⁵` 以内。报告保留输入和实现 SHA-256、源/候选像素和控制点 SHA-256、原类概率及复算结果。

| 输入 | SHA-256 |
| --- | --- |
| `cifar-10-binary.tar.gz` | `c4a38c50a1bc5f3a1c5537f2155ab9d68f9f25eb1ed8d9ddda3db29a59bca1dd` |
| `cifar10_resnet20-4118986f.pt` | `4118986f0df73003d572b0e397f0ac7b3f60af1f31aff3d2da164536e36f6ec8` |
| `resnet.py`，上游提交 `786c16252c0fc58ee9adac063f8337cc4a7a497a` | `885b8fd2ccfb8ee27c02d3a382e2951622fdcbc2af2bbca375aaf71d40f5f246` |

数据发布页给出的二进制归档 MD5 为 `c32a1d4ab5d03f1284b67883e8d87530`。本次实跑使用 Python 3.12.3、NumPy 2.5.5、SciPy 1.18.1、`opencv-python-headless` 4.14.0.94、PyTorch 2.8.0+cpu。 [CIFAR-10 数据发布与文件格式](https://www.cs.toronto.edu/~kriz/cifar.html) · [Krizhevsky 2009 数据技术报告](https://cave.cs.toronto.edu/kriz/learning-features-2009-TR.pdf) · [固定版本模型源文件](https://raw.githubusercontent.com/chenyaofo/pytorch-cifar-models/786c16252c0fc58ee9adac063f8337cc4a7a497a/pytorch_cifar_models/resnet.py)

在 `RegionAugmentationEngine/code/` 中运行。 [可复现脚本](../../../examples/run_paper_classification.py)

```bash
python3 -m venv /tmp/corpusforge-paper-venv
source /tmp/corpusforge-paper-venv/bin/activate
python -m pip install numpy==2.5.5 scipy==1.18.1 opencv-python-headless==4.14.0.94
python -m pip install --index-url https://download.pytorch.org/whl/cpu torch==2.8.0

paper_assets=$(mktemp -d)
curl -fL https://cave.cs.toronto.edu/kriz/cifar-10-binary.tar.gz -o "$paper_assets/cifar-10-binary.tar.gz"
curl -fL https://raw.githubusercontent.com/chenyaofo/pytorch-cifar-models/786c16252c0fc58ee9adac063f8337cc4a7a497a/pytorch_cifar_models/resnet.py -o "$paper_assets/upstream_resnet.py"
curl -fL https://github.com/chenyaofo/pytorch-cifar-models/releases/download/resnet/cifar10_resnet20-4118986f.pt -o "$paper_assets/cifar10_resnet20-4118986f.pt"

for run in 1 2
do
  OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 python -m examples.run_paper_classification \
    --cifar-archive "$paper_assets/cifar-10-binary.tar.gz" \
    --model-code "$paper_assets/upstream_resnet.py" \
    --model-weights "$paper_assets/cifar10_resnet20-4118986f.pt" \
    --output "$paper_assets/cifar10-paper-run-$run.json"
done
cmp "$paper_assets/cifar10-paper-run-1.json" "$paper_assets/cifar10-paper-run-2.json"
sha256sum "$paper_assets"/cifar10-paper-run-*.json
```

在以上环境运行 `python -m unittest discover -s tests -p 'test_search.py' -v` 和 `python -m unittest discover -s tests -p 'test_paper*.py' -v`，原搜索与论文测试 15 项、新增论文组入口测试 2 项均通过。 [论文组入口测试](../../../tests/test_paper_classification.py)
