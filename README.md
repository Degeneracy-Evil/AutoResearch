# AutoResearch v0.2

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

`work` 前台运行，持续接收 `.lab/projects/` 下的新项目。另开终端使用以下命令。

```bash
uv run python src/main.py status
uv run python src/main.py pause forecast
uv run python src/main.py guide forecast '报告各年份的误差，解释改进是否依赖少数年份。'
uv run python src/main.py resume forecast --turns 18 --seconds 7200
cat .lab/projects/forecast/report.md
cat .lab/projects/forecast/library/notebook.md
```

需要停止某个实验时，用 `cancel forecast 作业ID`，作业 ID 取自 `status`。暂停会阻止新派发，在途工作可收尾。指导在会话中到达时，旧决策留档，下一轮由研究员重新判断。搁置后可以补充指导并恢复。评审接受后项目结束，换目标或重新研究请用新项目名。

也可直接运行 `uv run python src/main.py examples/co2.md --turns 12`，默认存到 `.lab/co2/`。指定 `--project 路径` 可独立运行。直接运行与常驻队列分别调度。使用原始问题和更高的总轮数即可续跑。

## 提供研究方向

参考 [CO₂ 预测案例](examples/co2.md)。写清问题、证据要求、可用数据、不能提前查看的输入和结题条件。方法和技术路线可交给研究员。若希望先评审方案再进行确认实验，请在任务里写明。研究员遵循留出约定，控制器没有对数据分区实施物理隔离。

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

## 工作区与证据

- `work/` 是研究员长期工程。开发容器提供 Bash、Git、uv、GCC/G++、curl、PDF 文本提取等工具。Python 包、编译产物和大数据集可放在持久目录 `/env`。可用 `LAB_UV_INDEX` 指定公开 Python 包索引。
- `library/index.md` 汇总目标、指导和逐轮记录。`library/notebook.md` 是研究员的最新判断，历史版本在 `library/notes/`。原始脚本、失败和测量应以对应轮次为准。
- `library/run-N/` 保存提交时的源码、执行命令、镜像 ID、资源配置、输出和结果。正式实验使用一次性源码副本，复用 `/env`。评审可只读检查工程、证据和当前环境。依赖和数据可能变化，复核时核对版本和指纹。
- `run-N/` 保存会话事件、决策和 Docker 记录。`state.db` 保存进度，`report.md` 从已提交记录生成。

开发和实验容器能联网。宿主 Codex 负责搜索和推理，通过 MCP 访问容器 Shell。容器不挂载宿主账户、Docker socket 或控制数据库。研究材料会传给模型，使用不含敏感数据的专用环境。项目保留在 `.lab/`，Codex 普通研究会话另有 CLI 本地记录。

## 长期运行

可用服务管理器托管 `work`，指定仓库工作目录和包含 uv、Docker、Codex 的 PATH。SIGTERM 或 Ctrl+C 停止派发并等待在途操作。只运行到空闲时用 `work --drain`。重启时保留项目目录和容器，控制器按已有 ID 接管、收集和清理。出现错误先查 `status`、对应轮次的 `agent.log` 和 `events.jsonl`，排除故障后恢复。

从 v0.1 升级前，先用旧版本收尾已经派发的单脚本作业。旧版的实验目录和数据库请保留。新任务使用 v0.2 镜像及独立目录。

[架构与边界](docs/ARCHITECTURE.md) · [开发与验收](docs/DEVELOPMENT.md) · [许可证](LICENSE)
