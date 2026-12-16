# 公开标注结肠 CT 贯通复跑

本例以 Medical Segmentation Decathlon `Task10_Colon` 的 `colon_219` 第 42 个零基轴位层及同层肿瘤标注为输入。两个交付配置使用探索后固定的同一个 3×3 插值窗口与算法设置，各自建立任务、请求文献摘录、确认配置并重新实测能力。所用公开切片及其派生数据沿用 CC BY-SA 4.0。[MSD 数据目录](https://registry.opendata.aws/msd/)

MED03 提供结肠癌分期 CT 报告的病灶大小字段。T1 按选定原文片段核验 PDF 与解析结果的指纹，在物理第 3 页、印刷第 23 页定位原文。历史解析文本经本机字形审计，另以 pypdf 核对 PDF 页面。正文摘录随 T2 确认版本作为文献背景，保留原文、页码、坐标和指纹。开发操作者另行录入二维轴位掩码的最大长径定义、毫米区间、交付目标和候选上限。出版方附录另列纵向径与壁厚。[MED03 出版页与附录](https://link.springer.com/article/10.1007/s11547-021-01418-9)

## 运行

使用 Node.js 24.22.2 和 Python 3.12。依赖按各模块现有清单安装。在仓库根目录运行下列命令。

```bash
npm ci --prefix FeatureExtractorAgent/code --ignore-scripts
npm ci --prefix ConstraintModelingAgent/code
python3 -m venv FeatureExtractorAgent/code/.venv
FeatureExtractorAgent/code/.venv/bin/python -m pip install -r FeatureExtractorAgent/code/services/pdf-parser/requirements.txt
colon_example_env=$(mktemp -d)
python3 -m venv "$colon_example_env"
"$colon_example_env/bin/python" -m pip install -r RegionAugmentationEngine/code/requirements.txt
node --import ./FeatureExtractorAgent/code/node_modules/tsx/dist/loader.mjs \
  IntegrationAndEvaluation/code/examples/run_colon_development.mjs \
  --python "$colon_example_env/bin/python" --out "$colon_example_env/output"
```

默认依次运行以下四档，可用 `--case` 选择一档或重复提供多档。`--out` 指定新的本地输出目录。T1 与 T2 使用临时 SQLite，并通过回环 HTTP 运行现有服务入口。T2 确认署名为“本机开发验收操作者”，建模采用离线确定性模式。

| 配置 | 编辑区域 | 目标与累计候选上限 | 实际检验 |
| --- | --- | --- | --- |
| `open` | 原始切片与默认局部窗口 | 2 对／2 份 | 能力通过并派发，邻域像素变动触发 T4 独立人工复核 |
| `lesion_only` | 原标注范围 | 1 对／2 份 | 只有原样提案，T2 能力覆盖不足 |
| `bounded_one` | 原标注与固定插值窗口 | 1 对／4 份 | 首轮达标 |
| `bounded_replenish` | 原标注与固定插值窗口 | 2 对／6 份 | 补轮累计达标，一份原样候选消耗额度 |

派生容器只添加 `allowed_mask`。窗口围绕源轮廓的控制点 `(247, 86)`，并验证可编辑区按 3×3 内缩后仍在病灶内。读回 ZIP 时复查原始 CT、标注和间距数组的字节指纹，核验选出的候选确有变化、病灶联合区域外变化为零。同一 ZIP 中的 T2 派发原包可按候选倾向编号回查操作者测量要求和 T1 摘录，并与 T5 本机接收的派发字节比对。

`development-report.json` 记录各配置的时长、能力报告回执、累计候选与逐轮新入选量。从各任务的 T1 请求开始计时，直到逐样本复核 ZIP 或确认无法继续。报告另记从已确认 T2 运行到验证交付的时长。依赖安装、服务启动、素材首次下载、出版方查询和参数探索单列于计时范围外。本例未进行临床人工读片、医学质量审批或独立训练。

## 文献摘录接口

已登记来源提供可用的文献引用元数据后，T1 `POST /api/workbench/papers/{paperId}/source-excerpts` 接受 `text_version`、`physical_page` 和 `fragments`。每个片段由 `block_id`、`exact_quote` 与重复文字时的 `occurrence` 定位。T1 返回字节可复核的摘录和选取范围，证据覆盖仅限所指片段。它保留原始位置及行框，并标注全文召回、模型抽取和医学批准状态。

在单独部署的 T2 中，把 `T2_SOURCE_EXCERPT_ORIGIN` 配置为可信 T1 的 HTTP 回环源地址。T2 `POST /api/tasks/{taskId}/imports/source-excerpts` 接受任务 `revision`、`documentId`、T1 使用的 `selection` 和原响应字节的 `excerptSha256`。T2 在已配置的 T1 源重新获取并验证同一选取的字节和位置，保存为医学未确认的文献背景。开发量测口径、阈值与数量通过已有用户需求和确认接口录入。

本次实测留档见 [`../evidence/task-integration/`](../evidence/task-integration/)。可用 `IntegrationAndEvaluation/code/check_delivery.py` 独立读回交付 ZIP，并用本目录 `colon_development.py delivery <ZIP> <派发包> <MED03摘录> <素材来源JSON>` 逐对复核文献、量测与像素链路。
