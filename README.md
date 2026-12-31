# AutoResearch v0.4

在一台 Linux 服务器上把研究方向交给 Codex。研究员可以查阅论文与文档、下载公开项目和数据、安装依赖、编辑多文件工程、调试和提交异步实验。每个项目有自己的主管、研究员和独立评审。主管判断是否值得继续投入，研究员自主选择技术路线，评审核查证据。主管和研究员各自续接 Codex 线程，评审每次使用新的临时会话。

## 启动

使用专用账户，准备 Python 3.12、uv、Docker 和已登录的 Codex CLI。验收使用 Codex 0.180.0。工作目录为仓库根目录。

主管、研究员和评审员统一使用 `--effort medium`，续接时也显式指定。模型由 Codex CLI 默认选择。

```bash
codex login status
docker version
uv sync --dev
docker build -t autoresearch:0.2 .
uv run lab submit examples/co2.md --name forecast --turns 12
uv run lab start --models 1 --jobs 2
uv run lab status
uv run lab logs forecast -f
```

后台控制器持续接收 `.lab/projects/` 下的新项目。如果本机需要代理，在启动或重启的终端先执行自己的 `proxyon`。控制器继承当前环境，代理凭据不写入启动参数。前台运行可用 `uv run lab work`。旧入口 `uv run python src/main.py` 仍可用。

## 项目管理

用 `submit ideas/*.md --turns 12` 批量提交，每个文件单独建项，各有 12 轮预算。项目名取不带扩展名的文件名，单文件可用 `--name`。提交前检查空文件、重名和已有项目。

`status` 按进行中、等待回答、异常、排队、暂停或搁置、已完成分组，同组优先显示最近更新。默认保留三个最近完成的项目，`status --all` 展开历史。指定名称可查看完整发现、主管判断、剩余预算和阻塞原因。

```bash
uv run lab status
uv run lab status forecast
cat .lab/projects/forecast/summary.md
uv run lab pause forecast
uv run lab guide forecast '报告各年份的误差，解释改进是否依赖少数年份。'
uv run lab resume forecast --turns 18 --seconds 7200
cat .lab/projects/forecast/timeline.md
# 正式结题后
cat .lab/projects/forecast/report.md
cat .lab/projects/forecast/library/notebook.md
```

`resume --turns` 设置新的总轮数，可调高或调低，最低为已用轮数且至少为 1。用完轮次的项目显示 `active · 预算用尽`，已提交实验仍会收尾。恢复项目会同时启用调度。

需要停止某个实验时，用 `cancel forecast 作业ID`，作业 ID 取自 `status`。暂停会阻止新派发，在途工作可收尾。指导在会话中到达时，旧决策留档，下一轮由研究员重新判断。搁置后可以补充指导并恢复。评审接受后由主管判断是否深入、转向、搁置或结题。结题后如需重新研究请用新项目名。

也可直接运行 `uv run lab examples/co2.md --turns 12`，默认存到 `.lab/co2/`。指定 `--project 路径` 可独立运行。直接运行与常驻队列分别调度。使用原始问题和更高的总轮数即可续跑。

## 回答研究问题

可以只提交一句初步想法。三个角色都能提出问题。研究员优先自行检索、阅读代码和做低成本实验，遇到研究意图、重大方向选择或必要输入不清时再询问。清晰任务可以直接开展。

- **阻塞问题** 会让项目进入 `waiting`。提出问题的会话计一轮，等待期间不占模型槽、实验槽或额外轮次。答完全部阻塞问题后，运行中的 `work` 会自动接续。人工暂停、异常暂停、搁置和预算用尽仍需 `resume`。单独 `resume` 无法跳过阻塞问题。
- **非阻塞问题** 附带建议和当前假设。项目可继续实验、送审和结题。已经自行解决的问题记为 `resolved` 并保留原因，结题时尚未回答的普通问题记为 `archived`。

```bash
uv run lab questions
uv run lab questions forecast
uv run lab answer Q0123456789abcdef '主要关注未来十二个月的真实预测误差。'
uv run lab questions forecast --all
```

默认跨队列项目列出待答问题，阻塞优先。将示例 ID 替换成实际 ID。`--all` 包含历史回答和解决记录，时间使用 UTC。独立运行的项目在 `questions` 和 `answer` 后加 `--project .lab/co2`，回答后重新执行原运行命令。

### Markdown 批量回答

```bash
uv run lab questions --export .lab/questions.md
# 编辑文件后导入
uv run lab answer --import .lab/questions.md
```

在每个问题的两行注释之间填写，可多行，留空跳过。下例保留了原始标记。

```md
<!-- answer Q0123456789abcdef -->
主要关注 Coding Agent 开工前预测自己完成任务需要多久。
以实际经过时间为准。
<!-- end -->
```

导出只新建文件，已有草稿不会被覆盖。需要新答题单时换文件名。导入按项目分别提交，相同回答重复导入不会重复写入。不同回答或过期问题会报错，已提交项目保留。需要纠正已答内容时用 `guide`。SQLite 保存完整历史，答题单只是快照。

回答与 `guide` 一样进入长期上下文。在途模型的旧决定失效并留档，下一轮由研究员重新判断。已派发的实验继续运行，证据保留。回答可能传给模型，请勿填写凭据。

## 阶段与研究投入

内部决策、笔记、文献、代码默认使用英文，摘要、问答和最终报告用中文。可在 Idea 或指导中指定其他语言。

默认从初步探索（exploration）开始，优先用小样本或低成本反例判断方向。深入研究（research）验证机制、对照和实际收益。论文准备（publication）强调消融、复现和不确定性。主管根据已有证据选择前进、回退或停止，暂未提供自动论文生产。

研究员可在判断研究价值的证据充分时请求阶段评估（`assess`）。主管结合原始问题、相关工作、实验与未解问题，决定应当深化、调整、澄清或搁置。通过评审只意味着当前结论可信，主管还要判断下一步的知识增量和停止的机会成本。高度相关的线索可在原项目继续研究，独立分支另存。没有最低实验次数。纯文献任务可以引用已归档的 `lit-N`，由评审独立核对来源。

正常的单实验闭环至少需要 5 轮，依次为主管定方向、研究员提交实验、研究员分析送审、评审核查、主管决策。澄清、改稿和补测另占轮次。仅剩一轮且正在等待评审时，系统会提示提高总轮数，为终审和主管各留一轮。主管把值得另立项目的线索写入 `candidates.md`，由用户决定是否投放。

## 提供研究方向

参考 [CO₂ 预测案例](examples/co2.md)。已有明确要求时可写清问题、证据要求、可用数据、不能提前查看的输入和结题条件。方法和技术路线可交给研究员。若希望先评审方案再进行确认实验，请在任务里写明。研究员遵循留出约定，控制器没有对数据分区实施物理隔离。

| 资源 | 默认值 | 作用范围 |
|---|---|---|
| `--turns` | 10 | 累计有效决策，含主管、评审、过期决定及提交后实验失败的决策 |
| `--tokens` | 0（不限） | 累计非缓存输入加输出，达到后停止派发新会话 |
| `--job-seconds` | 0（不限） | 累计正式实验墙钟秒数，新作业受剩余额度限制 |
| `--consult-seconds` | 180 | 实验估时达到此秒数须先交主管判断 |
| `--cpus`、`--memory` | 2 核、4096 MiB | 每个主管、开发、评审或实验容器 |
| `--disk` | 16384 MiB | 项目目录，含环境、快照、临时实验副本和结果 |
| `--seconds`、`--session` | 3600、1800 秒 | 每次实验和每次 Codex 会话 |
| `--image` | `autoresearch:0.2` | 本机研究镜像，可基于仓库 Dockerfile 扩展 |
| `work --models`、`--jobs` | 各 1 | 队列顶层会话和实验并发数 |

项目资源参数可用于 `submit`、直接运行和 `resume`。改变配置后已提交的实验沿用冻结配置。每项目同时推进一项任务，异步实验不占用模型槽。原生子代理共享项目工具和容器，模型用量另计。轮次不能直接换算为费用。

磁盘按目录表观大小定期检查，超过预算会终止或拒绝执行。写入突发、快照复制和控制器离线时可能超额。需要硬限制时用带配额的文件系统。每次交互 Shell 最长 180 秒，长计算通过正式实验提交。实验控制台合并输出上限 2 MiB，详细结果可写到 `/results`。

## 查看资源

```bash
uv run lab usage forecast
uv run lab usage forecast --by stage
uv run lab usage forecast --by turn
uv run lab resume forecast --turns 20 --tokens 300000 --job-seconds 1800
```

`usage` 默认按角色统计，独立项目用 `usage --project 路径`。attempts 是调度记录数，calls 按留存的 Codex 事件文件统计调用记录数，threads 是不同线程数，children 是已计量的原生子线程记录。input 包含 cached，reasoning 属于 output，缓存命中率按输入量加权。摘要中的 T 为非缓存输入加输出的已用量与上限。这是本地预算口径，订阅实际扣费以服务端为准。单次调用可能超出剩余 Token 额度，缺失记录也会使统计偏低。

model_s 是模型轮次墙钟，包含工具、环境和等待。experiment_s 来自 Docker 的启动与退出时间。CPU_h 和 peak_MiB 统计本地容器的累计核时和最高单容器内存，包含工具进程，排除宿主 Codex 和远端推理。disk_MiB 是项目目录在对应组最后一轮的快照。项目墙钟含暂停和等待。缺失项用 `—` 或 `*` 标识。资源配置是限制值，不能据此推算实际使用量。

`--consult-seconds` 根据研究员估时触发，低估时仍可能超出预期。正式实验的看门狗取单次时限与提交时剩余整秒的较小值，容器启动和退出有少量开销。实验预算用尽后仍可分析与评审，再申请实验会搁置。两个累计上限都可用 `resume` 修改，设为 0 取消限制。

## 读摘要与评审

`summary.md` 用中文概括研究问题、进展、关键数据、排除的方案与原因、结论与可信度、下一步和需要协助的事项。研究和评审会话一并生成摘要，控制器补充状态和预算，通常请模型用 300–500 中文字表达，保留完整字段。实验刚结束时先显示退出状态，下一轮再分析结果。沿摘要中的 `run-N` 查 `timeline.md` 的逐轮记录和原始输出。正式结题由主管同一会话生成独立中文 `report.md`，包含来源、证据编号、局限和结题判断。引用编号由程序核对，报告文字仍需人审。

评审要求修改论述时可复用已有证据。明确要求补测后，研究员可提出异议、讨论替代设计。每项要求都须有之后成功完成且标明回应关系的实验，送审和终审必须共同引用该证据。实验是否回答问题由独立评审核查。

## 工作区与证据

- `work/` 是研究员长期工程。开发容器提供 Bash、Git、uv、GCC/G++、curl、PDF 文本提取等工具。Python 包、编译产物和大数据集可放在持久目录 `/env`。可用 `LAB_UV_INDEX` 指定公开 Python 包索引。
- `library/intent.md` 保留原始 Idea、后续指导及主管对目标的解读。`library/literature.md` 逐轮追加来源和研究空白，`library/open_questions.md` 保存最新未解问题和可能的验证路线，后两者在有内容时生成。
- `library/index.md` 汇总目标、指导和逐轮记录。`library/notebook.md` 是研究员的最新判断，历史版本在 `library/notes/`。原始脚本、失败和测量应以对应轮次为准。
- `library/run-N/` 保存提交时的源码、执行命令、镜像 ID、资源配置、输出和结果。正式实验使用一次性源码副本，复用 `/env`。评审可只读检查工程、证据和当前环境。依赖和数据可能变化，复核时核对版本和指纹。
- `run-N/` 保存会话事件、决策和 Docker 记录。`state.db` 保存进度，`report.md` 从已提交记录生成。

开发和实验容器能联网。宿主 Codex 负责搜索和推理，通过 MCP 访问容器 Shell。容器不挂载宿主账户、Docker socket 或控制数据库。研究材料会传给模型，使用不含敏感数据的专用环境。项目保留在 `.lab/`，Codex 普通研究会话另有 CLI 本地记录。

## 长期运行

```bash
uv run lab start --models 3 --jobs 4
uv run lab logs -n 20
uv run lab logs forecast -f
uv run lab restart
uv run lab stop
uv run lab work --drain
```

`start` 防止重复启动。`stop` 停止派发，等待在途会话及实验结束，长实验可能需要较久。`restart` 默认沿用并发参数，也可以单独修改其中一项。`work --drain` 处理整个队列至空闲，含故障退避等待。后台进程不随系统开机自启。上述管理命令依赖 Linux 的 /proc 和 pidfd。

`logs` 默认显示最近 40 条活动。加 `-f` 跟随，Ctrl+C 退出查看。队列日志在 `.lab/activity.log`，每份 2 MiB，另保留 4 份。启动失败可查 `.lab/startup.log`。单轮原始事件与实验档案保留在项目内，不参与日志轮转。

每次调度分配新的 `run-N`。模型服务、网络、开发容器或协议故障和续接失败不扣研究轮次，已有实耗仍入账。通常在 5 秒、10 秒后重试，持续失败转为异常暂停。文件权限或磁盘上限等需直接处理。检查网络与 Docker 后执行 `uv run lab resume forecast`，如需更换控制器的代理环境，先在已联网的终端重启控制器。已提交的实验沿用原作业 ID，实验失败不会返还提交轮次。预算用尽保留研究进度，可用 `resume` 扩额。

容器状态查询失败时每约 15 秒重试。从首次失败起达到该实验的 `--seconds` 加 60 秒后，项目显示 `paused · 异常暂停` 并释放预留槽。用 `status 项目名` 查看原因和作业 ID，检查 Docker 和原容器后执行 `resume 项目名`。重新核对不消耗模型轮次。模型故障可查对应轮次的 `agent.log` 和 `events.jsonl`。

从 v0.3 升级时可先 `uv run lab status` 核对旧控制器，再 `uv run lab restart`。运行中的旧进程不会自动加载新版。已有结题报告保留原格式。旧项目续跑后首次使用新协议会从档案重建会话，正式结题前保存旧版逐轮报告到 `report.legacy.md`。历史中断和续接失败不再占用有效轮次，升级前检查这些项目是否应暂停。

从 v0.2 系列升级先停止旧控制器，原镜像可复用。已结题项目保留原档案。旧项目可用 `usage` 只读回算留存的 Token 和实验时间，legacy 表示旧轮次。新增累计预算从启用 v0.3 计量时开始。旧记录没有中文摘要字段时，下一次有效研究会话补齐。历史 `revise` 沿用原语义，未完成的补测请在恢复前用 `guide` 明确告知研究员。

从 v0.1 升级前，先用旧版本收尾已经派发的单脚本作业。旧版的实验目录和数据库请保留。新任务使用 v0.2 镜像及独立目录。

[架构与边界](docs/ARCHITECTURE.md) · [开发与验收](docs/DEVELOPMENT.md) · [许可证](LICENSE)
