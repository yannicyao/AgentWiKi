# AgentWiKi 管理工具设计

依据[原则总纲](../PRINCIPLES.md)、[数据模型](../DATA_MODEL.md)和[目录设计](../LAYOUT.md)。使用 [Python CLI](../kb) 管理资料，命令示例见[操作手册](CLI.md)。

以一篇 CUDA 笔记为例，收集后先有来源 S001 和获取记录 G001。整理者在稿件 M001 里写明哪些段落采用了 G001。本人确认并发布后，读者只需打开 `knowledge/CUDA/内存模型/README.md`。审核者可以从发布记录追溯到 M001、G001 和原文位置。

## 文件记录

管理工具将结构化记录写入独立的 UTF-8 JSON 文件，正文和附件沿用现有目录。每条记录都有格式号 `format_version` 和类型 `record`。格式号随数据结构演进，与文章的发布次数分开。[字段定义](records.schema.json)给出必填项、可选项与取值范围。可选值缺失时省略字段，时间包含时区。

以下路径相对于对应的来源目录或文章管理目录。尖括号表示实际标识。

| 文件 | 类型 | 内容与关联 |
| --- | --- | --- |
| `source.json` | source | 来源的稳定 ID、名称、类型、提供者和已知限制 |
| `acquisitions/<获取ID>.json` | acquisition | 每次获取的时间、路径、原始范围、对应快照和缺口 |
| `snapshots/<快照ID>/snapshot.json` | snapshot | 实际覆盖范围、同目录内原始文件的相对路径和文件 SHA-256 |
| `article.json` | article | 文章 ID、主题、别名和当前 README 的仓库相对路径 |
| `drafts/<稿件ID>/manuscript.json` | manuscript | 候选稿标题、整理目的、所依据的发布次序、完整取舍数组及摘要 |
| `drafts/<稿件ID>/reviews/<审核ID>.json` | review | 审核意见，绑定稿件 ID 和摘要 |
| `drafts/<稿件ID>/approval.json` | approval | 本人[对话确认](CLI.md#对话确认)的依据、时间、稿件 ID 和摘要 |
| `releases/<版本>/release.json` | release | 发布次序、稿件 ID、发布时间、完整 Git 提交标识和当时的正文路径 |
| `events/<版本>/<事件序号>.json` | event | 局部失效、整篇失效或归档的范围、理由、证据和时间 |

在 `drafts/work/` 编辑正文、附件和取舍。工具用 `base.json` 记录起草时的版本、失效事件序号及入口，用 `prepared.json` 跟踪最近一次准备的候选稿、取舍和来源校验值。准备后会生成独立的候选稿目录，包含 `README.md`、可选的 `assets/` 和管理记录。

正式发布时将定稿的 `manuscript.json`、`approval.json` 及已有的 `reviews/` 一并归入对应的发布目录。每版都有完整取舍，旧版正文与附件从 Git 取回。首次起草的 `base_seq` 为 0，修订时填写所依据的实际发布次序。只有进入候选阶段才要求全部字段齐备。

### 获取与取舍示例

以下两条记录展示一次获取如何关联到两处取舍。示例中的摘要仅用于展示格式。

```json
{
  "format_version": 1,
  "record": "acquisition",
  "acquisition_id": "G001",
  "source_id": "S001",
  "acquired_at": "2026-12-15T09:00:00+08:00",
  "locator": "本人实验笔记，第 2 页",
  "original_scope": "第 2 页完整记录",
  "snapshot_id": "P001"
}
```

```json
{
  "format_version": 1,
  "record": "manuscript",
  "manuscript_id": "M001",
  "article_id": "A001",
  "base_seq": 0,
  "title": "内存模型",
  "editor": "agent",
  "prepared_at": "2026-12-15T09:10:00+08:00",
  "purpose": "说明测试适用范围",
  "digest": "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc",
  "decisions": [
    {"acquisition_id": "G001", "source_location": "第 1 段", "action": "keep", "target": "适用范围第 1 段", "reason": "保留验证环境"},
    {"acquisition_id": "G001", "source_location": "第 2 段", "action": "omit", "reason": "安装步骤另有说明"}
  ]
}
```

- 同一来源按原始文件校验值和实际覆盖范围复用快照。只看到摘要时写明缺口。没有快照时必须填写 `gap`。获取记录和稿件 ID 在各自类型内全库唯一，快照 ID 在所属来源内唯一。
- 一处取舍关联一次获取。多份证据指向同一处结论时重复使用相同的 `target`。保留、压缩、合并对应 `keep`、`condense`、`merge`。略去用 `omit` 且不填目标。补充、纠错和推断用 `add`、`correct`、`infer`，同时注明提出者。

### 稿件校验

- 摘要绑定具体稿件。将去掉 `digest` 的稿件记录与文件清单组成对象 `{manuscript, files}`。清单按稿件目录内相对路径的 UTF-8 字节排序，每项为 `[路径, 文件原始字节的 SHA-256 小写十六进制值]`，覆盖 `README.md` 和 `assets/` 下的全部附件。对象按键排序、中文原样、无额外空白、UTF-8 编码后计算 SHA-256。审核和确认记录独立保存，避免循环计算。
- 发布前重算摘要，检查基础版本、来源和待写路径是否变化。局部失效后，使用原稿件记录和剔除失效部分后的阅读文件，按同一算法计算事件的 `read_digest`。失效处理只移除或标明失效内容，新增结论仍须本人确认。

## SQLite 索引

[建表脚本](index.sql)仅用于新的索引库。目标路径为 `_indexes/agentwiki.sqlite`。除了以下三组业务表，`cache_state` 用文件路径、大小和时间戳分别检查查阅与管理索引是否过期。

| 用途 | 表 | 约束 |
| --- | --- | --- |
| 原始材料 | `sources`、`snapshots`、`acquisitions` | 同来源同内容同范围只存一份快照，不能引用其他来源的快照 |
| 文章与依据 | `articles`、`aliases`、`manuscripts`、`decisions` | 阅读路径唯一，别名和取舍由数组展开，取舍按数组顺序从 1 编号 |
| 确认与查阅 | `reviews`、`approvals`、`releases`、`events`、`reading` | 确认绑定稿件与摘要。每篇按次序发布，同一稿件只发布一次。阅读缓存对应最新发布和事件 |

**日常检索**只返回 `current_articles` 中的文章。按别名查找时用文章 ID 关联 `aliases`。视图不包含内部版本号。它先定位每篇最新发布版，再核对缓存的发布次序、事件序号和摘要。归档、整篇失效或缓存不匹配时不返回该篇。局部失效时，工具先更新有效正文，再写入校验通过的缓存。工具须区分索引过期与确实没有匹配文章。

**追溯与影响分析**读取 `trace`。下例列出使用某一快照的全部稿件，未发布稿件的版本为空。复核删减时去掉最后的动作过滤条件。

```sql
SELECT article_id, manuscript_id, version, source_location, target
FROM trace
WHERE source_id = :source AND snapshot_id = :snapshot AND action <> 'omit';
```

### 重建与检查

1. 校验文件格式、标识、路径、内容摘要和引用。仓库内路径不得越过约定目录。核对发布提交、历史路径和确认依据。指出具体缺失文件或字段。
2. 在临时数据库启用外键并执行建表脚本。先导入来源、快照、获取记录及文章，再导入稿件、取舍、审核与确认。按文章发布次序导入发布记录，再按版本内顺序导入事件。
3. 从当前阅读目录核验并生成 `reading`。无事件时序号为 0。完整失效或归档时不生成阅读缓存。检查外键及当前入口后替换旧索引。失败时保留原文件和上一次索引，报告过期，避免将旧结果当作当前内容。

SQLite 负责关系和次序约束。确认的真实性、Git 提交是否存在、文件内容是否匹配，以及缓存是否落后于磁盘都要由工具另行核对。

## 验证

运行 `python3 design/test_design.py -v` 校验记录、表约束和两个视图。运行 `python3 tests/test_cli.py -v` 在独立的临时 Git 仓库中测试实际命令。两组测试都不会向当前知识库写入样例。
