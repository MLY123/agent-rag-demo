# -*- coding: utf-8 -*-
"""agent-rag-demo：零依赖的 RAG + Agent Harness 演示工程。

模块划分：
- corpus     虚构售后知识库与评测问答集
- retrieval  BM25 / 哈希向量 / RRF 混合 / 可见域过滤
- tools      工具注册表、幂等账本、调用审计
- harness    状态机、工具循环、人工复核闸门
- evaluate   Recall@K 消融评测
"""

__version__ = "0.1.0"

from .corpus import DOCS, QA_SET
from .retrieval import BM25, HashingEmbedder, HybridRetriever
from .tools import AuditLog, ToolRegistry, Tool, WriteLedger
from .harness import AgentHarness, RuleBasedPlanner, State

__all__ = [
    "DOCS", "QA_SET",
    "BM25", "HashingEmbedder", "HybridRetriever",
    "Tool", "ToolRegistry", "WriteLedger", "AuditLog",
    "AgentHarness", "RuleBasedPlanner", "State",
    "__version__",
]
