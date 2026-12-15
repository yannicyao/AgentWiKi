# AgentWiKi 命令行接口设计

以下用 `kb` 作为暂定命令名。示例展示未来的调用方式，当前仓库只提供[记录与索引设计](README.md)及其测试。

## 一篇文章如何入库并发布

例如，整理者拿到本人笔记后，先保留原稿，再准备可独立阅读的文章。示例中的 ID 和 `$DIGEST` 代表前面步骤返回的标识和稿件校验值。

```sh
kb ingest --file notes.md --kind original --title "实验笔记" --locator "本人笔记第 2 页" --scope "第 2 页全文" --json
kb draft new --topic CUDA --title "内存模型" --json
# 在返回的草稿目录里编辑 README.md、附件和取舍。取舍关联上一步的获取记录 G001。
kb prepare A001 --decisions decisions.json --purpose "说明测试条件" --json
kb review M001 --json
# 本人在对话中明确确认该候选稿后，Agent 记录依据并执行以下两步
kb confirm M001 --digest "$DIGEST" --evidence-file confirmation.txt --json
kb publish M001 --digest "$DIGEST" --json
kb search "内存模型" --topic CUDA
```

`prepare` 返回稿件 ID、摘要、预览位置、主要变更和缺口。审核结果独立保存。只有能查到本人对该摘要对应稿件的明确确认依据时，`publish` 才能成功。发布只更新本地知识库和必要的 Git 历史，远端推送单独处理。

### 对话确认

1. Agent 在对话里提供可阅读的具体候选稿、变更和疑点。本人明确同意发布该稿件后，Agent 保存必要的确认原文与对话定位。不要保存无关对话。
2. Agent 调用 `confirm`。工具读取确认依据，核对稿件 ID 和校验值，写入 `approval.json`。审核意见单独保存。确认依据应能指向这次明确授权，不能用审核通过或一般性同意代替。
3. Agent 调用 `publish`。工具重新计算正文、附件和取舍对应的[稿件摘要](README.md#稿件校验)，与候选稿及确认记录逐一比对。任何一项变化都要重新提交候选稿、取得确认。

工具可以校验记录是否齐备、稿件是否一致。对话中本人的真实意图由 Agent 核实，单靠文件中的 `owner` 字段无法验证身份。

## 接口范围

| 任务 | 调用形式 | 结果与边界 |
| --- | --- | --- |
| 获取后入库 | `kb ingest (--file PATH 或 --url URL 或 --stdin) …` | 三种输入选一。可传 `--source S001` 指向已有来源。返回来源 ID、获取 ID、快照 ID、是否复用和缺口。专用文档由 Agent 先获取再传文件 |
| 仅记出处 | `kb ingest --locator TEXT --gap TEXT --title TEXT --kind TYPE --scope TEXT` | 只有定位信息时保留缺口，快照 ID 为空 |
| 起草或修订 | `kb draft new --topic TOPIC --title TITLE` 或 `kb draft edit A001` | 返回可编辑位置和所依据的发布次序，修订时带入完整取舍 |
| 提交候选稿 | `kb prepare A001 --decisions FILE --purpose TEXT` | 校验正文、附件、来源和取舍，固定本次稿件。输入文件为取舍数组 |
| 核对候选稿 | `kb review M001` | 只读列出缺口和差异。另用 `kb review M001 --record FILE` 保存实际审核意见 |
| 记录确认 | `kb confirm M001 --digest HASH --evidence-file FILE` | 接收本人对这份候选稿的对话确认依据，返回确认记录位置 |
| 发布 | `kb publish M001 --digest HASH` | 成功发布后返回版本、入口和正文提交标识 |
| 查阅 | `kb search TEXT [--topic TOPIC]`、`kb show A001` | 只返回已确认的当前有效内容及其阅读路径。搜索标题、主题、别名和正文 |
| 审核 | `kb history A001`、`kb trace A001 --version v0.0.1`、`kb impact S001 --snapshot P001` | 只读查看发布次序、取舍、来源及受影响的稿件，保留当前工作区 |
| 失效或归档 | `kb event A001 --version VERSION --record FILE` | 校验影响范围与依据。局部失效时同步处理正文和附件，整篇失效或归档后关闭入口 |
| 检查与重建 | `kb check`、`kb reindex` | 前者只读报告冲突、缺失和引用错误。后者仅重建可丢弃的 SQLite 索引 |

每个命令应支持 `--help` 和 `--schema` 输出参数、必填条件、返回字段及错误类型。交互使用时默认输出简短文本。指定 `--json` 时标准输出只返回一个 JSON 对象，诊断信息另写到标准错误。

## 返回值与冲突

例如，重复获取同一来源中内容和范围均未变化的页面，成功时返回新的获取 ID。

```json
{"ok":true,"data":{"source_id":"S001","acquisition_id":"G002","snapshot_id":"P001","scope":"全文","reused":true,"gap":null},"warnings":[]}
```

如果确认后修改了正文或附件，发布必须停止。保留已发布版本和修改中的稿件，不占用新编号。

```json
{"ok":false,"error":{"code":"CONTENT_CHANGED","record":"M001","message":"稿件已变化，请重新准备候选稿并确认。"}}
```

退出码建议用 0 表示成功，2 表示输入缺失或格式错误，3 表示确认缺失或内容冲突，4 表示索引、文件或 Git 记录异常。检索无匹配时返回成功及空结果。索引过期须明确提示。

发布前核对稿件摘要、当前发布次序、失效记录及目标文件。发现并发修改时报告差异，避免覆盖用户文件。重试同一已发布稿件时返回原发布结果。中断时用稿件 ID 识别尚未完成的步骤，先[核对 Git 提交与发布记录](../LAYOUT.md#历史正文与附件)，完成前不暴露半成品。只处理本次发布涉及的文件，保留其他改动。
