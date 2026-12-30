# AutoReasearch

- 保留 Python 3.14、uv、Ruff、mypy strict、pytest。优先标准库，行宽 120。
- src/main.py 管理研究状态，src/agents.py 负责模型协议，src/runner.py 负责实验隔离。
- 模型生成的实验代码只能交给隔离 Runner。评审使用独立会话。保留原始证据和失败记录。
- 私有项目放在 .lab/ 下，不提交数据、凭据或运行日志。
- 检查保持只读，pre-commit 只检查 staged snapshot。提交前执行以下命令。

```bash
uv run --locked python scripts/check.py
uv run --locked python src/main.py
```
