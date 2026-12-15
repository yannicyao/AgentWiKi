# AgentWiKi

个人知识库。按主题在 [knowledge/](knowledge/) 阅读本人最新确认的有效成品。来源、草稿和发布依据单独存放，日常检索不显示内部版本历史。

## 使用 CLI

在仓库根目录运行。需要 Linux 或其他支持 `fcntl.flock` 的系统、Python 3.10+、SQLite 3.37+、Git 和 [Python 依赖](requirements.txt)。发布前请在本地 Git 仓库配置提交者身份。

```sh
python3 -m pip install -r requirements.txt
./kb --help
./kb reindex
./kb check
./kb search "内存模型" --topic CUDA
```

首次克隆或同步后运行 `./kb reindex`。重建需保留发布记录引用的 Git 历史。SQLite 索引位于 `_indexes/`，可以重新生成。没有正式发布的内容时，搜索返回空结果。

## 从原文到成品

1. 用 `./kb ingest` 接收选定的文件、网址、标准输入或仅有出处的资料。保存来源后即可停止。
2. 用 `./kb draft new` 或 `./kb draft edit` 取得工作稿路径，编辑正文、附件和取舍记录。
3. 用 `./kb prepare` 固定候选稿，`./kb review` 查看差异。本人在对话中确认该稿件后，由 Agent 记录确认依据并执行 `confirm`、`publish`。
4. 需要核对来源时使用 `history`、`trace` 或 `impact`。发现已核实的失效内容时使用 `event`。

完整示例见[命令行手册](design/CLI.md)。各命令均提供 `--help`、`--schema` 和 `--json`。

**发布范围**。发布会在本地 Git 保存正文、附件、确认依据、取舍以及本次引用的原始快照和来源记录。失效处理也会创建本地提交。工具不会自动推送。向远端同步前请检查提交历史中的资料和使用限制，尤其是原文及确认记录。

## 设计和验证

- [原则设计总纲](PRINCIPLES.md) · [目录设计](LAYOUT.md) · [数据模型](DATA_MODEL.md)
- [JSON 记录与 SQLite 索引](design/README.md) · [Agent 任务入口](AGENTS.md)

```sh
python3 design/test_design.py -v
python3 tests/test_cli.py -v
```

设计测试使用内存数据库，命令行测试使用独立的临时 Git 仓库。
