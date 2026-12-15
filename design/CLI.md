# AgentWiKi 命令行接口设计

从仓库根目录执行 `./kb`。在其他目录使用时，可在子命令前加 `--root <知识库根目录>`，输入文件相对路径也以该根目录为准。安装与首次使用见[项目说明](../README.md)。

## 一篇文章如何入库并发布

下面示例假设已有 notes.md 原稿。把示例 ID 换成本次返回的值。先准备候选稿，完成本人确认后再执行第二组命令。

```sh
./kb ingest --file notes.md --kind original --title "实验笔记" --locator "本人笔记第 2 页" --scope "第 2 页全文" --json
./kb draft new --topic CUDA --title "内存模型" --json
# 按返回的路径编辑 README.md、assets/ 和 decisions.json
# 取舍关联上一步的获取记录 G001
./kb prepare A001 --purpose "说明测试条件" --json
./kb review M001 --json
```

工作稿位于 `drafts/work/`。用 Markdown 一级标题作为正文首行，取舍文件填写[记录示例](README.md#获取与取舍示例)中 `decisions` 对应的数组。也可以通过 `--decisions FILE` 导入一份外部数组。导入后以工作稿中的取舍为准。每次准备生成独立的候选稿目录，修改请回到工作稿后重新执行 `prepare`。

本人在对话中确认具体候选稿后，Agent 将必要的确认原文和定位写入 confirmation.txt，并把 `DIGEST` 设为 `prepare` 返回的完整校验值。

```sh
./kb confirm M001 --digest "$DIGEST" --evidence-file confirmation.txt --json
./kb publish M001 --digest "$DIGEST" --json
./kb search "内存模型" --topic CUDA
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
| 获取后入库 | `./kb ingest (--file PATH 或 --url URL 或 --stdin) …` | 添加 `--scope TEXT` 指明实际取得范围。新来源提供 `--title` 和 `--kind`，标准输入另需 `--locator`。可传 `--source S001` 指向已有来源。返回来源 ID、获取 ID、快照 ID、是否复用和缺口。专用文档由 Agent 先获取再传文件 |
| 仅记出处 | `./kb ingest --locator TEXT --gap TEXT --title TEXT --kind TYPE --scope TEXT` | 只有定位信息时保留缺口，快照 ID 为空 |
| 起草或修订 | `./kb draft new --topic TOPIC --title TITLE` 或 `./kb draft edit A001` | 返回可编辑位置和所依据的发布次序，修订时带入完整取舍 |
| 提交候选稿 | `./kb prepare A001 --decisions FILE --purpose TEXT` | 校验正文、附件、来源和取舍，固定本次稿件。输入文件为取舍数组 |
| 核对候选稿 | `./kb review M001` | 只读列出缺口和差异。另用 `./kb review M001 --record FILE` 保存实际审核意见 |
| 记录确认 | `./kb confirm M001 --digest HASH --evidence-file FILE` | 接收本人对这份候选稿的对话确认依据，返回确认记录位置 |
| 发布 | `./kb publish M001 --digest HASH` | 成功发布后返回版本、入口和正文提交标识 |
| 查阅 | `./kb search TEXT [--topic TOPIC]`、`./kb show A001` | 只返回已确认的当前有效内容及其阅读路径。搜索标题、主题、别名和正文 |
| 审核 | `./kb history A001`、`./kb trace A001 --version v0.0.1`、`./kb impact S001 --snapshot P001` | 只读查看发布次序、取舍、来源及受影响的稿件，保留当前工作区 |
| 失效或归档 | `./kb event A001 --version VERSION --record FILE` | 校验影响范围与依据。局部失效时同步处理正文和附件，整篇失效或归档后关闭入口 |
| 检查与重建 | `./kb check`、`./kb reindex` | 前者只读报告冲突、缺失和引用错误。后者仅重建可丢弃的 SQLite 索引 |

每个命令支持 `--help` 和 `--schema`。后者提供参数、必填条件、返回字段和退出码。搜索和阅读默认输出文本，其他操作默认输出格式化 JSON。指定 `--json` 时标准输出只返回一个 JSON 对象，诊断信息另写到标准错误。

## 失效处理

`event` 的输入文件只需提供以下四个字段。工具补全时间、版本、事件次序和校验值。

```json
{"kind":"partial","affected":"测试条件第 2 段","reason":"测试环境已变","evidence":"复测记录第 3 项"}
```

```sh
./kb event A001 --version v0.0.1 --record event.json --remove-text paragraph.txt
```

`partial` 需要一个只包含待移除段落的 UTF-8 文件，匹配时以空行分段，必须唯一。可重复传入 `--remove-asset assets/文件名` 移除相关附件。整篇失效使用 `invalid`，归档使用 `archive`，均无需段落文件。失效操作不增加文章版本号。后续替代内容仍需重新确认。

## 返回值与冲突

例如，重复获取同一来源中内容和范围均未变化的页面，成功时返回新的获取 ID。

```json
{"ok":true,"data":{"source_id":"S001","acquisition_id":"G002","snapshot_id":"P001","scope":"全文","reused":true,"gap":null},"warnings":[]}
```

如果确认后修改了正文或附件，发布必须停止。保留已发布版本和修改中的稿件，不占用新编号。

```json
{"ok":false,"error":{"code":"CONTENT_CHANGED","message":"稿件已变化，请重新准备候选稿并确认。"}}
```

退出码用 0 表示成功，2 表示输入缺失或格式错误，3 表示确认缺失或内容冲突，4 表示索引、文件或 Git 记录异常。检索无匹配时返回成功及空结果。索引过期须明确提示。

发布前核对稿件摘要、当前发布次序、失效记录及目标文件。发现并发修改时报告差异，避免覆盖用户文件。重试同一已发布稿件时返回原发布结果。中断时用稿件 ID 识别尚未完成的步骤，先[核对 Git 提交与发布记录](../LAYOUT.md#历史正文与附件)，完成前不暴露半成品。只处理本次发布涉及的文件，保留其他改动。

若在本地 Git 更新途中意外退出，工具会在 Git 目录中保留恢复记录。重试原命令即可继续。若提示文件或暂存区存在冲突，请先核对变动。使用 `./kb check` 校验历史，使用 `./kb reindex` 重建过期或丢失的索引。

**使用边界**。网页采集保存指定 HTTP(S) 地址的响应，动态渲染或需登录的页面请先取得原文，再用文件方式入库。记录以 UTF-8 保存，原文和附件按原始字节处理。写操作会重新校验资料并重建索引，当前实现适合个人规模的资料库。
