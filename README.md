# CorpusForge

CorpusForge 是毕业设计《面向医学读片大模型的训练数据生成系统设计与实现》的项目仓库。系统从医学论文中提取肿瘤视觉特征描述，将本次采用的增广倾向和任务要求转为目标与约束，对参考影像的目标区域进行增广，再筛选并交付读片预训练图文对。

从[统一工作台](IntegrationAndEvaluation/code/README.md#统一工作台)进入 T1 至 T5。一个任务可以依次关联论文、确认增广要求、运行已登记影像上的增广与筛选，再查看候选和下载图文包。首次使用可选择仓库自带的公开结肠 CT 和文献摘录。

## 项目导航

| 路径 | 内容 |
| --- | --- |
| [毕业设计实施方案--总规划](方案/毕业设计实施方案--总规划.docx) | 整体研究框架与最终图文数据交付要求。 |
| [需求说明书](方案/需求说明书-公开版.docx) · [开发计划](方案/开发计划-公开版.docx) · [开题报告](方案/毕设相关任务/毕设开题报告-公开版.docx) | 公开版保留需求、进度、验收用例与研究内容，封面个人信息已脱敏。 |
| [工作流与模块职责](方案/工作流与模块职责.json) | 制定子任务方案时使用的交接约定、需求版本和 T1 证据接口。 |
| [总体执行记录](方案/总体执行记录.csv) | T0—T5 的完成情况、待办和相应验收证据。 |
| [历史归档](方案/历史归档.zip) | 旧方案、需求草案、选型与验收材料。本次整理的逐文件去向见包内 `2026-11-18_方案目录整理/索引.csv`。 |
| [doc/](doc/) | 数据增广模块的方法参考，收录 TPAMI 和 TEVC 两篇图像增广论文。 |

## 阶段目录

下列路径均相对于仓库根目录。项目总规划、T0 总体设计与执行记录集中在 [方案/](方案/)，各阶段计划分目录保存。T1 至 T5 各模块的 `code/` 存放实现与测试，`research/` 存放模块调研。

| 阶段 | 模块目录 | 阶段计划目录 |
| --- | --- | --- |
| T1 肿瘤特征提取 | [FeatureExtractorAgent/](FeatureExtractorAgent/) | [子任务T1](方案/子任务T1/) |
| T2 数学模型建立 | [ConstraintModelingAgent/](ConstraintModelingAgent/) | [子任务T2](方案/子任务T2/) |
| T3 目标区域增广 | [RegionAugmentationEngine/](RegionAugmentationEngine/) | [子任务T3](方案/子任务T3/) |
| T4 筛选、配文与交付 | [DatasetCurationPipeline/](DatasetCurationPipeline/) | [子任务T4](方案/子任务T4/) |
| T5 系统集成与效果验证 | [IntegrationAndEvaluation/](IntegrationAndEvaluation/) | [子任务T5](方案/子任务T5/) |

T1 的应用配置、依赖、脚本、测试、运行数据和验收证据统一存放在 [FeatureExtractorAgent/code/](FeatureExtractorAgent/code/)，调研资料存放在 [FeatureExtractorAgent/research/](FeatureExtractorAgent/research/)。工作台的安装与运行步骤见[开发说明](FeatureExtractorAgent/code/README.md)。

### 任务进度与交接

项目各阶段的完成情况和验收证据索引见[总体执行记录](方案/总体执行记录.csv)。长任务另按[进度记录约定](.agent/execution-continuity.json)保存既定方案、当前进度和下一步。T1 应用任务的临时日志存放在 `FeatureExtractorAgent/code/runtime-data/agent-notes/`，该目录由 Git 忽略。交接完成后仅清理本次任务的临时日志，保留长期记录和他人文件。

### 参考方法源码

T2 将特征描述和任务要求转成增广目标、约束与核验规则。T3 按这些要求求解，T4 对照完整倾向和同一版规则核验候选。用于 T2 的第三方建模源码按上游项目名放入 [ConstraintModelingAgent/code/third_party/](ConstraintModelingAgent/code/third_party/)。

两篇增广论文都从已有影像生成变体，是 T3 的备选求解方法。取得作者源码后，可将其文件按下表放置，保留随附的说明和许可证，并记录源码出处与版本。项目对求解器的适配代码放在 [RegionAugmentationEngine/code/](RegionAugmentationEngine/code/)。

| 论文方法 | 作者源码目录 |
| --- | --- |
| [MHOA（IEEE TPAMI）](doc/Positive_Data_Augmentation_Based_on_Manifold_Heuristic_Optimization_for_Image_Classification.pdf) | [RegionAugmentationEngine/code/third_party/MHOA/](RegionAugmentationEngine/code/third_party/MHOA/) |
| [MSCEA（IEEE TEVC）](doc/Microscale-Searching_Constrained_Evolutionary_Optimization_for_Diversity-Distribution-Guided_Image_Augmentation.pdf) | [RegionAugmentationEngine/code/third_party/MSCEA/](RegionAugmentationEngine/code/third_party/MSCEA/) |

## 恢复本项目的 Codex 对话

2026-12-16 的快照包含 **9 份脱敏会话**，覆盖项目规划、T1 至 T5 开发和仓库同步。导入后可按原名选择会话，T2 的名称为“制定T2数学模型建立执行计划”。[会话名称与 ID 对照表](FeatureExtractorAgent/code/codex-history/README.md#会话名称)

在新服务器安装 Python 3 和 Codex CLI。先退出使用目标目录的 Codex，若有后台服务，按[恢复步骤](FeatureExtractorAgent/code/codex-history/README.md#在另一台服务器恢复)停止服务。随后在普通终端执行以下命令。

```bash
git clone https://github.com/PeiliangCai/CorpusForge.git &&
cd CorpusForge &&
python3 FeatureExtractorAgent/code/scripts/codex-history.py restore --merge --project-root "$PWD" &&
unset CODEX_HOME &&
codex resume --all -C "$PWD"
```

导入目标为默认的 `$HOME/.codex`，工作目录映射到当前仓库。首次使用时按提示登录。以后在仓库根目录执行 `codex resume --all -C "$PWD"` 即可续聊。已有同 ID 的不同记录时，脚本会在写入前报告冲突。[合并边界与冲突](FeatureExtractorAgent/code/codex-history/README.md#合并边界与冲突)

若以前在 `~/.bashrc`、`~/.profile` 或 `~/.zshrc` 写过指向日期目录的 `export CODEX_HOME=...`，请移除对应旧设置，避免新终端再次切回旧目录；导入脚本不会修改这些启动文件。

如果已经在 `.codex-t1-agent-20261115` 或 `.codex-t1-agent-20261117` 中续聊，请先核对最新记录所在的目录，再使用 `merge-home --source-home` 迁移本机历史。[已有独立目录的迁移说明](FeatureExtractorAgent/code/codex-history/README.md#已有独立目录的迁移)

快照的保留范围、恢复限制与详细说明见 [Codex 对话说明](FeatureExtractorAgent/code/codex-history/README.md)。

### 历史会话中的权限与审查记录

恢复会话时，请按当前环境的实际权限和[项目协作约定](AGENTS.md)开展工作。以下记录供查阅早期对话和验收材料时参考。

- 早期会话使用 `workspace-write`，可写入工作区和 `/tmp` 等授权路径，网络访问受限。`.git`、`.codex`、`.agents` 和 `.aws` 当时有独立的只读保护。
- 2026 年 11 月 2 日记录的会话使用 `danger-full-access`，网络开启，审批策略为 `never`。当时子智能体共享工作目录并继承主会话权限，接口缺少单独设置只读沙箱的选项。
- 旧验收材料中的 `2/3`、`3/3` 等数字记录了当时每项任务最多三轮的正式审查进度。现行架构审查按任务需要安排。
