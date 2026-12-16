# T4 数据筛选、配文与交付

T4 读取 T3 的候选清单、原图、候选切片、病灶标签及该轮归档的规则。它在两幅影像上确认同一病灶，复测轴位长径和变化范围，检查其他病灶及保护区。数值及空间检查通过后，联合征象仍需有同灶独立观察。每条候选保留通过、排除、待复核或规则缺项的依据。

## 安装与公开切片试跑

使用 Linux、Python 3.11 或更新版本。在 `DatasetCurationPipeline/code` 安装依赖。同仓 T3 提供候选接口和 NPZ 约定，T2 交接读回使用同仓官方读取器和 Node.js 22.19 或更新版本。

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -r requirements.txt

t3=$(cd ../../RegionAugmentationEngine/code && pwd)
work=$(mktemp -d)
archive="$t3/evidence/msd-colon-219/comparison/manifest.json"
python3 -m dataset_curation screen --manifest "$archive" --out "$work/screen.json"
python3 -m dataset_curation curate --manifest "$archive" --out "$work/colon-219" --caption-format measurement
python3 -m dataset_curation read-delivery --bundle "$work/colon-219/delivery.zip" --out "$work/readback.json"
```

公开切片来自 Medical Segmentation Decathlon Task10 Colon，来源为 Memorial Sloan Kettering Cancer Center。示例使用 `colon_219` 中的轴位切片和配套标签，经过局部形变及同灶复测，派生切片沿用 CC BY-SA 4.0。来源、病例和变更信息保存在交付索引及来源件中。 [数据来源](https://registry.opendata.aws/msd/) · [许可](https://creativecommons.org/licenses/by-sa/4.0/)

## 接收 T2 和 T3 任务

`read-t2` 通过官方 T4 读取器校验确认与版本摘要。用途可选 `preflight`、`review` 或 `dispatch`。如调度端持有预期绑定，可用 `--expected-binding` 提供 JSON。正式运行须使用 T2 已确认且通过能力校验的 `dispatch` 包，由 T3 生成候选，T4 从候选清单读取同版归档。

```sh
python3 -m dataset_curation read-t2 \
  --t2-handoff "$t3/evidence/functional-stage/findings/inputs/t2-preflight.json" --purpose preflight
```

`screen` 输出逐候选报告。`curate` 走同一筛选入口，再生成配文、记入账本及发布。对于 T3 批次，传 `--t3-status "$batch/status.json"` 以取得这一轮的顺序、素材可用性及 T3 回执状态。状态中的批次、版本、额度与清单摘要必须匹配。各轮使用同一个 `--state` 文件。每次 `curate` 在标准输出回显该次发布的 ZIP 路径。

定性证据通过 `--observations` 输入，格式为 `t4-independent-observations-1`，顶层含 `observations` 数组。每项关联候选 ID、病灶 ID、两侧切片 SHA-256、倾向 ID、规则版本、独立观察者或已验证方法，以及证据引用。按原句用 `whole_statement`、`concepts` 和适用条件核对并列、选择、否定及可能性。没有充分证据时由报告标明待复核。 [合成观察输入](examples/fixtures.py)

有可靠原文时可通过 `caption_fragments` 附同片、同灶的逐句核验证据。T4 保留仍然准确的片段，更新已复测发生变化的事实，按交付影像范围取文。没有原文时可用已核验的影像属性配文。工程任务的 `--caption-format` 可用 `short` 或 `measurement`，后者提供结构化数值和单位。正式任务采用已确认的读片输出格式。

规则遗漏时，筛选报告记录完整倾向、当前规则版本与差异，受影响样本暂停入选。收到 T2 修订并重新确认的官方包后，可用 `--revised-rule-source` 和 `--previous-report` 对同一份 T3 候选清单复核。日志保留原生成绑定及各版复核依据。

同一病灶最大轴位长径“以毫米为单位测量”可以用两侧标注与物理尺度复测。若原文给出长径闭区间，T4 会核对原文区间和任务另行确认的要求。规则齐备后，病灶周围未标注区域的像素变化仍需独立观察。公开结肠 CT 的两版复核经 T5 入口可复跑。[T5 运行说明](../../IntegrationAndEvaluation/code/README.md)

## 补生成与读回

批次按全部生成候选累计额度，原样也消耗一份额度。累计入选按新入库的唯一图文对计算。若具备补生成条件，`feedback.json` 记录当轮入选、剩余图文缺口、可用生成额度内的份数申请及适用的分组请求。最终报告按全批入选集合统计已确认的分布要求和差额。

T3 初轮生成后，发布路径所在目录的 `feedback.json` 可直接作为同批 `replenish --input`。后续轮用同一个 T4 账本再次筛选并发布。没有补轮请求时，将本轮反馈传入 T3 `feedback` 提交最终选择。 [批次复验脚本](examples/run_acceptance.py)

发布包含 `delivery.zip` 和同内容的 `deliverable/`。`pairs.json` 指向可训练的候选切片 NPZ、文本与标注，以及原图和筛选依据。`reviews.json` 保留逐候选筛选及入选记录，`summary.json` 保存数量、分布和停止原因，`manifest.json` 给出版本绑定及文件摘要。`read-delivery` 接受移动后的 ZIP 或目录并校验所有清单文件。下游可从 `pairs.json` 的 `image_input` 取真实像素、用 `caption_path` 取配文。Python 的 `dataset_curation.delivery.read_pair(path, pair_id)` 可直接取得配对切片容器和文本。

## 工程验收

```sh
python3 -m unittest discover -s tests -v
python3 -m examples.run_acceptance --out "$(mktemp -d)"
```

- A03 先跑 `colon_219` 归档的 6 份候选，再跑 T3 已归档的五病例及多灶保护对照。用错灶和受控边界模糊检验排除，用缺少独立证据的对照检验待复核。T2 工程工作台注入一项规则遗漏，再实跑退回、修订确认与同候选重审，记录两版判定和规则绑定。
- A04 检查无原文的公开切片配文及数值单位，另用合成短句任务检查可复用原文、变化后的长径及交付范围之外的片段。
- A05 实际接通 T3 工程批次及补轮，包括零结果倾向、按已确认占比定向申请、无可用标注素材、达到目标、固定候选额度耗尽、重复发布及移动后读回。另一合成任务按 T2 确认的轮廓与边缘判据独立核对两份入选候选，核得占比 2/2。固定计数用例由 T3 按预设工程输入组生成 100 和 30 份候选，分别入选 80 和 18 对，最终缺 2 对。

完整汇总、回归输出和两种可移动样例均随模块保存。阶段验收使用公开切片、合成工程病例和 T2 工程交接包。正式任务和独立医学阅片仍依赖已确认的业务输入及具备来源的判读记录。 [验收报告](evidence/report.json) · [回归日志](evidence/test-run.txt) · [公开切片测量包](evidence/colon-219-measurement.zip) · [工程批次短句包](evidence/synthetic-short.zip)
