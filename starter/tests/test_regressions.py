"""第一轮修掉的每个根因各一条回归测试。"""

from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path

from kbqa.cleaning import clean_rows
from kbqa.index import build_index, content_key
from kbqa.loader import SUPPORTED_SUFFIXES, load_knowledge_base
from kbqa.retriever import Retriever
from kbqa.tokenizer import tokenize
from kbqa.tools import DataTools

#: `client` 夹具会把 Retriever.search 整个换掉，这个引用在收集阶段就抓好了真实实现。
_REAL_SEARCH = Retriever.search


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_loader_reads_txt_and_html(tmp_path):
    kb = tmp_path / "kb"
    _write(kb / "KB-901_alpha.md", "# 甲\n\n内容甲。")
    _write(kb / "KB-902_beta.txt", "标题：乙\n\n内容乙。")
    _write(kb / "KB-903_gamma.html", "<html><body><h1>丙</h1><p>内容丙。</p></body></html>")
    _write(kb / "README.md", "说明文件，不是知识库文档。")

    documents, _ = load_knowledge_base(kb)

    assert {document.doc_id for document in documents} == {"KB-901", "KB-902", "KB-903"}


def test_index_keeps_every_chunk(tmp_path):
    kb = tmp_path / "kb"
    sections = "\n\n".join("## 第%d节\n\n%s。" % (i, "内容" * 200) for i in range(1, 5))
    _write(kb / "KB-910_long.md", "# 长文\n\n" + sections)

    documents, _ = load_knowledge_base(kb)
    from kbqa.chunker import chunk_documents

    expected = len(chunk_documents(documents))
    index = build_index(kb)

    assert expected > len(documents)  # 一篇文档确实被切成了多块
    assert len(index.chunks) == expected


def test_content_key_tracks_knowledge_base_changes(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    _write(first / "KB-920_x.md", "# 甲\n\n原文。")
    _write(second / "KB-920_x.md", "# 甲\n\n改过的内容。")

    assert content_key(first) != content_key(second)
    assert content_key(first) != content_key(tmp_path / "missing")


def test_health_kb_docs_counts_indexed_documents(client):
    root = Path(__file__).resolve().parents[2]
    kb = root / "knowledge_base"
    expected = {
        path.name.split("_")[0]
        for path in kb.rglob("*")
        if path.is_file()
        and path.name.startswith("KB-")
        and path.suffix.lower() in SUPPORTED_SUFFIXES
    }

    body = client.get("/api/health").json()

    assert body["kb_docs"] == len(expected)


def test_cleaning_keeps_multi_item_orders():
    rows = [
        {
            "order_id": "A1", "date": "2026-06-01", "store_id": "S01",
            "product_id": "P01", "qty": "2", "amount": "38.00", "payment": "微信",
        },
        {
            "order_id": "A1", "date": "2026-06-01", "store_id": "s01",
            "product_id": "P02", "qty": "1", "amount": "¥20.00", "payment": "微信",
        },
        {
            "order_id": "A1", "date": "2026-06-01", "store_id": "S01",
            "product_id": "P01", "qty": "2", "amount": "38.00", "payment": "微信",
        },
    ]

    kept, report = clean_rows(rows, {"S01"}, {"P01", "P02"})

    assert len(kept) == 2  # 两条不同商品行保留，完全重复的一条去掉
    assert report.removed["6_duplicate_row"] == 1


def test_summary_metrics_follow_kb001(tmp_path):
    db = tmp_path / "clean.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE sales_clean (
            order_id TEXT, date TEXT, store_id TEXT, product_id TEXT,
            qty INTEGER, amount_cents INTEGER, payment TEXT, is_refund INTEGER
        );
        """
    )
    conn.executemany(
        "INSERT INTO sales_clean VALUES (?,?,?,?,?,?,?,?)",
        [
            ("A1", "2026-06-01", "S01", "P01", 2, 3800, "微信", 0),
            ("A1", "2026-06-01", "S01", "P02", 1, 2000, "微信", 0),
            ("R1", "2026-06-02", "S01", "P01", 1, -500, "微信", 1),
        ],
    )
    conn.commit()
    conn.close()

    result = DataTools(db).query_metrics("2026-06-01", "2026-06-30")

    assert result["net_revenue"] == 53.0
    assert result["refund_amount"] == 5.0
    assert result["orders"] == 1
    assert result["aov"] == 53.0
    assert result["qty"] == 2


def test_dates_must_be_yyyy_mm_dd(client):
    for bad in ("20260601", "2026-W23-1", "2026-6-1", "2026-13-01"):
        response = client.get(
            "/api/metrics/summary", params={"start": bad, "end": "2026-09-01"}
        )
        assert response.status_code == 400, bad

    ok = client.get(
        "/api/metrics/summary", params={"start": "2026-06-01", "end": "2026-06-30"}
    )
    assert ok.status_code == 200


def test_cleaning_accepts_native_column_types():
    """源库把 qty/order_id 导成数值、amount 导成 REAL 时也要能清洗。"""
    rows = [
        {
            "order_id": 1001, "date": "2026-06-01", "store_id": "s01",
            "product_id": "p01", "qty": 2, "amount": 38.0, "payment": "微信",
        },
    ]

    kept, report = clean_rows(rows, {"S01"}, {"P01"})

    assert report.kept_rows == 1
    assert kept[0][0] == "1001"
    assert kept[0][4] == 2
    assert kept[0][5] == 3800


def test_retrieve_fills_top_k_when_old_version_filtered(tmp_path):
    """过滤掉已废止文档后候选池变小，也必须按契约给满 top_k 条。"""
    kb = tmp_path / "kb"
    _write(
        kb / "KB-940_policy_v1.md",
        "---\nstatus: 已废止\nsuperseded_by: KB-941\n---\n\n# 储值政策 v1\n\n旧版：单笔充值 500 送 50。",
    )
    _write(
        kb / "KB-941_policy_v2.md",
        "---\nstatus: 现行\neffective_from: 2026-07-01\n---\n\n# 储值政策 v2\n\n现行：单笔充值 500 送 80。",
    )

    index = build_index(kb)
    retriever = Retriever(index, date(2026, 9, 1))
    result = _REAL_SEARCH(retriever, "单笔充值 500 送多少", top_k=len(index.chunks))

    assert len(index.chunks) == 2
    assert len(result.hits) == len(index.chunks)
    scores = [hit.score for hit in result.hits]
    assert scores == sorted(scores, reverse=True)


def test_version_mentioned_in_query_wins(tmp_path):
    """问句点名“v1”时，已废止的 v1 才是答案，不能被时效过滤掉。"""
    kb = tmp_path / "kb"
    _write(
        kb / "KB-950_policy_v1.md",
        "---\ntitle: 储值政策 v1\nstatus: 已废止\nsuperseded_by: KB-951\n---\n\n"
        "# 储值政策 v1\n\n单笔充值 500 元送 50 元。",
    )
    _write(
        kb / "KB-951_policy_v2.md",
        "---\ntitle: 储值政策 v2\nstatus: 现行\neffective_from: 2026-07-01\n---\n\n"
        "# 储值政策 v2\n\n单笔充值 500 元送 80 元。",
    )

    index = build_index(kb)
    retriever = Retriever(index, date(2026, 9, 1))

    old = _REAL_SEARCH(retriever, "储值政策 v1 单笔充值 500 送多少", top_k=5)
    assert old.hits[0].doc_id == "KB-950"
    # 关键在 padded：问答链路不会拿 padded 的片段作答，v1 必须是真正被选中的。
    assert {hit.doc_id: hit for hit in old.hits}["KB-950"].padded is False

    now = _REAL_SEARCH(retriever, "现在单笔充值 500 送多少", top_k=5)
    assert now.hits[0].doc_id == "KB-951"
    assert {hit.doc_id: hit for hit in now.hits}["KB-951"].padded is False


def test_zero_amount_rows_kept_but_not_sales():
    """KB-001 §4：0 元明细既不是销售行也不是退款行。"""
    rows = [
        {
            "order_id": "A1", "date": "2026-06-01", "store_id": "S01",
            "product_id": "P01", "qty": 2, "amount": "38.00", "payment": "微信",
        },
        {
            "order_id": "Z1", "date": "2026-06-02", "store_id": "S01",
            "product_id": "P01", "qty": 5, "amount": "¥0.00", "payment": "微信",
        },
        {
            "order_id": "Z2", "date": "2026-06-02", "store_id": "S01",
            "product_id": "P01", "qty": 1, "amount": "0", "payment": "现金",
        },
    ]

    kept, report = clean_rows(rows, {"S01"}, {"P01"})

    assert report.kept_rows == 3
    assert report.kept_sales_rows == 1
    assert report.kept_refund_rows == 0


def test_zero_amount_rows_do_not_count_in_metrics(tmp_path):
    db = tmp_path / "clean.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE sales_clean (
            order_id TEXT, date TEXT, store_id TEXT, product_id TEXT,
            qty INTEGER, amount_cents INTEGER, payment TEXT, is_refund INTEGER
        );
        """
    )
    conn.executemany(
        "INSERT INTO sales_clean VALUES (?,?,?,?,?,?,?,?)",
        [
            ("A1", "2026-06-01", "S01", "P01", 2, 3800, "微信", 0),
            ("Z1", "2026-06-02", "S01", "P01", 5, 0, "微信", 0),
            ("Z2", "2026-06-02", "S01", "P01", 1, 0, "现金", 0),
        ],
    )
    conn.commit()
    conn.close()

    tools = DataTools(db)

    assert tools.valid_sales_rows() == 1
    month = tools.query_metrics("2026-06-01", "2026-06-30")
    assert month["net_revenue"] == 38.0
    assert month["orders"] == 1
    assert month["qty"] == 2

    day = tools.daily_metrics("2026-06-02", "2026-06-02")["days"][0]
    assert day["net_revenue"] == 0.0
    assert day["orders"] == 0
    assert day["aov"] is None


def test_doc_id_comes_from_filename(tmp_path):
    """契约：doc_id 取文件名开头的编号，文件头写错了也以文件名为准。"""
    kb = tmp_path / "kb"
    _write(
        kb / "KB-074_临时通知.md",
        "---\ndoc_id: KB-047\ntitle: 临时通知\n---\n\n# 临时通知\n\n今天提前闭店。",
    )

    documents, _ = load_knowledge_base(kb)

    assert [document.doc_id for document in documents] == ["KB-074"]


def test_past_time_query_picks_old_version(tmp_path):
    """问“2026 年 5 月那会儿”的规定，要取当时生效的旧版本。"""
    kb = tmp_path / "kb"
    _write(
        kb / "KB-960_refund_v1.md",
        "---\ntitle: 退款政策 v1\neffective_from: 2026-01-01\nsuperseded_by: KB-961\n---\n\n"
        "# 退款政策 v1\n\n外卖订单在送达后 24 小时内可以申请退款。",
    )
    _write(
        kb / "KB-961_refund_v2.md",
        "---\ntitle: 退款政策 v2\neffective_from: 2026-07-01\n---\n\n"
        "# 退款政策 v2\n\n外卖订单在送达后 48 小时内可以申请退款。",
    )

    index = build_index(kb)
    retriever = Retriever(index, date(2026, 9, 1))

    then = _REAL_SEARCH(retriever, "2026年5月的时候外卖订单的退款期限是多久", top_k=5)
    hits = {hit.doc_id: hit for hit in then.hits}
    assert hits["KB-960"].padded is False
    assert then.hits[0].doc_id == "KB-960"

    now = _REAL_SEARCH(retriever, "外卖订单的退款期限是多久", top_k=5)
    assert now.hits[0].doc_id == "KB-961"


def test_past_time_query_picks_version_even_if_superseded_later(tmp_path):
    """新版在 8 月生效时，问“今年 7 月”仍应取 7 月有效的 v2。"""
    kb = tmp_path / "kb"
    _write(
        kb / "KB-970_refund_v1.md",
        "---\ntitle: 退款政策 v1\neffective_from: 2026-01-01\nsuperseded_by: KB-971\n---\n\n"
        "# 退款政策 v1\n\n外卖订单在送达后 24 小时内可以申请退款。",
    )
    _write(
        kb / "KB-971_refund_v2.md",
        "---\ntitle: 退款政策 v2\neffective_from: 2026-07-01\nsuperseded_by: KB-972\n---\n\n"
        "# 退款政策 v2\n\n外卖订单在送达后 48 小时内可以申请退款。",
    )
    _write(
        kb / "KB-972_refund_v3.md",
        "---\ntitle: 退款政策 v3\neffective_from: 2026-08-01\n---\n\n"
        "# 退款政策 v3\n\n外卖订单在送达后 72 小时内可以申请退款。",
    )

    index = build_index(kb)
    retriever = Retriever(index, date(2026, 9, 1))

    then = _REAL_SEARCH(retriever, "今年7月的时候外卖订单多久内可以退款", top_k=5)
    hits = {hit.doc_id: hit for hit in then.hits}
    assert hits["KB-971"].padded is False
    assert then.hits[0].doc_id == "KB-971"

    now = _REAL_SEARCH(retriever, "外卖订单多久内可以退款", top_k=5)
    assert now.hits[0].doc_id == "KB-972"


def test_chinese_query_finds_document(tmp_path):
    kb = tmp_path / "kb"
    _write(kb / "KB-930_refund.md", "# 退款政策\n\n外卖订单在订单送达后 24 小时内可以申请退款。")

    index = build_index(kb)
    weights = {token: 1.0 for token in tokenize("外卖订单多久内可以申请退款")}
    scores = index.score_terms(weights)

    assert scores, "中文问句一个片段都没命中"
    best = max(scores, key=scores.get)
    assert index.chunks[best].doc_id == "KB-930"
