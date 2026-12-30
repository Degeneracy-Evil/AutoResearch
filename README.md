# AutoResearch

给出一个研究问题，让 Codex 根据实测数据修改实验，再由独立会话检查结论。M0 聚焦单机、单项目、Python 标准库能完成的 CPU 实验。

当前为 M0 原型。开发入口见 [开发任务与验收](docs/DEVELOPMENT.md)，后续设计见 [目标架构](docs/ARCHITECTURE.md)。

## 运行

使用 Linux 或 macOS、uv、Docker 和已登录的 Codex CLI。在专用账户下运行，先确认 Docker 可用。

```bash
uv sync --locked --dev
docker pull python:3.12-slim
uv run --locked python src/main.py examples/topk.md --turns 10
cat .lab/topk/report.md
```

也可以传入自己的 Markdown。写明想研究的问题、成功标准和限制条件。默认项目目录为 .lab/文件名（去掉扩展名），用 --project 指定新目录可以独立重跑。每次模型调用计一轮，包括评审和中断。用相同命令和更大的 --turns 总上限续跑。已接受或搁置的项目不会自动重开。

## 工作方式

1. 研究员在临时目录以只读模式输出实验脚本和假设。每轮使用全新的 Codex 会话。
2. 控制器把脚本经标准输入交给 Docker。容器无网络、无主机挂载，限制为 1 CPU、512 MiB、120 秒和 256 KiB 合并输出。不会回退到宿主机执行生成代码。
3. 新会话读取历史脚本、退出码和每次输出末尾 4000 个字符，选择修复、尝试新方法、提交结论或搁置。至少两份不同脚本运行成功才能送审。
4. 评审会话看到主张和原始记录摘要，可以接受、要求补实验或搁置。评审与研究员使用同一模型，当前为公开评审，未实现盲评和独立复现。

项目目录保存 idea.md、SQLite 状态、report.md 和逐轮 run-N 目录。每轮保留模型日志、决策和可用的实验文件。失败时先查看对应目录。程序重启从最近完成的轮次继续，中断轮次计入总额。强制终止后需核查残留的 lab- 容器。

只读模式仍可能读取本机文件，临时目录用于隔离会话上下文。研究输入和实验结果会传给模型，请使用无敏感数据的专用环境。当前只支持短期小规模探索，暂未实现多项目调度、GPU、联网调研或自动论文生成。

## 开发

```bash
uv run --locked python scripts/check.py
uv run --locked python src/main.py
```

离线检查用预设决策验证调度流程，不消耗模型额度。许可证见 LICENSE。
