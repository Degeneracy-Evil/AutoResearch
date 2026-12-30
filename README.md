# AutoResearch v0.2.2

在一台 Linux 服务器上把研究方向交给 Codex。研究员可以查阅论文与文档、下载公开项目和数据、安装依赖、编辑多文件工程、调试和提交异步实验。每次决策开启新会话，通过项目目录、研究笔记和实验档案接续。独立评审可以要求补测、暂时搁置或接受结论。

## 启动

使用专用账户，准备 Python 3.12、uv、Docker 和已登录的 Codex CLI。验收使用 Codex 0.180.0。工作目录为仓库根目录。

```bash
codex login status
docker version
uv sync --dev
docker build -t autoresearch:0.2 .
uv run python src/main.py submit examples/co2.md --name forecast --turns 12
uv run python src/main.py work --models 1 --jobs 2
```

`work` 前台运行，持续接收 `.lab/projects/` 下的新项目。另开终端管理队列。

## 项目管理

用 `submit ideas/*.md --turns 12` 批量提交，每个文件单独建项，各有 12 轮预算。项目名取不带扩展名的文件名，单文件可用 `--name`。提交前检查空文件、重名和已有项目。

`status` 列出队列中所有项目的状态、已用轮次与总预算、进展、核心发现、待答数量和首个阻塞原因。指定名称可只看一个项目。

```bash
uv run python src/main.py status
uv run python src/main.py status forecast
cat .lab/projects/forecast/summary.md
uv run python src/main.py pause forecast
uv run python src/main.py guide forecast '报告各年份的误差，解释改进是否依赖少数年份。'
uv run python src/main.py resume forecast --turns 18 --seconds 7200
cat .lab/projects/forecast/report.md
cat .lab/projects/forecast/library/notebook.md
```

`resume --turns` 设置新的总轮数，可调高或调低，最低为已用轮数且至少为 1。用完轮次的项目显示 `active · 预算用尽`，已提交实验仍会收尾。恢复项目会同时启用调度。

需要停止某个实验时，用 `cancel forecast 作业ID`，作业 ID 取自 `status`。暂停会阻止新派发，在途工作可收尾。指导在会话中到达时，旧决策留档，下一轮由研究员重新判断。搁置后可以补充指导并恢复。评审接受后项目结束，换目标或重新研究请用新项目名。

也可直接运行 `uv run python src/main.py examples/co2.md --turns 12`，默认存到 `.lab/co2/`。指定 `--project 路径` 可独立运行。直接运行与常驻队列分别调度。使用原始问题和更高的总轮数即可续跑。

## 回答研究问题

可以只提交一句初步想法。研究员和独立评审员都能提出问题。研究员优先自行检索、阅读代码和做低成本实验，遇到研究意图、重大方向选择或必要输入不清时再询问。清晰任务可以直接开展。

- **阻塞问题** 会让项目进入 `waiting`。提出问题的会话计一轮，等待期间不占模型槽、实验槽或额外轮次。答完全部阻塞问题后，运行中的 `work` 会自动接续。人工暂停、异常暂停、搁置和预算用尽仍需 `resume`。单独 `resume` 无法跳过阻塞问题。
- **非阻塞问题** 附带建议和当前假设。项目可继续实验、送审和结题。已经自行解决的问题记为 `resolved` 并保留原因，结题时尚未回答的普通问题记为 `archived`。

```bash
uv run python src/main.py questions
uv run python src/main.py questions forecast
uv run python src/main.py answer Q0123456789abcdef '主要关注未来十二个月的真实预测误差。'
uv run python src/main.py questions forecast --all
```

默认跨队列项目列出待答问题，阻塞优先。将示例 ID 替换成实际 ID。`--all` 包含历史回答和解决记录，时间使用 UTC。独立运行的项目在 `questions` 和 `answer` 后加 `--project .lab/co2`，回答后重新执行原运行命令。

### Markdown 批量回答

```bash
uv run python src/main.py questions --export .lab/questions.md
# 编辑文件后导入
uv run python src/main.py answer --import .lab/questions.md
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

## 提供研究方向

参考 [CO₂ 预测案例](examples/co2.md)。已有明确要求时可写清问题、证据要求、可用数据、不能提前查看的输入和结题条件。方法和技术路线可交给研究员。若希望先评审方案再进行确认实验，请在任务里写明。研究员遵循留出约定，控制器没有对数据分区实施物理隔离。

| 资源 | 默认值 | 作用范围 |
|---|---|---|
| `--turns` | 10 | 累计顶层会话，含评审、中断和被新指导取代的轮次 |
| `--cpus`、`--memory` | 2 核、4096 MiB | 每个开发、评审或实验容器 |
| `--disk` | 16384 MiB | 项目目录，含环境、快照、临时实验副本和结果 |
| `--seconds`、`--session` | 3600、1800 秒 | 每次实验和每次 Codex 会话 |
| `--image` | `autoresearch:0.2` | 本机研究镜像，可基于仓库 Dockerfile 扩展 |
| `work --models`、`--jobs` | 各 1 | 队列顶层会话和实验并发数 |

项目资源参数可用于 `submit`、直接运行和 `resume`。改变配置后已提交的实验沿用冻结配置。每项目同时推进一项任务，异步实验不占用模型槽。原生子代理共享项目工具和容器，模型用量另计。轮次不能直接换算为费用。

磁盘按目录表观大小定期检查，超过预算会终止或拒绝执行。写入突发、快照复制和控制器离线时可能超额。需要硬限制时用带配额的文件系统。每次交互 Shell 最长 180 秒，长计算通过正式实验提交。实验控制台合并输出上限 2 MiB，详细结果可写到 `/results`。

## 读摘要与评审

`summary.md` 用中文概括研究问题、进展、关键数据、排除的方案与原因、结论与可信度、下一步和需要协助的事项。研究和评审会话一并生成摘要，控制器补充状态和预算，全文含 Markdown 最多 500 字符。实验刚结束时先显示退出状态，下一轮再分析结果。沿摘要中的 `run-N` 查 `report.md` 的逐轮记录和原始输出。

评审要求修改论述时可复用已有证据。明确要求补测后，研究员可提出异议、讨论替代设计。每项要求都须有之后成功完成且标明回应关系的实验，送审和终审必须共同引用该证据。实验是否回答问题由独立评审核查。

## 工作区与证据

- `work/` 是研究员长期工程。开发容器提供 Bash、Git、uv、GCC/G++、curl、PDF 文本提取等工具。Python 包、编译产物和大数据集可放在持久目录 `/env`。可用 `LAB_UV_INDEX` 指定公开 Python 包索引。
- `library/index.md` 汇总目标、指导和逐轮记录。`library/notebook.md` 是研究员的最新判断，历史版本在 `library/notes/`。原始脚本、失败和测量应以对应轮次为准。
- `library/run-N/` 保存提交时的源码、执行命令、镜像 ID、资源配置、输出和结果。正式实验使用一次性源码副本，复用 `/env`。评审可只读检查工程、证据和当前环境。依赖和数据可能变化，复核时核对版本和指纹。
- `run-N/` 保存会话事件、决策和 Docker 记录。`state.db` 保存进度，`report.md` 从已提交记录生成。

开发和实验容器能联网。宿主 Codex 负责搜索和推理，通过 MCP 访问容器 Shell。容器不挂载宿主账户、Docker socket 或控制数据库。研究材料会传给模型，使用不含敏感数据的专用环境。项目保留在 `.lab/`，Codex 普通研究会话另有 CLI 本地记录。

## 长期运行

同一队列只启动一个 `work`。临时后台运行可在仓库根目录执行以下命令。

```bash
mkdir -p .lab
nohup setsid sh -c '
  echo $$ > .lab/worker.pid
  exec .venv/bin/python -u src/main.py work --models 1 --jobs 2
' >.lab/worker.log 2>&1 </dev/null &
tail -f .lab/worker.log
```

用 `kill -TERM "$(cat .lab/worker.pid)"` 停止派发并等待在途操作完成。只运行到空闲时用 `work --drain`。长期运行可交给服务管理器，指定同一账户、仓库工作目录、包含 Docker 和 Codex 的 PATH，配置异常重启和足够长的停机等待时间。重启时保留项目目录和容器，控制器按原 ID 接管、收集和清理。

容器状态查询失败时每约 15 秒重试。从首次失败起达到该实验的 `--seconds` 加 60 秒后，项目显示 `paused · 异常暂停` 并释放预留槽。用 `status 项目名` 查看原因和作业 ID，检查 Docker 和原容器后执行 `resume 项目名`。重新核对不消耗模型轮次。模型故障可查对应轮次的 `agent.log` 和 `events.jsonl`。

从 v0.2 升级时先停止旧控制器，原镜像可复用。新控制器接管队列时重建摘要，旧记录没有中文摘要字段，下一次有效会话补齐。历史 `revise` 沿用原语义，未完成的补测请在恢复前用 `guide` 明确告知研究员。

从 v0.1 升级前，先用旧版本收尾已经派发的单脚本作业。旧版的实验目录和数据库请保留。新任务使用 v0.2 镜像及独立目录。

[架构与边界](docs/ARCHITECTURE.md) · [开发与验收](docs/DEVELOPMENT.md) · [许可证](LICENSE)
