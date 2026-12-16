# T5 系统集成与效果验证

统一工作台把文献、需求确认、局部增广、筛选和交付放在同一页面。已在 T2 确认并完成建模的任务也可以从命令行直接运行。下列命令均从 CorpusForge 仓库根目录执行。A01 至 A06 的实测范围和待开发项见阶段文档。[执行计划](../../方案/子任务T5/T5系统集成与效果验证执行计划.docx) · [验收用例](../../方案/子任务T5/T5系统验收用例.csv)

## 统一工作台

在仓库根目录启动后打开 [CorpusForge 研究工作台](http://127.0.0.1:4315/)。如果程序运行在远程服务器，可在 SSH 或 VS Code 中将服务器端口 `4315` 转发到本机，再从浏览器打开该地址。

```sh
node IntegrationAndEvaluation/code/workbench/server.mjs
```

在同一项任务里，T1 保存论文、页码和原句，T2 将采用的倾向、参考影像、测量口径和目标数量保存为可确认的版本。T3 根据该版本和对应标注生成候选，T4 筛选、配文并按剩余额度补生成，T5 核对交付包。查看一个候选时，可以对照原片、候选图像和本次筛选理由。

公开样例使用 `colon_219` 轴位第 42 层（从 0 计）及同层病灶标注。MED03 第 3 页提供报告中的病灶大小字段，开发任务另行给出二维长径定义和目标区间。使用时先核对这两种来源，再确认本次任务的参数。[切片、标注与许可](../../RegionAugmentationEngine/code/evidence/msd-colon-219/input/source.json) · [论文与测量依据](#结肠-ct-试验的证据范围)

**首次复跑公开样例**

1. 点“新建任务”。在“论文与来源”选择 MED03，点“选用此研究病例”和“绑定论文原句”。
2. 点“去配置需求”及“载入公开案例草稿”，核对长径区间、目标 2 对和累计候选上限 6。处理增广方式的默认值，保存草稿，勾选已核对并点“确认此版本”。
3. 点“开始建模”，完成后点“去运行增广”和“启动 T3–T5”。在“筛选与配文”切换轮次，查看入选、原样排除及配文依据。
4. 到“验收与交付”点“下载交付 ZIP”或“下载验收报告 JSON”。以后从“任务记录”选回原任务，可继续查看同一批次。

本机 `4315` 的“任务记录”中已保留一项“公开联调示例 · 结肠 CT（2 对）”，确认人记为“本机工程联调”。它生成 3 份候选，按轮次入选 1、0、1 对。另在独立工作目录用浏览器从空任务复跑了同一配置，查看了两对配文、候选图和原片对照，并读回下载的 ZIP。刷新和切换任务后均能恢复原批次。[浏览器验收记录](evidence/workbench/browser-report.json) · [桌面截图](evidence/workbench/desktop-delivery.png) · [手机截图](evidence/workbench/mobile-delivery.png)

| 页面阶段 | 操作和可看到的结果 |
| --- | --- |
| T1 论文与来源 | 建立任务，选取论文原句或导入 T1 保留包，在任务中查回出处。 |
| T2 需求与建模 | 核对所用图像、倾向、目标和上限，明确确认本版配置并运行建模。 |
| T3 能力与增广 | 为这次建模选择匹配的素材，开始能力试算与生成，查看候选计数。 |
| T4 筛选与配文 | 查看每一轮的筛选结果、每份候选的图像和理由，以及入选样本的配文。 |
| T5 验收与交付 | 查看实际入选的图文对数、剩余缺口和运行报告，下载已核验的交付 ZIP。 |

统一入口默认在 `IntegrationAndEvaluation/code/workbench/runtime-data/` 保存 T2 任务库、作业记录、生成批次和交付文件。内部 T1 的上传与抽取记录保存在 `FeatureExtractorAgent/code/runtime-data/unified-workbench/`，按统一工作目录区分。以后使用相同目录和端口重新启动，可从“任务记录”找回任务。`CORPUSFORGE_WEB_DATA` 和 `CORPUSFORGE_WEB_PORT` 分别指定工作目录和监听端口，`CORPUSFORGE_PYTHON` 指定安装了 T3、T4 依赖的 Python 解释器。要接入指定的既有 T2 任务库和制品目录，可配置 `T2_DB` 和 `T2_ARTIFACT_DIR`。

已有 T1 后端时，将 `CORPUSFORGE_T1_ORIGIN` 设为其本机 HTTP 地址，可在同页访问该服务的论文和运行记录。添加其他轴位 CT 时，用 `CORPUSFORGE_MATERIAL_REGISTRY` 指向本机的 JSON 登记文件。下面是登记文件示例，`manifest` 相对于它所在的目录。材料清单按 T3 规范提供切片、标注、来源和病灶观察，并在每幅影像的 `t2_reference` 中填入 `image_ref`、`annotation_ref` 和 `cancer_type`。重启后，在 T2 选择这份素材并把实际病灶、已有观察与相应倾向关联。[T3 素材与标注要求](../../RegionAugmentationEngine/code/README.md)

```json
{
  "schema_version": "corpusforge-workbench-material-registry-1",
  "materials": [
    { "id": "study-ct", "label": "研究病例轴位 CT", "manifest": "study-ct/materials.json" }
  ]
}
```

## 运行环境

T5 命令行需要 Node.js 22.19 或更新版本以及 Python 3.11 或更新版本。T4 的依赖清单引用 T3 的 NumPy、SciPy 和 Pillow。统一入口会优先选用 `IntegrationAndEvaluation/code/workbench/runtime-data/python/bin/python`，设置 `CORPUSFORGE_PYTHON` 可指定其他解释器。运行下列命令行检查时也应先激活装有这组依赖的虚拟环境。

```sh
python3 -m pip install -r DatasetCurationPipeline/code/requirements.txt
```

统一入口调用仓库内的 T1 服务和 T2 建模器。首次安装时，按 T1 说明准备 Node 依赖和 PDF 解析环境。接入论文全文自动抽取还需在 T1 配置可用的模型服务。已登记论文的原文摘录和公开 CT 示例可在本地完成。[T1 运行说明](../../FeatureExtractorAgent/code/README.md) · [公开示例依赖安装步骤](examples/README.md#运行)

完整的结肠 CT 复跑还会调用 T2 的 TrueOpt 建模工作区。新环境可用其锁文件安装 `typebox@1.3.27`，已有 T2 工作台可复用其依赖。[T2 安装说明](../../ConstraintModelingAgent/code/README.md)

```sh
npm ci --prefix ConstraintModelingAgent/code/trueopt --workspaces=false --ignore-scripts
```

## 运行一个已确认的任务

在 T2 工作台核对影像、目标病灶、倾向来源、读片输出格式、目标对数和累计候选上限，确认该版配置并运行建模。从工作台取得任务号和运行号。`--materials` 指向 T3 素材清单，清单引用的原片、标注及物理尺度须与该任务相符。`--out` 指向本次任务的持久工作目录。[T2 工作台](../../ConstraintModelingAgent/code/README.md) · [T3 素材说明](../../RegionAugmentationEngine/code/README.md)

```sh
python3 IntegrationAndEvaluation/code/run_task.py \
  --t2-url http://127.0.0.1:4312 --task-id "$task_id" --run-id "$run_id" \
  --materials "$materials" --out "$task_dir"
```

入口取得 T2 复查包，在实际素材上运行 T3 能力试算，向同次 T2 运行回传试算报告。T2 允许派发后，T3 生成候选，T4 独立复测、配文、统计入选及缺口。T5 核对交付包里的候选、筛选记录、像素、标注和配文。各轮共用该任务已确认的候选上限。重试请使用同一组参数和原工作目录。

任务目录中的 `run-report.json` 给出当前状态、确认与规则版本、能力回执，以及已产生的批次记录和交付文件位置。能力试算的候选仅用于核验方法适用范围。合格图文对数取自该任务最终交付包中通过独立程序筛选、实际入选且内容唯一的记录。用于读片的候选切片和配文分别由包内 `pairs.json` 的 `image_input` 和 `caption_path` 指定。

T2 为同一任务已确认的配置修订持久登记生成批次。重复建模、换工作目录或批号时，可用登记记录找回原输出。`--first-count` 控制首轮申请量，后续各轮按 T4 的入选缺口和剩余候选额度申请。`--budget` 是每次搜索的求值次数。配文格式取自已确认配置，示例使用 `measurement`。

若 T4 退回规则差异，可在 T2 的“退回与复核”中检查原句、候选和差异，填写处理说明，确认修订后重新建模。再对原命令追加 `--review-run-id "$revised_run_id"`，保留原来的 `--run-id` 和 `--out`。T5 用原候选和新版规则复核，并将逐候选结果登记回 T2。需要独立观察的候选会留在待复核状态，批次记录可定位原筛选报告及 T4 的观察输入。

单独采用操作者来源的实测任务中，修订 3 只保留了任务的 79.8–81.3 毫米要求。T4 发现来源中还有 79.0–81.0 毫米的区间，T2 受理后生成草稿 4。操作者补回原区间并确认修订 5。T4 在同一候选上复测为 80.593 毫米，两个区间均符合，邻近结构的独立复核仍有待完成。重复运行返回同一复核回执。[规则退回、复核与重试证据](evidence/task-integration/rule-recheck.json)

### 结肠 CT 试验的证据范围

MED03 是一篇结肠癌 CT 结构化报告论文。本次从已登记的 PDF 第 3 页选取报告字段的原文，T1 核对文档指纹、文字版本和片段位置，T2 把这条摘录纳入确认版本的背景资料。轴位单片上怎样计算最大长径、目标毫米区间、目标对数和候选上限分别由本机开发任务给定。入选样本可以沿其倾向找到数值要求的提供方，也可沿同一确认版本找到论文出处。[MED03 原文](../../FeatureExtractorAgent/code/evaluation/corpus/development-candidates/MED03.pdf) · [影像与病灶标注](../../RegionAugmentationEngine/code/evidence/msd-colon-219/input/source.json)

四个独立开发任务使用同一张 `colon_219` 轴位切片和原有标注。两个交付任务采用从原标注确定的控制点与 3×3 像素插值窗，确认的长径区间为 79.30–79.32 毫米。每次计时从该任务发出 T1 原文摘录请求起算，到逐对读回 ZIP 并核对来源和变化像素结束。依赖安装、公开数据下载和探索参数在计时前完成。开发脚本操作本机确认，使用单个任务、单个数值计算线程。

| 本机配置 | T3 生成候选 | T4 入选图文对 | 轮数 | 从 T1 到读回 | 合格图文对/秒 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 插值窗，目标 1 对，候选上限 4 | 1 | 1 | 1 | 9.00 秒 | 0.111 |
| 同一插值窗，目标 2 对，候选上限 6 | 3 | 2 | 3 | 11.81 秒 | 0.169 |

两对任务中，首轮入选 1 对，第一轮补生成得到原样候选并排除，第二轮补生成再入选 1 对。最终两份候选分别改变 5,307 和 5,226 个像素，原、新病灶掩码联合区域之外均为零。开放编辑区的任务有 1 份候选，因邻近未标注结构中有 2,335 个像素变化而待复核。另将允许区域严格限于原病灶标注时，T3 未找到有变化的提案，T2 停在能力试算，正式批次候选数为零。[四档实测与证据清单](evidence/task-integration/development-report.json) · [四档复跑说明](examples/README.md)

可独立复核已归档的两个包。该命令逐包检查实际图文对、候选记录和任务计数。[单对交付包](evidence/task-integration/bounded-one-delivery.zip) · [补轮交付包](evidence/task-integration/bounded-replenish-delivery.zip)

```sh
python3 IntegrationAndEvaluation/code/check_delivery.py \
  --bundle IntegrationAndEvaluation/code/evidence/task-integration/bounded-one-delivery.zip \
  --bundle IntegrationAndEvaluation/code/evidence/task-integration/bounded-replenish-delivery.zip
```

## T1 证据导入与 T2 同版预检

```sh
node IntegrationAndEvaluation/code/check_handoffs.mjs --out /tmp/t5-handoffs.json
```

该命令在临时数据库中创建两个 T2 任务，通过本机 HTTP 接口分别导入 T1 的单篇和批量保留包，读回保存的修订。默认输入是公开开发论文的历史重导包。检查覆盖论文归属、原句与上下文位置、主目标和背景的区别，以及批内零保留论文的原因。输入包的 SHA-256 对应 T2 的重导记录。[公开开发包来源](../../ConstraintModelingAgent/code/fixtures/evidence/development-reexport-verification.json)

同一次检查还会将 T2 的同一个工程预检包交给 T3、T4 读取，核对确认事件、证据、模型与规则版本，并检查正式派发对预检包的处理。报告分别记录文献导入任务与工程规则任务的身份。可用 `--single`、`--batch` 和 `--handoff` 替换输入，用 `--expected-binding` 指定预期版本字段的 JSON 文件。[分段复跑结果](evidence/handoffs.json)

## 带标注结肠 CT 的候选追溯

```sh
python3 IntegrationAndEvaluation/code/check_colon_trace.py --out /tmp/t5-colon-trace.json
```

首例采用 Medical Segmentation Decathlon 的 Task10_Colon 病例 `colon_219`、轴位第 42 层（从 0 计）及原有目标标注。命令复用 T2 的审核包与 T3 的求解、读回入口，分别记录审核试算和工程批次。每份候选关联原片、病灶、标注、完整倾向、版本和复算结果。补生成、零结果和原样计数的工程对照另列。原始影像来源和衍生切片说明随 T3 归档。[数据与标注出处](../../RegionAugmentationEngine/code/evidence/msd-colon-219/input/source.json) · [实片分段证据](evidence/colon-trace.json)

用 `--manifest` 可单独复核已有工程候选清单。更换同类输入时，可同时指定 `--materials`、`--rules`、`--reference-id`、`--lesion-id` 和 `--tendency-id`。

## T4 图文交付与跨轮计数

联调时可保留一次 T3 生成的批次，直接交给 T4。两份报告中的批次、原始候选清单 SHA-256 和候选编号应逐一相同。清单含本次运行用时，独立生成同一配置会产生新的清单摘要。

```sh
t5_run_dir=$(mktemp -d)
python3 IntegrationAndEvaluation/code/check_colon_trace.py \
  --batch-out "$t5_run_dir/colon" --out "$t5_run_dir/colon-trace.json"
python3 IntegrationAndEvaluation/code/check_delivery.py --demo \
  --colon-batch "$t5_run_dir/colon" > "$t5_run_dir/delivery.json"
```

交付检查把该 CT 工程批次和另一项合成计数任务送入 T4 筛选、配文与导出，然后分别核对交付目录与 ZIP。以包内 T3 候选清单为起点，核对每份候选的任务、病灶、倾向、T4 筛选决定与配文依据，并按倾向复算候选及入选数。单用 `--demo` 会在临时目录内重建两项工程任务。可重复传入 `--bundle 路径` 检查已有 T4 目录或 ZIP。输出保留各任务自己的配置与计数。[双任务交付检查](evidence/delivery.json)

本次结肠 CT 工程任务生成 3 份候选，3 份通过 T4 工程筛选，按目标数入选 1 对。归档 ZIP 内的 T3 原始清单与本次生成的清单逐字节相同，可以直接复核。结肠 CT 报告中 `retained_batch` 的目录、状态和账本路径记录当次运行的位置，再次执行 `--batch-out` 会在指定目录生成新的一份。[结肠 CT 工程交付包](evidence/colon-219-delivery.zip)

```sh
python3 IntegrationAndEvaluation/code/check_delivery.py --bundle IntegrationAndEvaluation/code/evidence/colon-219-delivery.zip
```

固定数量用例使用 T3、T4 的工程入口实际运行两轮。首轮生成 100 份，入选 80 对。补轮生成 30 份，新增 18 对。32 份原样候选消耗生成额度，均经 T4 排除。最终 ZIP 与 T3 账本一致，交付 98 对、缺 2 对、剩余额度 0。复验命令和来源摘要见记录。[A05 固定计数证据](evidence/a05-counts.json)

## 患者分组与原图关联

```sh
python3 IntegrationAndEvaluation/code/patient_split.py IntegrationAndEvaluation/code/fixtures/patient-split-example.json
python3 IntegrationAndEvaluation/code/patient_split.py IntegrationAndEvaluation/code/fixtures/patient-split-example.json \
  --augmented IntegrationAndEvaluation/code/fixtures/patient-split-augmentations.json \
  --expected-original-split-sha256 ccbb0c66a1af67e0d9e9f98e2a6abf25b71ad14517707296f69d56dfaa682d1b
```

这两条命令使用虚构的患者和图像编号。原始研究清单的 `assignments` 按去标识化患者指定 `train`、`validation` 或 `test`，`originals` 把每张原图关联到患者。验证组可选。增广清单用 `source_image_id` 指向实际使用的训练组原图。工具输出每组患者、原图、衍生图的归属和计数。

实际对照使用原始组输出的 `original_split_sha256` 作为第二组的预期摘要，以便发现更换患者、切片或分组的情况。病例授权、去标识化及同一患者标识的一致性由研究数据提供方确认。实际读片任务、模型、训练设置与主指标确定后，才可运行正式基线。[患者分组工程检查](evidence/patient-split.json)

## 回归检查

```sh
node --test IntegrationAndEvaluation/code/tests/*.test.mjs
python3 -m unittest discover -s IntegrationAndEvaluation/code/tests -v
```

统一工作台增加 3 项 Node.js 集成测试，覆盖文献与素材接入、复用任务、核验下载及同端口重启。原有的 6 项交接测试和 46 项 Python 测试也已复跑通过。可用下面的命令单独验证已确认任务的执行入口，会新建隔离的本机任务和临时数据库。[工作台接入测试](tests/workbench-intake.test.mjs) · [作业及交付测试](tests/workflow-workbench.test.mjs) · [先前的 CLI 回归记录](evidence/task-integration/regression.txt)

```sh
python3 -B -m unittest IntegrationAndEvaluation.code.tests.test_run_task.RunTaskLiveTest -v
```

### 浏览器复验

在独立数据目录启动第二个工作台，再从另一终端激活同一 Python 环境并运行浏览器测试。脚本使用 `playwright-core` 和 Chromium。可将 `CORPUSFORGE_PLAYWRIGHT_PREFIX` 指向装有 Playwright 的 npm 项目。测试实际创建任务、操作表单、下载并校验归档。第二个命令在指定输出目录保存报告及桌面、手机截图。[浏览器验收脚本](tests/workbench-browser.mjs)

```sh
CORPUSFORGE_WEB_PORT=4325 CORPUSFORGE_WEB_DATA="$(mktemp -d)" node IntegrationAndEvaluation/code/workbench/server.mjs
```

```sh
node IntegrationAndEvaluation/code/tests/workbench-browser.mjs http://127.0.0.1:4325 /tmp/corpusforge-workbench-browser
```
