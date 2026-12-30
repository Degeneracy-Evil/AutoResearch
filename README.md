# AutoResearch v0.1

把研究问题写成 Markdown，Codex 提出假设和实验，Docker 执行脚本，研究员根据结果选择下一步，独立会话评审结论。支持单台 Linux 服务器上多个项目轮转，适合能用 Python 3.12 标准库和自行构造的数据验证的 CPU 问题。

## 开始

在专用账户下安装 uv、Docker 和已登录的 Codex CLI。执行以下命令时工作目录为仓库根目录。服务器已安装 Python 3.12 时可直接使用系统解释器。

```bash
codex login status
docker version
uv sync --locked --dev --python python3.12
docker pull python:3.12-slim
uv run --locked python src/main.py examples/topk.md --turns 2
uv run --locked python src/main.py examples/topk.md --turns 10
cat .lab/topk/report.md
```

问题中写清成功标准、对照条件和限制，给研究员留出选择后续实验的空间。直接运行默认保存到 `.lab/<文件名去后缀>`，可用 `--project 路径` 指定独立目录。以上两次运行合计最多十轮。一次研究或评审会话占一轮，中断也计入，Docker 作业单独执行。继续研究使用原始问题和更高的总上限。接受或搁置后项目关闭，修改目标或重新研究使用新目录。

## 常驻队列

```bash
uv run --locked python src/main.py submit examples/topk.md --name selection --turns 10
uv run --locked python src/main.py work --models 1 --jobs 2
```

`work` 在前台监看 `.lab/projects/`，运行期间可继续提交。每个项目最多一个在途任务。模型和 Docker 并发上限分别由 `--models` 和 `--jobs` 控制，默认各 1。精细计时时建议只开一个实验槽。直接运行的项目独立于队列。

另开终端管理项目。指导会追加到记录，下一次会话读取最近十条。暂停会阻止新派发，允许在途工作收尾。取消只针对指定作业，后续轮次仍可继续。

```bash
uv run --locked python src/main.py status
uv run --locked python src/main.py pause selection
uv run --locked python src/main.py guide selection '请说明重复元素如何影响正确性检查。'
uv run --locked python src/main.py resume selection --turns 15
# 需要取消时，从 status 复制当前 lab- 开头的作业 ID
uv run --locked python src/main.py cancel selection lab-替换为实际ID
cat .lab/projects/selection/report.md
```

长期部署可用服务管理器托管 `work`，指定仓库为工作目录，使用能找到 uv、Docker 和 Codex 的 PATH，并配置失败后重启。每个队列只允许一个控制器。SIGTERM 或 Ctrl+C 停止新派发并等待进行中的操作结束。一次性处理到空闲可用 `work --drain`。

## 证据与故障恢复

- 每个项目有 `idea.md`、`state.db`、`report.md` 和 `run-N/`。按报告中的轮次查看模型日志、决策、脚本、镜像 ID、容器状态和输出。SQLite 保存轮次、指导、预算和控制器失败记录。保留整个目录，定期检查磁盘空间。
- 每轮使用新的只读 Codex 会话，最长 900 秒。历史最多取最近 64 轮和约 96,000 字符。单次输出超过 24,000 字符时标记省略并保留首尾供诊断。送审要求上一轮实验成功且有两份完整可见、语法树不同的成功脚本。评审能看到主张，可接受、要求补测或搁置。研究和评审使用同一模型，接受表示会话评审通过。
- Docker 使用无网络、无宿主挂载、只读根目录的非特权容器，限制 1 CPU、512 MiB 内存、64 个进程、64 MiB 临时目录、120 秒和 256 KiB 合并输出。脚本最多 45,000 字节。超限和非零退出会交回研究员。执行环境的镜像应保持稳定。
- 重启同一条 `work` 命令即可恢复队列。在途模型调用记作中断，作业按原容器名和 ID 接管，结果入库后才移除容器。控制器停止时，已退出容器会保留到下次收集。请保留对应容器和本机 Docker 环境。
- 模型协议或 Docker 出错时，查看 `status`、该轮 `agent.log` 和容器状态。修复后使用 `resume`，直接运行则重试原命令。已记录的容器失踪时会停止自动重跑，确认丢失后队列项目可按原 ID 取消并恢复。数据库不可读的项目需修复后重启控制器。
- 研究内容和结果会传给模型。只读模型会话仍可能读取本机信息，使用无敏感数据的专用环境。私有任务、日志和数据均留在 `.lab/`。

[开发与验收](docs/DEVELOPMENT.md) · [目标架构](docs/ARCHITECTURE.md) · [许可证](LICENSE)
