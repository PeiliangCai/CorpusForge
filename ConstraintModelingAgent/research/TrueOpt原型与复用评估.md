# T2 TrueOpt 原型与复用评估

工程版按已确认的方案复用 TrueOpt 可表达的数学模型、LaTeX 编译及原生模型制品。T2 校验区间与单位，管理需求确认、医学判据和来源证据，并按完整交接版本写入与读回。通过上游校验的模型可用于工程验证，医学任务是否就绪由 T2 核对。

## 实跑样例

| 输入和出处 | 上游实际输出 | T2 结果 |
| --- | --- | --- |
| F09 和 A05 固定工程验收用例。目标 100 对，候选上限 130 份。两轮候选 100、30 份，新增入选 80、18 对。 | 以各轮候选数和交付缺口为整数决策变量，以已入选数为记录参数。`min h`，跨轮候选和受上限约束，当轮入选受当轮候选数约束，累计入选与缺口之和覆盖目标。上游无诊断。 | 复算累计候选 130 份、入选 98 对、缺口 2 对、剩余额度 0。重复检查与编译结果一致。 |
| Granata 等的结肠癌 CT 分期结构化报告，MED03 PDF 第 3 页、刊页 23。文献把病灶大小列为报告字段。 | 观测长径 `d` 与确认区间端点 `a`、`b` 均为参数，决策变量数为 0。模板编译出 `a ≤ d` 与 `d ≤ b`，产生 `no_objective` 提示。 | 当前没有指定的真实读片任务或素材。轴位最大长径是待确认的工程量测草案。实际区间、量测范围、真实确认事件、影像、同病灶标注和物理尺度待补。首个真实任务的端到端确认待办。 |

工程输入来自 [需求说明书 F09](../../方案/需求说明书-公开版.docx) 和 [开发计划 T4 固定用例及 A05](../../方案/开发计划-公开版.docx)。医学出处见 [MED03 原文](../../FeatureExtractorAgent/code/evaluation/corpus/development-candidates/MED03.pdf)、[论文 DOI](https://doi.org/10.1007/s11547-021-01418-9) 和 [T2 执行计划的量测示例](../../方案/子任务T2/T2数学模型建立执行计划.docx)。

## 组件复用

| 上游组件 | 实测边界与接入方式 |
| --- | --- |
| `ModelDocumentSchema`、`compileModel` | 直接执行原版类型与编译组件。代数模型可表达整数、数值参数、约束及外部长径观测值的区间。直接内嵌证据字段触发结构错误。原文定位、同病灶对应、测量定义及任务确认保存在 T2 版本记录。 |
| `validateModel` | 直接复用确定性代数诊断。识别未声明表达式 `unknown_expression`、倒置索引集合 `empty_range`，以及 MED03 模板改成实例时缺少的三个参数 `missing_parameter_data`。接受普通变量的倒置区间 `130 ≤ g_r ≤ 0` 以及改成 `pixel` 的单位。T2 原型另检出了工程反例中的倒置量测区间、单位不一致和跨轮超限。正式建模需要检查区间、单位、适用条件、输入和方法能力。 |
| `createModelArtifact`、`loadModelArtifact` | 按原生方式读写 `model.json`、`model.tex`、`validation.json` 等。原生 `modelHash` 由规范化模型和 LaTeX 计算，原生读回校验这两份内容。实测同模型写入同一目录会覆盖同名外部规则，读回忽略此规则。修改诊断文件后原生读回也能返回改后的诊断。T2 按模型、需求快照、规则、证据及发布包生成版本，原生制品放在各版本下并校验文件摘要。 |

MED03 三份记录的原生 `modelHash` 都是 `ecfd1f636a079f302eb7174bc5f36ef174941f51dfbeaf26fc2b40e730090398`。规则修订增加源病灶对应核对项，随后证据修订增加实际 T2 计划出处。两个步骤各自产生新的 T2 版本。旧版本内容原样读回，重复提交走原版本。两份并发同版本提交收敛为一份记录。修改旧证据、原生诊断文件或 LaTeX 后，读回均拒绝。 [实跑输出](../code/trueopt/evidence/pilot.json)

## 本地复现与调用

发布包为 `v1.0.0-deploy-no-mcp`，内含 `@earendil-works/pi-modeling-agent@1.0.0`，ZIP SHA-256 为 `1c841210041dd4e2d2c501d6032bb4b9515bddc590f207507260b266e18b9d12`。适配器校验 ZIP 后只提取 7 个原样 TypeScript 模块到临时目录，以发布包约定的 `typebox@1.3.27` 执行。实测 Node 26.13.1、Python 3.12.3，独立安装和 TypeBox 位于上级 npm workspace 的布局均通过 5 项测试。本次试跑止于本地模型、规则和证据读回。 [上游 ZIP](../code/third_party/trueopt-v1.0.0-deploy-no-mcp-20260929-133402.zip)

```sh
cd ConstraintModelingAgent/code/trueopt
npm ci --ignore-scripts
npm run --silent pilot -- run /tmp/corpusforge-t2-trueopt
npm run --silent pilot -- read /tmp/corpusforge-t2-trueopt cdd1749e1944040e0beaa4f74caf8d2d33e78992284b6a6c3be50847bb59fa6c
npm test
```

`inspectTrueOptModel(model)` 接收 TrueOpt `ModelDocument` 对应的 JSON，返回 `schemaValid`、`valid`、带位置和代码的 `diagnostics`，有效时附 `latex` 和 `modelHash`。`archiveT2Case(root, { model, context })` 接收 JSON 上下文，要求 `caseId`、`requirementSnapshot`、`evidence` 和 `verificationRules`。`loadT2Case(root, version)` 用完整 T2 版本读回同一份模型与上下文。编译或留档成功代表工程组件通路可用，医学就绪状态取自需求和核验上下文。 [适配器](../code/trueopt/adapter.mjs) · [来源与工程输入](../code/trueopt/fixtures/pilot-input.json)
