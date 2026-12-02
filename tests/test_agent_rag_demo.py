# -*- coding: utf-8 -*-
"""单元测试：python -m unittest discover -s tests -v（零第三方依赖）"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent_rag_demo import (  # noqa: E402
    DOCS, HybridRetriever, ToolRegistry, WriteLedger,
    AgentHarness, State,
)


class TestRetrieval(unittest.TestCase):
    def setUp(self):
        self.r = HybridRetriever(DOCS)

    def test_bm25_finds_keyword_doc(self):
        hits = self.r.search_bm25_only("F021", top_k=1)
        self.assertEqual(hits[0][0], "fault")

    def test_hybrid_returns_citation(self):
        hits = self.r.search("RMA 有效期多少天", top_k=3)
        self.assertEqual(hits[0][0], "rma")

    def test_domain_filter_blocks_invisible(self):
        # 只允许 public 时，internal 文档不应出现
        hits = self.r.search("RMA 编号规则", top_k=5, allowed_domains=["public"])
        ids = [d for d, _ in hits]
        self.assertNotIn("rma", ids)

    def test_top_k_respected(self):
        self.assertLessEqual(len(self.r.search("质保", top_k=2)), 2)


class TestIdempotency(unittest.TestCase):
    def setUp(self):
        self.reg = ToolRegistry(HybridRetriever(DOCS))

    def test_same_write_replays(self):
        args = {"order_id": "WO-2026-0001", "device_id": "PCS-SH-013", "reason": "t"}
        a = self.reg.execute("create_return_order", args)
        b = self.reg.execute("create_return_order", args)
        self.assertTrue(a.ok and b.ok)
        self.assertFalse(a.replayed)
        self.assertTrue(b.replayed)
        self.assertEqual(a.data["rma_no"], b.data["rma_no"])
        self.assertEqual(len(self.reg.ledger), 1)

    def test_different_args_create_new(self):
        base = {"order_id": "WO-2026-0001", "device_id": "PCS-SH-013"}
        self.reg.execute("create_return_order", {**base, "reason": "a"})
        self.reg.execute("create_return_order", {**base, "reason": "b"})
        self.assertEqual(len(self.reg.ledger), 2)

    def test_read_tool_not_ledgered(self):
        self.reg.execute("get_work_order", {"order_id": "WO-2026-0001"})
        self.assertEqual(len(self.reg.ledger), 0)

    def test_audit_records_every_call(self):
        self.reg.execute("get_work_order", {"order_id": "WO-2026-0001"})
        self.reg.execute("get_work_order", {"order_id": "NOT-EXIST"})
        recs = self.reg.audit.dump()
        self.assertEqual(len(recs), 2)
        self.assertFalse(recs[1]["ok"])

    def test_ledger_key_is_stable(self):
        k1 = WriteLedger.make_key("t", {"a": 1, "b": 2})
        k2 = WriteLedger.make_key("t", {"b": 2, "a": 1})
        self.assertEqual(k1, k2)  # 参数顺序不影响幂等键


class TestHarness(unittest.TestCase):
    def setUp(self):
        self.reg = ToolRegistry(HybridRetriever(DOCS))
        self.agent = AgentHarness(self.reg)

    def test_qa_path_returns_citation(self):
        run = self.agent.run("质保期是多久")
        self.assertEqual(run.state, State.DONE)
        self.assertIn("warranty", [c["doc_id"] for c in run.citations])

    def test_missing_params_asks_back(self):
        run = self.agent.run("我要换货")
        self.assertEqual(run.state, State.NEEDS_INFO)

    def test_policy_blocks_ineligible(self):
        run = self.agent.run("工单 WO-2026-0002 设备 PCS-SH-013 要换货")
        self.assertEqual(run.state, State.DONE)
        self.assertIsNone(run.pending)

    def test_write_requires_confirm(self):
        run = self.agent.run("工单 WO-2026-0001 设备 PCS-SH-013 要换货")
        self.assertEqual(run.state, State.NEEDS_CONFIRM)
        self.assertIsNotNone(run.pending)
        self.assertEqual(len(self.reg.ledger), 0)  # 未确认前不落库

        run = self.agent.confirm(run)
        self.assertEqual(run.state, State.DONE)
        self.assertIn("RMA-", run.answer)
        self.assertEqual(len(self.reg.ledger), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
