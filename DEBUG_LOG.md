# DEBUG_LOG

公开评测第一轮初始 **7.00 / 22.00**，修复后 **22.00 / 22.00**。
下面按“先看到什么、怎么怀疑、怎么证实、改哪一行、怎么防止复发”记录问题：
第 1–7 节是第一轮的 7 个根因，第 8–11 节是第一轮自检补修，第 12–14 节是第二轮反馈的三类问题。

> 复现实验的统一做法：`starter` 下 `python -m kbqa.rebuild` 重建，起服务后跑
> `python eval/run_eval.py --base-url http://127.0.0.1:8000 --questions eval/public_questions.jsonl`。
> 修复前的红色证据是用 `git stash push -- kbqa .cache/index.json` 退回旧代码、
> 再跑新增的回归测试得到的（测试文件本身不 stash）。
> 第二轮没有提供数据包，第 12–14 节用自造的 `data/pos.db` 与 `knowledge_base/` 复现，
> 通过 `DATA_DIR`/`KB_DIR`/`VAR_DIR` 指向临时目录，起服务后用 HTTP 验证。

---

## 1. 知识库里的 `.txt` / `.html` 根本没被加载

| 项 | 内容 |
|---|---|
| 现象 | 初始评测 R03（Super Souper 营业时间，文档是 `.html`）与 R05（外卖退款时限，文档是 `.txt`）失败；重建日志里只有 25 篇文档。 |
| 假设 | 先怀疑检索打分或元数据过滤把文件排掉了；但两题的金标文档格式恰好是 `.html`、`.txt`，于是改查“文件是否进入索引”。 |
| 验证 | 初始重建输出：`索引完成：25 篇文档，25 个片段`。而 `knowledge_base/` 里实际有 35 个带 `KB-` 编号的文件。读 `load_knowledge_base()` 发现遍历时先按后缀白名单过滤，`.txt`/`.html` 在进入 `load_document()` 前就被跳过了。 |
| 根因 | `starter/kbqa/loader.py:13`：`SUPPORTED_SUFFIXES = {".md", ".markdown"}`。`load_document()` 里其实已经写好了 txt 的 GBK/UTF-8 解码和 html 的可见正文解析，只是永远走不到。 |
| 修复 | `e9b5072 fix(loader): 支持 .txt/.html 知识库文件`，白名单加入 `.txt`、`.html`、`.htm`。 |
| 回归测试 | `tests/test_regressions.py::test_loader_reads_txt_and_html`。修复前：`assert {'KB-901'} == {'KB-901', 'KB-902', 'KB-903'}`，txt/html 两篇确实没读到。修复后通过。 |

## 2. 索引缓存键与知识库内容无关，换库后一直复用旧索引

| 项 | 内容 |
|---|---|
| 现象 | 只修后缀白名单后，重建日志仍可能是旧的 25 篇；`starter/.cache/index.json` 是提交进仓库的，`load_index()` 命中缓存就不重建。 |
| 假设 | 缓存键只算了三个版本号，没算知识库内容，所以“文档变了、键没变”。 |
| 验证 | 构造两个内容不同的临时知识库，分别调用 `content_key()`，得到完全相同的结果：`8651fac326e2...`；同样的哈希也出现在初始重建日志的“缓存键”里。 |
| 根因 | `starter/kbqa/index.py:23-27`：`content_key(kb_dir)` 的 `kb_dir` 参数没被使用，只哈希 `INDEX_VERSION|CHUNKER_VERSION|TOKENIZER_VERSION`。 |
| 修复 | `1ab2af8 fix(index): 缓存键纳入知识库内容，并按片段去重`。把每个受支持文件相对路径和字节内容一起写入哈希，知识库一改缓存自动失效。 |
| 回归测试 | `test_content_key_tracks_knowledge_base_changes`。修复前：两个不同目录返回同一个 `8651fac3...`，断言失败。修复后不同。 |

## 3. 建索引时按 `doc_id` 去重，一篇文档只剩最后一个片段

| 项 | 内容 |
|---|---|
| 现象 | 初始重建输出 `25 篇文档，25 个片段`，文档数与片段数完全相同，明显不可能是切块后的结果。 |
| 假设 | 切块器本身可能没切；但读 `chunk_documents()` 可见它会按标题/长度切多块，且注释明确“不丢尾巴”。 |
| 验证 | 用一篇含 5 个章节的临时文档，`chunk_documents()` 得到 5 块，`build_index()` 后只剩 1 块（`KB-910#5`，恰好是最后一块）。 |
| 根因 | `starter/kbqa/index.py:161`：`{chunk.doc_id: chunk for chunk in ...}` 用 `doc_id` 当字典键，后一块覆盖前一块。 |
| 修复 | 同一提交 `1ab2af8`，改为按 `chunk.chunk_id` 去重；重建后为 35 篇文档、186 个片段。 |
| 回归测试 | `test_index_keeps_every_chunk`。修复前：`assert 1 == 5`。修复后 `len(index.chunks) == len(chunk_documents(...))`。 |

## 4. 中文分词只按空白切，整句变成一个词（检索最大的根因）

| 项 | 内容 |
|---|---|
| 现象 | 修完前三个问题后分数只到 16/22。剩余 R01/R04/R05/R13/R15 的 top-5 是**完全相同的一组文档**：`KB-001, KB-003, KB-062, KB-020, KB-021`，像是零命中后的兜底填充。R11 也漏掉了真正的金标 `KB-028`。 |
| 假设 | 先怀疑 `retriever.py` 的兜底/元数据过滤写错；后来发现失败题目全是**不含空格的中文问句**，而通过的中文题要么含英文/空格，要么能靠别名表命中。于是转向分词。 |
| 验证 | 直接调用 `tokenize()`：`tokenize("外卖订单多久内可以申请退款")` 返回 `['外卖订单多久内可以申请退款']`——整句一个 token；文档侧同样按空白切，问句和正文几乎不可能有相同 token，BM25 得分为空，只能走兜底。这正是“该搜到的文档搜不到”的直接原因。 |
| 根因 | `starter/kbqa/tokenizer.py` 的 `tokenize()` 只有 `normalise(text).split()`。中文没有空格，等价于不分词。 |
| 修复 | `d31d2a2 fix(tokenizer): 中文按二元组切词，英文数字整段切`。连续汉字切成相邻二元组（单字成段时保留单字），英文/数字整段保留；同时把 `TOKENIZER_VERSION` 升到 `tokenizer-3`，强制旧缓存失效。 |
| 回归测试 | `test_chinese_query_finds_document`。修复前：`assert scores` 失败（`{}`，一个片段都没命中）。修复后中文问句能在索引里命中金标文档。 |

## 5. `/api/health` 的 `kb_docs` 数的是目录文件数，不是入索引文档数

| 项 | 内容 |
|---|---|
| 现象 | 初始 `/api/health` 报 `kb_docs = 36`，重建日志却是 25 篇文档；评测 N01 失败。 |
| 假设 | 数字应等于实际进入索引的文档数；36 比 35 多出来的应该是 `knowledge_base/README.md` 这类没有 KB 编号的文件。 |
| 验证 | 数 `knowledge_base/` 下全部文件为 36 个；带 `KB-` 编号且格式受支持的文档为 35 篇。`load_knowledge_base()` 会跳过 README（日志有“跳过没有 KB 编号的文件：README.md”）。 |
| 根因 | `starter/kbqa/service.py` 的 `health()` 使用 `sum(1 for path in kb_dir.rglob("*") if path.is_file())`，把说明文件也算成文档。 |
| 修复 | `b0ebed2 fix(health): kb_docs 按实际入索引文档数统计`，改为 `len(self.index.docs_meta)`。没有用“排除 README 文件名”的写法——换一套知识库后文件名不可假设。 |
| 回归测试 | `test_health_kb_docs_counts_indexed_documents`。修复前：`assert 36 == 32`（旧代码数全部文件；期望值由带 KB 编号的文件动态算出）。修复后：`35 == 35`。 |

## 6. 清洗去重按 `order_id` 判重，误删同一订单的不同商品行

| 项 | 内容 |
|---|---|
| 现象 | 初始清洗台账 `6_duplicate_row = 429`、`kept_rows = 17839`；评测要求 `valid_sales_rows = 18168`，M01 等指标全部偏小。 |
| 假设 | 429 条重复远多于“真实重复行”的量级；同一订单多商品在本数据里很常见，怀疑把合法多行订单当重复删了。 |
| 验证 | 生成 3 行样例：同一 `order_id` 的两行不同 `product_id` + 一行完全重复。旧逻辑保留 1 行、删 2 行；期望保留 2 行、删 1 行。读代码可见 `key`（七个规范化字段）已经算出来了，却没用它判重。 |
| 根因 | `starter/kbqa/cleaning.py:141-146`：`if order_id in seen / seen.add(order_id)`，丢弃了刚构造好的七字段 `key`。KB-001 §3.6 要求七个字段完全一致才算重复。 |
| 修复 | `2507e00 fix(cleaning): 按七字段判重，保留合法多明细订单`。改为 `if key in seen / seen.add(key)`；重建后 `6_duplicate_row = 100`、`kept_rows = 18168`。 |
| 回归测试 | `test_cleaning_keeps_multi_item_orders`。修复前：`assert len(kept) == 2` 失败（实际 1）。修复后通过。 |

## 7. 汇总指标的 SQL 口径与 KB-001 §4 不一致

| 项 | 内容 |
|---|---|
| 现象 | M01/M02/M03/M06 失败：净营业额、退款金额、订单数、客单价、销量都对不上。例如 M01 期望 `net_revenue 157717`、`refund 711`、`orders 4286`、`aov 36.8`、`qty 6572`。 |
| 假设 | 清洗修好后数字仍不对，说明聚合口径有问题；对照同一文件里已正确的 `daily_metrics()` SQL 找差异。 |
| 验证 | 旧 SQL 的四个偏差：`SUM(amount_cents)` 且 `is_refund = 0`（净营业额漏掉退款负数）；`refund_amount` 直接写死 `0`；`COUNT(*)` 数明细行而不是订单；`SUM(qty)` 只算销售行。用 3 行样例（销售 38+20、退款 -5）验证：旧结果 `net 58.0 / refund 0 / orders 3 / aov 19.33 / qty 3`，按 KB-001 应为 `net 53.0 / refund 5.0 / orders 1 / aov 53.0 / qty 2`。 |
| 根因 | `starter/kbqa/tools.py` 的 `query_metrics()`：聚合 SQL 与 KB-001 §4 不符。 |
| 修复 | `a663ffe fix(metrics): 净营业额/退款/订单数/销量按 KB-001 口径`。净营业额 = 销售行金额 + 退款行金额（退款为负）；退款金额 = 退款行绝对值之和；订单数 `COUNT(DISTINCT order_id)` 仅销售行；销量 = 销售 `qty` − 退款 `qty`；客单价 = 净营业额 ÷ 订单数。 |
| 回归测试 | `test_summary_metrics_follow_kb001`。修复前：`assert result["net_revenue"] == 53.0` 失败（实际 58.0）。修复后全部字段通过。 |

---

## 8. 日期参数校验放过了非 `YYYY-MM-DD` 写法（自检补修）

| 项 | 内容 |
|---|---|
| 现象 | 三轮自检时发现：`start=20260601`、`start=2026-W23-1` 返回 200 和全 0 数据，而不是像 `2026-6-1` 那样返回 400。 |
| 假设 | 参数校验只调了 `date.fromisoformat()`；Python 3.11+ 还接受紧凑日期和 ISO 周日期。 |
| 验证 | 起服务逐个请求：`2026-13-01` → 400、`2026-6-1` → 400，但 `20260601`、`2026-W23-1` → 200；`2026-W23-1` 与库里的 `2026-06-01` 字符串比较不相等，所以静默返回 0。 |
| 根因 | `starter/kbqa/server.py` 的 `_bad_date()`：只做 `date.fromisoformat()`，没有先按契约要求的 `YYYY-MM-DD` 卡格式。 |
| 修复 | `fix(server): 日期参数严格按 YYYY-MM-DD 校验`，先过 `^\d{4}-\d{2}-\d{2}$` 再解析日历合法性。 |
| 回归测试 | `test_dates_must_be_yyyy_mm_dd`。修复前：`assert 200 == 400`（`20260601`）。修复后四种非法写法全部 400，合法日期仍 200。 |

---

## 9. 清洗假定源库所有列都是字符串（换数据验证补修）

| 项 | 内容 |
|---|---|
| 现象 | 用一份自造的 `data/pos.db`（`qty` 存 INTEGER、`order_id` 存 INTEGER、`amount` 存 REAL）跑 `python -m kbqa.rebuild`，直接抛 `AttributeError: 'int' object has no attribute 'strip'`，重建中断、`var/clean.db` 都没生成。 |
| 假设 | 现有 `data/pos.db` 把这些列导成 TEXT 才一直没暴露；清洗代码里的 `(value or "").strip()` 只在字符串上成立。 |
| 验证 | 复现的报错栈指向 `cleaning.py` 的 `parse_qty()`；同样写法还出现在 `parse_date()`、`parse_amount()`、`normalise_id()` 以及 `clean_rows()` 里的 `order_id`/`payment`。再把维表编号改成小写/数值，`stores`、`products` 与清洗表的编号类型也会对不上。 |
| 根因 | `starter/kbqa/cleaning.py`：规范化函数默认入参是 `str`，没有做类型归一；维表插入时也没按 KB-001 §2.1 规范化编号。 |
| 修复 | `fix(cleaning): 兼容源库的数值列类型`，新增 `_text()` 统一转字符串；`build_clean_db()` 插入维表前也用 `normalise_id()` 规范化编号。 |
| 回归测试 | `test_cleaning_accepts_native_column_types`。修复前：`AttributeError: 'float' object has no attribute 'translate'`。修复后：`kept_rows=1`、金额 `3800` 分。 |

---

## 10. 元数据过滤把候选池压到 `top_k` 以下（换库验证补修）

| 项 | 内容 |
|---|---|
| 现象 | 自造了一个只有 5 个片段的知识库（其中 1 篇是被取代的旧版本），`POST /api/retrieve {"top_k": 5}` 只返回 4 条；`top_k` 等于片段总数时同样少一条。 |
| 假设 | 契约 §4 只允许在“索引里的片段总数不足 `top_k`”时少给；这里片段总数够，说明过滤发生在取数之后。 |
| 验证 | 读 `Retriever.search()`：`_eligible()` 会先把已废止文档从 `allowed` 里剔掉，补齐逻辑只在 `allowed` 内找片段，被排除的片段永远补不进来。真实知识库里恰好有 4 篇被取代的旧版本，所以 `top_k=186` 时只返回 182 条。 |
| 根因 | `starter/kbqa/retriever.py` 的 `search()`：补齐只在过滤后的集合里做，没有兜底。 |
| 修复 | `fix(retriever): 过滤后仍保证返回 top_k 条`，在原有补齐之后再加一层：从被排除的片段里按分数补满，标记为 `padded`（问答链路不用它作答），最后统一按分数降序。 |
| 回归测试 | `test_retrieve_fills_top_k_when_old_version_filtered`。修复前：`assert 1 == 2`（只返回现行版本那 1 条）。修复后：2 条且分数降序。真实库 `top_k=186` → 186 条。 |

---

## 11. 问句点名版本时，旧版本被时效过滤挡在答案之外（自检补修）

| 项 | 内容 |
|---|---|
| 现象 | 拿知识库里的标题逐篇检索时，`会员储值政策 v1`、`退款政策 v1`、`指标口径手册 v2` 这三篇查自己的标题都进不了 top-5；问「退款政策 v1 多久内可以退款」返回的是现行版。 |
| 假设 | 时效过滤把 `superseded_by` 的文档一律排除，没有看问句里是否点名了那个版本。 |
| 验证 | `search()` 返回的 `filtered` 里有 `KB-012：该版本自 … 起已被 KB-013 取代`；把 `historical=True`（不过滤）后 v1 立刻排第一（KB-012 53.44 vs KB-013 21.21）。说明问题在过滤，不在打分。 |
| 根因 | `starter/kbqa/retriever.py` 的 `search()`：是否过滤只看 `wants_historical()`（“以前/旧版”这类词），`v1`/`v2` 这种显式版本号认不出来。 |
| 修复 | `fix(retriever): 问句点名版本时优先该版本`：从问句里取 `v\d+`，标题里含该版本的文档不参与时效过滤，并在打分时加权（`VERSION_BOOST`）。 |
| 回归测试 | `test_version_mentioned_in_query_wins`。修复前：`assert True is False`（v1 只是补位片段 `padded=True`，问答链路不会拿它作答）。修复后 v1 被真正选中且排第一；没点名版本时现行版仍排第一。 |

---

## 第二轮：根据反馈补修

## 12. 金额为 0 的明细被当成销售行

| 项 | 内容 |
|---|---|
| 现象 | 第二轮反馈：数据里 `amount` 为 `0.00`、`¥0.00`、`0` 的明细被算进了 `valid_sales_rows`；汇总的订单数、销量偏大；只有这类明细的日期被算成“有订单”，客单价返回 `0` 而不是 `null`。 |
| 假设 | 清洗只按“金额是否为空”剔除，0 元能通过；而 `is_refund` 用 `cents < 0` 判定，0 元被归进 `is_refund=0`，所有“销售行”相关的 SQL 就把它当成了销售。 |
| 验证 | 自己造 `pos.db`：一条 38 元销售、一条 -5 元退款、三条 0 元（`¥0.00`、`0`、`0.00`，两条在同一天、一条独占一天）。重建后 `valid_sales_rows=5`（应为 2）、`orders=2`（应为 1）、`qty=6`（应为 1）；`daily` 里 6-02、6-03 的 `orders=1`、`aov=0.0`（应为 `0` 与 `null`）。 |
| 根因 | `starter/kbqa/tools.py` 的 `valid_sales_rows()` 与各指标 SQL 都用 `is_refund=0` 代表销售行；`starter/kbqa/cleaning.py` 把 0 元归为 `is_refund=0`。KB-001 §4 定义销售行是 `amount > 0`、退款行是 `amount < 0`，0 元两者都不是。 |
| 修复 | `fix(cleaning): 0 元明细不再算作销售行`：指标 SQL 一律按 `amount_cents` 的符号判类；`valid_sales_rows` 加 `amount_cents <> 0`；清洗台账的销售行/退款行数也按符号统计。 |
| 回归测试 | `test_zero_amount_rows_kept_but_not_sales`、`test_zero_amount_rows_do_not_count_in_metrics`。修复前：`assert 3 == 1`（销售行数）、`assert 3 == 1`（`valid_sales_rows`）。修复后自造数据端到端 15 项全绿。 |

## 13. `doc_id` 取了文件头，而不是文件名

| 项 | 内容 |
|---|---|
| 现象 | 第二轮反馈：文件名以 `KB-074` 开头、文件头写着 `doc_id: KB-047` 的通知，检索命中时返回的 `doc_id` 是 `KB-047`。 |
| 假设 | 加载文档时优先读了 front matter 的 `doc_id`。 |
| 验证 | 自造 `KB-074_临时通知.md`（文件头写 `doc_id: KB-047`），`load_knowledge_base()` 返回的 doc_id 是 `KB-047`；起服务检索“临时通知 提前闭店”，第一条的 `doc_id` 也是 `KB-047`。 |
| 根因 | `starter/kbqa/loader.py` 的 `load_document()`：`str(meta.get("doc_id") or match.group(1))`，文件头优先。契约开头的约定是“`doc_id` 指知识库文件名开头的编号”。 |
| 修复 | `fix(loader): doc_id 以文件名开头的编号为准`：必须有 `KB-` 开头的文件名，忽略 front matter 里的 `doc_id`。 |
| 回归测试 | `test_doc_id_comes_from_filename`。修复前：`assert ['KB-047'] == ['KB-074']`。修复后端到端返回 `KB-074`，且结果里不再出现 `KB-047`。 |

## 14. 问“过去某个时间”的规定时，没有取当时生效的那一版

| 项 | 内容 |
|---|---|
| 现象 | 第二轮反馈：“2026年5月的时候外卖订单的退款期限是多久”前 5 条里没有 KB-012；“2026年6月的时候充500送多少”没有 KB-010。 |
| 假设 | `/api/retrieve` 的检索一律用“今天”（2026-09-01）判断文档是否生效，已废止的版本被过滤；问句里写的时间没有参与判定。 |
| 验证 | 自造三个版本：v1（2026-01-01 生效，被 v2 取代）、v2（2026-07-01 生效，被 v3 取代）、v3（2026-08-01 生效）。问“2026年5月…退款期限”时 v1 只是 `padded=True` 的补位片段（问答链路不会拿它作答），问“今年7月…”时 v2 同样只是补位；直接调 `parse_time()` 能看到问句对应 `as_of=2026-05-31 / 2026-07-31`。 |
| 根因 | `starter/kbqa/retriever.py` 的 `search()`：`as_of = as_of or self.today`，没有把问句里的时间解析成判定时点。问答链路有计划器传 `as_of`，`/api/retrieve` 没有。 |
| 修复 | `fix(retriever): 按问句里的时间取当时生效的版本`：`as_of` 缺省时用 `parse_time(query, today).as_of`，复用已有的时间解析。 |
| 回归测试 | `test_past_time_query_picks_old_version`、`test_past_time_query_picks_version_even_if_superseded_later`。修复前：`assert True is False`（旧版本只被补位）。修复后两例都取到当时有效的版本；真实知识库上三条反馈问句分别命中 KB-012、KB-010、KB-013。 |

---

## 第二轮自检记录

补完上面三类问题后又做了三轮自检：

1. **静态一致性**：把 `tools.py` 里所有指标 SQL 过了一遍，确认没有残留按 `is_refund` 判类的写法；`cleaning_report` 的销售行/退款行数与 `valid_sales_rows` 口径一致。
2. **自造数据端到端**：把 0 元明细扩到 `0.00`、`¥0.00`、`0`、`-0.00`，并让其中一条与正常销售同订单；加上 “文件头写错 doc_id” 的通知、v1→v2→v3 三个版本的退款政策，共 26 项检查全部通过——包括只有 0 元的日期 `orders=0`/`aov=null`、5 月取 v1、7 月取 v2、现在取 v3、`2026-05-20` 按具体日期取 v1、过滤后 `top_k=4` 仍恰好 4 条且按分数降序。
3. **干净环境回归**：删掉 `var/clean.db` 与 `.cache/index.json` 后重新重建，产物不变（35 篇 / 186 片段 / 18168 行，缓存键 `8fb27da5f5cc`，索引缓存无 diff）；公开评测 22.00 / 22.00，`starter/tests` 33 条全绿；并抽查了 5 条 `/api/chat`（含“2026年5月…”“今年7月…”），回答引用的版本正确、无 500。

---

## 第一轮自检记录

修复完成后又做了多轮自检（下面是主要的五轮），确认没有遗漏：

1. **调用链静态审查**：逐个读 4 个接口背后的 `server → service → retriever/index → cleaning/tools`，核对契约 §1–§5 的字段、排序、补足、空区间行为。
2. **行为与边界验证**：起服务实测——无数据区间返回 0/`aov=null`；`start > end` 为空；门店筛选 `" s02 "` 与 `S02` 结果一致；`daily` 覆盖区间内每一天且与区间汇总完全对账（净额 63834600 分、订单 17839 一致）；`retrieve` 在 `top_k=1/5/20/100` 时都恰好返回 `top_k` 条且按分数降序；空/无意义 query 也能补足条数。发现并修掉了上面的第 8 个问题。
3. **干净环境复现**：删除 `var/clean.db` 和已提交的 `.cache/index.json` 后重新 `python -m kbqa.rebuild`，产物与提交完全一致（35 篇文档、186 个片段、18168 行，缓存键不变），再跑官方评测仍为 22/22；`git diff origin/main -- eval data knowledge_base` 为空，`grep` 确认源码里没有写死题号/指标数字。
4. **换数据/换知识库验证**：另造一份 `data/pos.db` 与 `knowledge_base/`（`qty`/`order_id` 为 INTEGER、`amount` 为 REAL，门店商品编号小写带空格，日期混用 `DD-MM-YYYY`，含多商品订单、完全重复行、退款行、坏日期、脏外键、GBK 编码的 `.txt`、带 `<script>` 的 `.html`、没有编号的 `README.md`、以及一对“旧版→现行”文档），把整个 `starter/` 复制到临时目录后用 `DATA_DIR`/`KB_DIR`/`VAR_DIR` 指过去重建并起服务：`kb_docs`、清洗台账、五个指标、`daily` 逐日数据、`top_k` 补足、中文/别名/HTML/GBK 检索、改文档后缓存键自动失效，全部与手工计算一致。这一轮发现并修掉了上面的第 9、10 个问题。
5. **独立口径重算**：另写一份只读 `data/sales.csv`、不 import 服务代码的脚本，按 KB-001 重新实现清洗与聚合，再和接口逐项比：全量/单月/门店/商品/单日/空月/跨月/倒序共 10 组汇总、153 天逐日数据、`valid_sales_rows` 全部一致；另外逐篇用文档标题检索，确认 35 篇都真正进了索引（只有 3 篇已废止文档因时效被过滤，点名版本或“旧版”即可召回）。这一轮发现并修掉了第 11 个问题。

---

## 修复前后对比

| 阶段 | 公开评测 |
|---|---|
| 原始代码 | 7.00 / 22.00（M01–M03、M06、R01–R05、R08、R10、R11、R13、R15、N01 失败） |
| 修完 loader/index（文档能进索引） | 16.00 / 22.00（剩 R01/R04/R05/R11/R13/R15） |
| 修完 tokenizer + 其余 | **22.00 / 22.00** |
| 第一轮自检补修（第 8–11 节） | **22.00 / 22.00** |
| 第二轮反馈补修（第 12–14 节） | **22.00 / 22.00**（公开题回归；三类问题用自造数据端到端验证） |

重建产物：35 篇文档、186 个片段、清洗保留 18168 行（销售 18086 + 退款 82）。
`starter/tests` 共 33 条测试全部通过。

## 假设与取舍

- **金额为 0 的明细**：KB-001 §3 的剔除规则没有“金额为 0”这一条，所以这类行保留在清洗表里；但 §4 只把 `amount > 0` 算销售行、`amount < 0` 算退款行，因此指标与 `valid_sales_rows` 都不计它们。
- **退款行的金额符号**：数据里退款行 `amount` 为负，因此净营业额直接对全部行求和；若换成退款为正数的数据，`is_refund=1` 的符号处理需要调整（目前以数据实际符号为准，并在 SQL 中显式区分销售/退款）。
- **`kb_docs` 的定义**：按契约理解为“实际进入索引的文档数”，而不是目录文件数，避免 README 等说明文件干扰。
- **`doc_id` 的优先级**：契约明说取文件名开头的编号，所以文件头里的 `doc_id` 只当普通字段，不参与编号。
- **“当时有效”的判定**：问句里出现年月（“2026年5月”“今年7月”）时，用它所在区间的最后一天作为判定时点；没写时间就按契约的“今天”2026-09-01。
- **缓存**：`.cache/index.json` 继续提交，方便干净环境直接起服务；由于缓存键包含知识库内容哈希，换库后即使不手动删除缓存也会自动重建。
- **没有改动** `eval/`、`data/`、`knowledge_base/` 中的任何文件；修复中没有任何写死的答案、指标数字或文档内容。

## AI 用法

- 使用的工具：Trae 的 AI 编程助手（本对话），配合 `pytest`、`eval/run_eval.py` 和 `kbqa.rebuild` 做实验验证；Git 用来分阶段提交。
- AI 帮上的地方：快速通读 loader/chunker/index/cleaning/tools 的调用链，生成针对性的探针脚本（如直接打印 `tokenize()` 结果、构造临时知识库对比缓存键），以及起草回归测试。
- AI 给错的诊断：
  1. 一开始把“搜不到”归因于 `retriever.py` 的兜底或元数据过滤，理由是失败题的 top-5 一模一样；实际打印分词结果后才发现是 `tokenize()` 根本没切中文。兜底只是零命中后的表象。
  2. 对 `kb_docs` 曾建议“统计文件时排除 README.md”，这会把当前数据的文件名写死；换一套知识库就会错。最终采用 `len(index.docs_meta)`。
  3. 对去重问题曾只盯着“重复行数量太大”，差点把阈值/采样逻辑当根因；实际是判重键用错，和阈值无关。
- 我是怎么发现的：每条修复都用**独立于实现的回归测试**验证，并把代码 stash 回旧版本跑一遍确认测试确实为红（见各条的“修复前”输出），避免“测试跟着实现一起错”。
