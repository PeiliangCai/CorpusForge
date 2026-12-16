# T2 需求确认工作台

T2 接收自然语言读片需求、可追溯的增广倾向和参考影像定位。工作台保存每次配置修订及其确认事件，运行后可导出供 T3、T4 读取的同一份数学模型和核验规则。工程示例、真实任务与运行目的随快照留档。

## 启动与复验

在 `ConstraintModelingAgent/code/` 使用 Node.js 22.19 或更新版本及 Python 3。Python 使用标准库读取仓库中锁定的 TrueOpt ZIP。

```bash
npm ci
npm start
```

在本机打开 `http://127.0.0.1:4312`。`npm start` 先将 Pi Web 前端静态导出至 `apps/pi-web/out/`，再由同一个本机 HTTP 服务提供首页、静态资源和 `/api/tasks`。可用 `npm run build` 单独构建前端。导出目录是构建产物，使用源文件和根 `package-lock.json` 重建。

数据和不可变运行记录默认保存在 `runtime-data/t2-workbench.sqlite`，TrueOpt 制品保存在同目录下的 `artifacts/`。`T2_DB` 可另选数据库路径，`T2_ARTIFACT_DIR` 可另选制品目录，`T2_PORT` 可选择端口。`T2_HOST` 支持本机 IPv4 或 IPv6 地址。

```bash
npm test
npm run test:workbench
```

工程验收已留存交接包、运行与读回记录及复跑入口。[实际交接包](acceptance/a02-engineering/handoff.json) · [运行和读回记录](acceptance/a02-engineering/report.json) · [复跑脚本](acceptance/a02-engineering/verify.mjs)

Pi Web 前端回归涵盖桌面和手机工作台、标签操作、详情浮层和键盘交互。[界面验收与截图](acceptance/workbench-ui/report.json)

公开 T1 单篇及批量保留包的重导过程和 TrueOpt 接口取舍已有记录。[公开资料重导](fixtures/evidence/development-reexport-verification.json) · [TrueOpt 复用评估](../research/TrueOpt原型与复用评估.md)

使用配置的 Pi 提供方时，启动进程可读取 `T2_PI_BASE_URL`（OpenAI 兼容接口，通常以 `/v1` 结尾）、`T2_PI_MODEL` 和 `T2_PI_API_KEY`。`T2_PI_TIMEOUT_MS` 可配置请求超时。工程示例可用本地解析和手工编辑完成预检。

## Pi Web 前端维护

正式前端在 `apps/pi-web/`，采用 T1 的 Pi Web 0.15.0 工作台结构和 Next.js App Router、React、TypeScript。T2 使用 Next.js 16.4.6 同支线补丁。`app/` 提供页面入口，`components/` 与 `hooks/` 维护通用交互，`t2/modeling/` 负责业务编辑。Pi Web 代码和图标按 MIT 许可复用，CJK 字体保留其 OFL 许可。[T1 工作台源文件](../../FeatureExtractorAgent/code/apps/pi-web/) · [Pi Web 上游快照](../../FeatureExtractorAgent/code/third_party/pi-web/UPSTREAM.json) · [MIT](apps/pi-web/LICENSE) · [OFL](apps/pi-web/assets/fonts/OFL.txt)

- 品牌顶栏提供简体中文、繁体中文、英语、刷新和主题。首次访问按浏览器语言选择，之后使用已保存的界面偏好。任务侧栏桌面可收起或拖动调整宽度，手机从窄任务栏打开覆盖式抽屉。创建任务和任务与历史使用独立的工作区标签，已打开任务提供需求配置、来源与参考、模型与交接、退回与复核、配置与运行历史。标签可关闭、重开及拖动排序。
- 任务切换和创建前保存当前可编辑草稿。切换工作区标签、查看浮层及同修订刷新保留尚未提交的表单内容。历史修订在独立上下文只读显示，刷新保持当前修订定位。
- 新增“展开”“详情”“更多”等入口时，在浮层、抽屉或对话框显示额外内容，限定容器高度并在内部滚动。桌面和手机均保持主页面及相邻区块的尺寸和位置稳定，支持键盘操作、Esc、点击外部关闭及焦点返回入口。需要跳转到其他内容时先关闭浮层。

## 录入、确认与建模

1. 在 **创建任务** 页填写可选任务名称与自然语言读片需求，再选择 **新建真实任务**，或直接选择 **载入工程示例**。工程示例附一条合成倾向和合成影像引用。真实任务继续由使用者补齐来源和素材定位。
2. 填写自然语言需求、读片输入与输出、目标架构、交付数量和累计候选上限。可从需求起草指标并逐项编辑。再次起草会更新尚未手改的建议值。遇到手工值与新建议不同，可选择采用或保留。
3. 添加带出处的医生或用户描述，或者上传 T1 单篇或批量保留包。原文、出处、语境、图像配对状态及背景可查看。可以逐条选择本版采用的倾向。病例位置可机械确认时会显示建议改写，使用者可在原文旁勾选采用。
4. 记录参考图、标注、同一病灶、模态、影像范围、像素间距、适用倾向和可选原图描述。已有参考 NPZ 时可填写其 SHA-256。为定量范围、保留或强化征象、整批占比分别配置可核验的口径。
5. 在 **默认值确认** 逐项处理建议值。明确勾选认可本版配置并执行确认。系统记录本机操作或可选署名。该确认绑定需求、倾向和默认值决定，证据的医学状态继续以其来源范围为准。
6. 选择 **运行工程预检** 或 **运行正式建模**。模型校验与方法能力状态在运行结果分别显示。已有运行保持其确认快照。停止后可用当前已确认修订明确重启。

工程预检和历史复查包均可下载。生成派发要求当前真实确认版、有效模型及经过 T3 试算核验的覆盖范围。

录入征象时可查阅共用判据、CT/MRI 分支及各项标定状态。[影像征象判据目录](../../方案/子任务T2/影像征象判据目录.json)

## 回传 T3 方法能力

1. 在 **模型与交接** 选择已完成的运行并下载同版交接包。正式建模使用 `review`，工程预检可使用 `preflight`。保留原下载文件供 T3 读取。
2. 在 `RegionAugmentationEngine/code/` 用原包和匹配的素材列表运行 T3。按实际包用途设置 `--t2-purpose`。[T3 素材与命令说明](../../RegionAugmentationEngine/code/README.md#t2-预检和正式派发)

   ```bash
   python3 -m region_augmentation capability --t2-handoff "$t2_bundle" \
     --t2-purpose review --materials "$materials" --out "$trial_directory"
   ```

3. 把 T3 输出的 `capability-*.json` 原文件导入当前修订的同一次运行。工作台核对原包字节的 SHA-256、完整版本绑定、每项已确认规则、实测素材及候选独立读回。可直接导入浏览器下载包产生的报告，也可导入同仓示例用两空格缩进和末尾换行保存的原包产生的报告。
4. 查看回传的逐项结果与待独立判读项。当前真实运行取得完整能力证据后可下载正式派发包。派发包另附原报告、原交接包、实测切片摘要、病灶编号和标注标签、方法与设置。T3 开始生成前核对切片、病灶、方法和变形几何参数。需要独立判读的征象和整批入选占比仍由 T4 核验。

工作台按每个运行的有效正式回传入档顺序取最新结果。部分覆盖或不支持会暂停该运行的再次派发。重复提交原文件返回已有回执，同一报告的 JSON 重排也不会恢复旧派发状态。工程报告可回查。历史修订可读取报告、原包和旧模型，已确认的旧运行若仍属当前修订，可用原复查包补交同版能力证据。

完整 A02 业务验收仍需用户指定临床任务和素材、真实 Pi 服务、正式生成及 T4 独立医学复核。

## 同版读取与规则退回

在某次运行中选择 **下载同版交接包**。将同一个文件分别交给两个最小读取入口。

```bash
npm run handoff:read -- T3 /path/to/t2-review.json review
npm run handoff:read -- T4 /path/to/t2-review.json review
```

也可直接读回仓库中的工程验收包。

```bash
npm run handoff:read -- T3 acceptance/a02-engineering/handoff.json preflight
npm run handoff:read -- T4 acceptance/a02-engineering/handoff.json preflight
```

读回输出中的 `binding` 包含运行、配置、证据、模型、规则和包摘要。接口也支持 `preflight` 和 `dispatch` 读取目的。正式派发时后端复核现行配置和确认事件，读回器核验 T3 原报告和原包并输出 `dispatchScope`。复查、预检包保留原字节与绑定，正式包有独立的包摘要。参考图、标注及 T1 原图以定位引用随快照传递。

若 T4 发现规则遗漏，打开 **退回与复核** 标签，或从 **模型与交接** 的已完成运行进入此页。选择被核验的运行和对应倾向，填写原生成运行、候选及退回记录引用和规则差异。系统核对原句和规则版本，派生修订草稿。填写处理说明，修改核验规则，重新确认并运行，再为该条退回绑定新版运行。通过 **登记 T4 复核结果** 保存复核记录引用、结论和说明。可回查原生成版本、旧规则、新规则与历次复核。

## 本机 HTTP 接口

写入配置使用期望修订号 `revision`。运行请求使用 `requestKey` 复用同一个确认快照的重试。JSON 请求头为 `Content-Type: application/json`，归档上传的请求体为文件字节。

| 操作 | 接口与约定 |
| --- | --- |
| 新建、列表与历史 | `POST /api/tasks` 提交 `taskType`、`mode`（`real` 或 `fixture`）和可选 `requestText`。`POST /api/tasks/example` 载入工程示例。`GET /api/tasks` 列表，`GET /api/tasks/{taskId}?revision=N` 读指定修订。 |
| 编辑、建议与差异 | `PUT /api/tasks/{taskId}` 提交 `{revision, config}`。`POST /api/tasks/{taskId}/proposal` 提交 `{revision}`。`POST /api/tasks/{taskId}/proposal/resolve` 提交 `{revision, conflictId, resolution}`，决定为 `adopt` 或 `keep`。 |
| 医生或用户来源 | `POST /api/tasks/{taskId}/sources` 提交 `{revision, sourceType, text, sourceRef}` 及可选适用语境。`DELETE` 提交 `{revision, tendencyId}`。 |
| T1 保留包 | `POST /api/tasks/{taskId}/imports?revision=N&name=...` 接收 gzip tar 字节。诊断、背景与文档定位写入对应修订。 |
| T1 定位摘录 | `POST /api/tasks/{taskId}/imports/source-excerpts` 提交 `{revision, documentId, selection, excerptSha256}`。用 `T2_SOURCE_EXCERPT_ORIGIN` 指定本机 T1 地址。T2 向该服务请求同一选段，核对原响应字节与位置后作为可追溯的文献背景保存。 |
| 用户确认 | `POST /api/tasks/{taskId}/confirm` 提交 `{revision, acknowledge:true, actor?}`。成功返回后端确认的 `snapshot`。 |
| 建模、预检、停止 | `POST /api/tasks/{taskId}/runs` 提交 `{snapshot, purpose, requestKey, restartRunId?}`。运行目的为 `modeling` 或 `preflight`。`GET /api/tasks/{taskId}/runs/{runId}` 查运行，`POST /api/tasks/{taskId}/runs/{runId}/stop` 停止。 |
| 交接 | `GET /api/tasks/{taskId}/handoffs/{runId}?purpose=review` 下载 JSON。也可指定 `preflight` 或 `dispatch`。 |
| T3 能力回传 | `POST /api/tasks/{taskId}/runs/{runId}/capability-reports?revision=N` 提交 T3 报告文件原字节，类型为 `application/json`，上限 16 MiB。`revision` 可省略，新增回传仍须对应当前修订及同版绑定。成功返回 `{report, run}`，运行详情附 `capability_reports`、`current_capability_report_sha256`、`capability_status` 和 `generation_ready`。 |
| 回传原件 | `GET /api/tasks/{taskId}/runs/{runId}/capability-reports/{sha256}` 下载报告原件。追加 `/source` 下载该报告对应的交接包原件。 |
| T4 规则退回 | `POST /api/tasks/{taskId}/feedback` 提交 `revision`、`generationRunId`、`reviewedRunId`、`candidateRef`、`reportRef`、`tendencyId`、`originalText`、`rulesVersion`、`difference` 和可选 `ruleId`。 |
| 新版复核 | `POST /api/tasks/{taskId}/feedback/{feedbackId}/rechecks` 提交 `{runId}`。随后可向 `/api/tasks/{taskId}/feedback/{feedbackId}/rechecks/{recheckId}/reports` 提交 `{reportRef, outcome, notes}`，其中 `outcome` 为 `rules_aligned`、`difference_remains` 或 `needs_review`。 |
| T5 生成批次 | `GET /api/tasks/{taskId}/runs/{runId}/t5-batch` 查询已登记批次。`POST` 提交 `{batchId, outputRef, operationId, dispatchDigest, inputsDigest}`，绑定当前派发和持久输出位置。同一任务的同一确认修订复用已登记批次。冲突响应给出原运行、批号和输出位置。 |
| T4 同版批量退回 | `POST /api/tasks/{taskId}/feedback/batch` 提交 `{revision, reports}`，每项使用单条规则退回的来源字段并带独立 `reportRef`。同一生成运行的多条真实筛选差异在一个事务内归入同一份修订草稿，原样重传可读回原记录。 |

T5 的命令行入口负责试算回传、批次登记、逐轮核验与回执。规则退回后，由操作者确认修订，再用原候选进行新版复核。[T5 运行说明](../../IntegrationAndEvaluation/code/README.md)
