# 跨服务器继续本项目的 Codex 对话

**2026-12-16 快照**包含 8 个活动会话和旧包中的 1 个已归档会话。新服务器可将这 9 份脱敏记录导入默认的 `$HOME/.codex`，在项目目录中用 Codex CLI 选择会话继续工作。

快照共收录 344 条用户消息和 1,960 条助手消息。“绑定仓库并上传代码”收录到用户提出本次上传请求为止。其余会话以导出时的记录为准。之后的续聊保存在继续对话的服务器上。各会话的截止时间、消息数、大小与 SHA-256 见 [manifest.json](manifest.json)。

## 会话名称

下表按会话 ID 对应本机 `session_index.jsonl` 中的最新名称。T2 已从“制定 ConstraintModelingAgent 计划”改为“制定T2数学模型建立执行计划”。导入时为缺名的 ID 补名，目标已有名称优先。

| 会话 ID | 名称 |
| --- | --- |
| `01a194c3-bc92-7c51-b1eb-eac9e36e5642` | 整理毕业设计内容 |
| `01a19a55-460a-7741-bfbf-1c55336e8f21` | 推荐云服务器厂商 |
| `01a19b72-100e-7760-b895-a34fc0595848` | 记住T1智能体开发规范 |
| `01a1a21b-c6d6-7621-911a-5ce142946461` | 实现医学答案抽取打印页面 |
| `01a1bbee-5106-7a71-beb3-1bc8916acebd` | 绑定仓库并上传代码 |
| `01a20b3b-aefb-7b02-87d3-1c6949e4da2b` | 制定T2数学模型建立执行计划 |
| `01a20b47-60af-71a2-9e4f-6190d8d2ca69` | 制定T3目标区域增广执行计划 |
| `01a20bca-2877-70b0-a8c1-17feaffcb5b4` | 制定T4执行计划 |
| `01a20bcd-a422-7692-a802-0cf353a6fd60` | 制定T5集成验证计划 |

“实现医学答案抽取打印页面”在源机已归档。新服务器导入时，这份历史和其他会话一起出现在选择器中。

## 在另一台服务器恢复

在 Linux 上安装 Python 3 和 Codex CLI。**导入前退出使用目标目录的 Codex 客户端**，从普通终端执行以下步骤。

若默认目录正在运行 Codex 后台服务，先运行 `CODEX_HOME="$HOME/.codex" codex app-server daemon stop`，确认服务已停止。全新安装可直接克隆仓库。已有最新代码时，从仓库根目录执行下方的 `python3` 命令及后续命令。[停止后台服务说明](https://learn.chatgpt.com/docs/environments/network-file-systems.md)

```bash
git clone https://github.com/PeiliangCai/CorpusForge.git &&
cd CorpusForge &&
python3 FeatureExtractorAgent/code/scripts/codex-history.py restore --merge --project-root "$PWD" &&
unset CODEX_HOME &&
codex resume --all -C "$PWD"
```

`restore --merge` 先校验 SHA-256、记录完整性和会话 ID，再写入默认的 `$HOME/.codex`。`unset CODEX_HOME` 让当前终端的 CLI 使用同一目录。首次使用时按提示登录，也可先执行 `codex login`。导入一次即可，随后直接运行 `codex resume --all -C "$PWD"`。

若以前在 `~/.bashrc`、`~/.profile` 或 `~/.zshrc` 写过指向日期目录的 `export CODEX_HOME=...`，请移除对应旧设置，避免新终端再次切回旧目录；导入脚本不会修改这些启动文件。

`--project-root` 只按新项目路径改写快照的 `session_meta.cwd`，消息正文里的旧路径保留。新服务器需要有可用的模型/provider 配置；包中记录的 provider 是 `openai`。若遇到 `modelProviderMismatch` 或其他版本差异，请核对新机配置和 CLI 版本。应用运行配置与真实 `.env` 也需在新机自行准备。

也可在仓库根目录指定会话 ID。以下命令直接打开 T2。

```bash
codex resume --all -C "$PWD" 01a20b3b-aefb-7b02-87d3-1c6949e4da2b
```

## 已有独立目录的迁移

若以前恢复到 `.codex-t1-agent-20261115` 或 `.codex-t1-agent-20261117` 并继续过对话，**请选实际包含最新续聊的源目录**。两个目录都存在时，先在各自的 Codex 会话中核对历史；不要根据目录日期或文件 mtime 自动选胜者。以下示例假设已确认最新记录在 `20261115`；若在 `20261117`，只修改 `source_home` 那一行。

退出使用源、目标 home 的所有 Codex，再在项目根目录执行。下面两条 `daemon stop` 分别停止源与默认目标的后台服务；任何一条报错都先停下处理，不继续合并。命令使用 `&&`，前一步失败时不会自动执行后续步骤：

```bash
git pull
source_home="$HOME/.codex-t1-agent-20261115"

CODEX_HOME="$source_home" codex app-server daemon stop &&
CODEX_HOME="$HOME/.codex" codex app-server daemon stop &&
python3 FeatureExtractorAgent/code/scripts/codex-history.py merge-home --source-home "$source_home" &&
unset CODEX_HOME &&
codex resume --all -C "$PWD"
```

此命令读取源目录 `sessions/` 与 `archived_sessions/` 下与清单 ID 相符的文件，原样复制实际会话和源索引中的名称。目标已有名称优先，缺少名称时可用快照补齐。用 `-C "$PWD"` 指定当前工作目录。

输出的 `missing_project_ids` 列出源目录缺少的项目 ID。源目录与本清单没有共同会话时，迁移会停止。其余会话可在 `not_imported_session_ids` 中核对。迁移后请检查最新一轮对话的内容，并保留原目录。

## 合并边界与冲突

- 写入前检查全部选中记录、目标路径与名称索引。新 ID 才新增文件；同 ID、同内容即使位于不同文件名或归档目录也跳过，缺名才补名。本机已经改过的名称始终保留。
- 同 ID 内容不同（包括两边各有续聊、只有一边有追加，或快照 cwd 与已导入文件不同）时，整次导入在写文件前停止，报告 ID 和冲突路径。请保留两边并核对历史；脚本不拼接对话、不按 mtime 选胜者、不覆盖、不要求另建 home 或删除数据库。
- 跨 `sessions/`、`archived_sessions/` 和不同文件名的重复 metadata ID 会被拒绝，不能借换路径重复导入。源与目标 home 不能相同或互相嵌套；home 本身、会话树和索引中的符号链接会被拒绝。
- 本地源会检查选中 JSONL 的每一条记录、结尾换行与读取稳定性；不完整 JSONL、损坏或缺尾换行的索引、预检期间发现的并发变化都会停止。写入采用不跟随符号链接的路径访问与独占创建，已有会话不被覆盖。仍须先退出 Codex/停后台服务；这不是运行中数据库的事务快照，写入中途遇到 I/O 错误或外部并发操作时可能留下本次已新增的文件，排除原因后重跑会跳过相同内容。
- 两种命令都只写选中会话文件与 `session_index.jsonl` 中缺失的对应名称，不复制或改写 `auth.json`、`config.toml`、SQLite、全局 history、日志、插件、skills、socket 或权限/审批配置；源内容不外发。目标无关会话与索引原有字节保留。没有目标目录时仅建立所需的会话目录与名称索引，新文件为 0600、新目录为 0700（受 umask 约束）。

目标服务器已有旧版快照时，先查看冲突 ID 和两边的最新消息。Codex 打开过会话后也可能追加本地记录。需要分别查看两份历史时，可在仓库根目录执行以下命令，将快照导入全新的独立目录。请在该目录单独登录，后续续聊时继续指定同一目录。

```bash
snapshot_dir="$(mktemp -d "$HOME/.corpusforge-history-XXXXXXXX")" &&
python3 FeatureExtractorAgent/code/scripts/codex-history.py restore --codex-home "$snapshot_dir" --project-root "$PWD" &&
CODEX_HOME="$snapshot_dir" codex resume --all -C "$PWD"
```

脚本还支持通过 `--codex-home PATH` 为 `restore --merge` 或 `merge-home` 指定其他目标。写入默认或活动目录时，`restore` 要求显式传入 `--merge`。

## 保存与省略的内容

仓库公开保存选定会话的 ID、标题、时间和脱敏后的用户与助手可见文字。旧版快照中的工具调用使用省略占位。工具参数与结果、环境注入、内部推理、子智能体会话，以及本机的登录信息和配置均从公开快照中排除。

导出使用 `history_mode=legacy`，同一段文字分别用于上下文记录 `response_item` 和界面显示事件 `user_message` 或 `agent_message`。统计消息时每段只计一次。恢复后，后续任务使用新服务器的工具、配置和项目文件。

## 验证范围与手动续接

验证使用隔离的 Linux 用户目录和 Codex CLI 0.178.0。检查包括默认目录合并、重复导入、旧目录迁移、名称补全、账号文件保全、同 ID 冲突、损坏文件和符号链接处理。CLI 启动后逐一读取会话、核对标题与消息数，重启后再核对列表并恢复最新会话。实际时间、数量和结果见 [验证报告](validation.json)。

本次另在隔离目录逐一执行了九个会话的 `thread/resume`，核对了名称、工作目录和 2,304 条可见消息的计数。测试期间模型服务地址指向本机关闭的端口，后台连接预热失败。实际跨服务器模型续聊需要在目标机登录。

若新版本 CLI 无法恢复，可直接阅读压缩 JSONL，或生成可读文本，再把相关内容交给新对话作为历史背景：

```bash
python3 FeatureExtractorAgent/code/scripts/codex-history.py transcript \
  --session 01a1bbee-5106-7a71-beb3-1bc8916acebd
```

在仓库根目录可重新运行下列检查。临时目录位于 `FeatureExtractorAgent/code/runtime-data/`，检查完成后自动清理。

```bash
python3 FeatureExtractorAgent/code/codex-history/tests/check.py
```

官方依据（OpenAI Docs）：[CLI resume](https://learn.chatgpt.com/docs/cli/reference#codex-resume) 说明可按本机保存的会话 ID 继续，`--all` 可跨 cwd 查找，显式 `-C` 指定续聊目录；[环境变量](https://learn.chatgpt.com/docs/config-file/environment-variables) 说明 `CODEX_HOME` 默认 `~/.codex`，并包含认证、配置和会话等状态；[排障目录说明](https://learn.chatgpt.com/docs/reference/troubleshooting) 列出 `sessions` 与 `archived_sessions`。这些说明没有保证 Git clone 即可恢复，也没有保证脱敏后历史等价于原会话；本仓库合并逻辑由上述本地隔离实测验证。
