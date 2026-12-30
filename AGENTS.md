# AutoResearch

- 保留 Python 3.12、uv、Ruff、mypy strict、pytest。优先标准库，行宽 120。
- src/main.py 管理研究状态，src/agents.py 负责模型协议，src/runner.py 负责容器和快照，src/shell.py 只在容器内运行，src/evidence.py 管理证据视图。
- 模型生成的实验代码只能交给隔离 Runner。评审使用独立会话。保留原始证据和失败记录。
- 私有项目放在 .lab/ 下，不提交数据、凭据或运行日志。
- 检查保持只读，pre-commit 只检查 staged snapshot。提交前执行以下命令。

```bash
uv run python scripts/check.py
uv run python src/main.py
```

## 开发交接

先读 [开发任务与验收](docs/DEVELOPMENT.md)，再按需查阅 [目标架构](docs/ARCHITECTURE.md)。从当前 main 继续，先验证真实闭环。按用户指定的范围推进，优先处理影响实验可信度的问题。README 只描述已经可用的行为。

完成一个可验收的改动后，按用户授权推送到 GitHub，保留提交 SHA、验证命令、实际结果与未覆盖项，便于独立审查。研究实验的 Reviewer 和仓库代码审查是两件独立的事。
