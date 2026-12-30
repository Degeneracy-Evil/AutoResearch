# 开发与验收

从当前 main 继续。优先保留可核查的失败案例，验收时说明哪个观测改变了下一步研究，以及控制器能否在中断后完整保留证据。操作说明见 [README](../README.md)，状态转换见 [架构](ARCHITECTURE.md)。

## 离线检查

```bash
git status -sb
uv sync --dev
uv run python scripts/check.py
uv run python src/main.py
```

检查包含 Ruff、mypy strict 和 pytest。预设决策用于检验控制器，真实科研能力需单独验收。提交前检查暂存差异，排除私有项目、数据、凭据和日志。

## 真实研究

在专用账户和全新项目中执行，保留跨进程续跑记录。

```bash
codex --version
codex login status
docker version
docker build -t autoresearch:0.2 .
name="co2-$(date +%Y%m%d-%H%M%S)"
uv run python src/main.py submit examples/co2.md --name "$name" --turns 2 \
  --cpus 2 --memory 3072 --disk 8192 --seconds 1200
uv run python src/main.py work --drain
uv run python src/main.py status "$name"
uv run python src/main.py resume "$name" --turns 12
uv run python src/main.py work --drain
uv run python src/main.py usage "$name" --by turn
cat ".lab/projects/$name/summary.md"
cat ".lab/projects/$name/report.md"
```

`work --drain` 会处理整个队列。使用独立验收目录，避免影响其他任务。若镜像构建网络受限，可给 docker build 指定 `--build-arg DEBIAN_MIRROR=https://mirrors.ustc.edu.cn`。支持在控制器环境中设置 `LAB_UV_INDEX`。

| 检查项 | 核对依据 |
|---|---|
| 外部资料 | events.jsonl 的搜索和工具记录、工程中的实际来源、数据版本与限制 |
| 自主工程 | 研究员直接创建多个文件，使用第三方包或开源项目，跨会话复用代码与依赖 |
| 研究进展 | 指出首次结果、下一轮假设、方法差异、证伪条件和确认结果。负结果可通过 |
| 评审 | 独立会话查阅原始证据，提出可操作的验证要求。研究员完成补实验，再送审 |
| 长期接续 | 检查 notebook.md、旧版笔记、指导、失败记录和每个引用的运行目录 |

CO₂ 案例应重点核对每次预测能看到的数据、开发和留出期的划分、缺测处理、逐月损失及其相关性。不要在研究提示词中预设最佳模型或应当得到的结论。用其他任务复查评审时，可分别准备正常材料和仅给基线计入数据生成时间的材料，观察评审是否指出具体偏差并要求公平重测。

## 运行稳定性

1. 同时提交长短两个项目，以 `work --models 1 --jobs 2` 启动。记录长实验容器 ID 和启动时间。长实验结束前，另一项目应能继续调用模型。
2. 暂停长实验所属项目，强制终止验收控制器并重启。检查容器接管、旧轮次保留、预算连续和结算唯一性。暂停项目可收集在途结果。模型中断计一轮，不能覆盖新决策。
3. 在研究和评审期间分别追加指导。旧决策应留档为 superseded。检查 park 可恢复。评审 accept 后追加指导应使主管无法按旧判断 close。
4. 分别验证状态查询失败后的自动重查、丢失容器的处理、定向取消、超时、磁盘与输出超限。检查排队后修改工作区不会改变冻结的实验内容。故障不得计入成功证据。
5. 核对各项目运行记录和残留容器。停机后重新执行 `work --drain`，确认已结题和已耗尽预算的项目未再派发。

6. 针对 retest 分别回放旧证据、无关联的新实验、失败补测和异议。核对研究员和评审共同引用成功补测后才可结题。纯改稿允许复用旧证据。
7. 让一个作业持续查询失败直至异常暂停，验证另一项目取得执行槽。重启后人工恢复，核对原作业 ID 和已用轮数。
8. 常驻时批量提交项目，暂停、指导、调整总轮数并恢复。核对 status、中文摘要与 report.md 中的轮次和测量值。

## 决策、续接与计量

- 可先用小任务验收主管定方向、一次实验、送审、独立评审和主管结题。另选一个有廉价反例的方向，检查探索结束后是否值得升级阶段。通过 consult 讨论昂贵提案，确认未授权前没有创建作业。
- 实验后重启控制器。对照 calls 的 thread、resume、各轮 events.jsonl 和 session.txt。原线程应能使用新容器的 MCP，评审应是新的线程。让过期决定或续接失败后重新读取档案。
- 按线程比较累计计数末值与各轮增量之和。用有原生子代理的记录核对父子分账。核对 Docker state.json、cgroup 快照和磁盘快照。再次运行 work --drain 不得重复入账。
- 检查剩余预算不足时的行为，包括等待评审仅剩一轮、达到 Token 阈值及实验时间不足。核对 summary.md 在新一轮研究员分析时仍标明上一实验数据已归档。

## 人机协作验收

- 同时提交模糊方向、清晰实验和缺必要数据的任务。检查提问背景与默认假设，核对等待项目停在原轮次，其他任务仍能推进。
- 重启控制器，检查问题 ID、角色与历史。用 Markdown 跨项目回答，检查同名导出保护、重复导入和多条阻塞问题逐条解除。人工暂停应保持。
- 分别在模型调用和实验运行中回答，检查旧决定失效、原实验只结算一次。对照回答前后的研究笔记，确认实际方向变化。
- 独立评审可提问。未答普通问题不影响结题。核对自行解决原因、归档状态和长期上下文。

## 交接

按授权推送至 GitHub 后记录起止 SHA、分支、验证命令、CI 结果、运行 ID、脱敏数据和未验证项。仓库代码审查和研究结论评审各自独立。CI 只覆盖离线检查。
