# agent-rag-demo

> 一个**零依赖、可直接运行**的 RAG + Agent Harness 演示工程：混合检索、引用溯源、工具边界、幂等写入、调用审计、人工复核闸门、Recall@K 消融评测。

[![Python](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://www.python.org/)
[![Dependencies](https://img.shields.io/badge/dependencies-none-brightgreen.svg)](#快速开始)
[![CI](https://github.com/MLY123/agent-rag-demo/actions/workflows/ci.yml/badge.svg)](https://github.com/MLY123/agent-rag-demo/actions/workflows/ci.yml)
[![Tests](https://img.shields.io/badge/tests-15%20passed-brightgreen.svg)](#测试)
[![License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

---

<p align="center">
  <img src="docs/architecture.png" alt="agent-rag-demo 架构图：AgentHarness、ToolRegistry、HybridRetriever 与 Recall@1 消融结果" width="100%">
</p>

> 上面的架构图对应仓库当前实现；设计取舍和生产化映射见 [docs/DESIGN.md](docs/DESIGN.md)。

## 这个项目想说明什么

大部分「Agent demo」只做到「调 LLM + 调工具」，跑起来很炫，但一上业务就崩，原因是模型外面那层骨架没做：

| 生产事故 | 本项目对应的设计 | 代码 |
|---|---|---|
| Agent 直接改订单，写错了没人知道 | **工具边界**：LLM 只能通过受控工具读写事实，不能拼 SQL | `tools.py` |
| 用户重复点击，生成两张换货单 | **幂等账本**：写操作按「工具 + 规范参数 + 业务对象」生成幂等键，重放返回首次结果 | `tools.py: WriteLedger` |
| 出了事故查不到是谁写的 | **调用审计**：每次调用留痕（含 `replayed` 标记） | `tools.py: AuditLog` |
| 换货这种不可逆操作被自动执行 | **人工复核闸门**：写操作先挂起，`confirm()` 后才落库 | `harness.py` |
| 「感觉检索变好了」但说不清 | **评测驱动**：20 条标注问答集，Recall@K 消融，改动必须跑回归 | `evaluate.py` |
| 越权检索到不该看的数据 | **可见域过滤**：检索前按 domain 过滤 | `retrieval.py` |

**一句话**：Agent 的难点不在调模型，在模型外面这层「状态机 + 工具契约 + 幂等 + 审计 + 评测」。

---

## 快速开始

```bash
git clone https://github.com/MLY123/agent-rag-demo.git
cd agent-rag-demo

# 不需要 pip install，标准库即可运行（Python 3.9+）
python -m agent_rag_demo demo
```

输出（真实运行结果节选；时间戳、审计明细与部分工具轨迹略）：

```text
① 问答路径：检索 → 引用溯源
[状态] DONE
[回答] 储能变流器整机质保期为验收合格之日起 60 个月，电池簇质保 84 个月。…
依据：《质保期限与范围》（doc_id=warranty）
[引用] 质保期限与范围(warranty)、常见故障码对照(fault)、退换货流程(return)
[轨迹]
   PLANNING       plan               query=质保期是多久
   PLANNING       intent             qa
   ACTING         search_knowledge   质保期是多久
   OBSERVING      search_knowledge   ok=True
   ANSWERING      compose            top=warranty
   DONE           finish

② 换货路径 · 不满足条件：政策校验拦下写操作
[回答] 工单 WO-2026-0002 的重复维修次数为 1，未达到「同一故障连续两次维修未解决」的换货条件，建议继续维修。

③ 换货路径 · 满足条件：人工确认 + 幂等重放
[状态] NEEDS_CONFIRM
[回答] 已核验：工单 WO-2026-0001（故障码 F021）重复维修 2 次，设备 PCS-SH-013 在保，符合换货条件。
换货单属于写操作，需人工确认后才能创建。确认请调用 confirm()。

[人工复核] 已挂起，执行 confirmed=True 后写入…
[回答] 换货单已创建：RMA-SH-2026-9431（设备 PCS-SH-013）。

[幂等验证] 再次确认同一请求：
   换货单已创建：RMA-SH-2026-9431（设备 PCS-SH-013）。重复确认已复用同一单号。
```

示例中的 RMA 编号由设备号经 SHA-256 确定性派生，在不同进程、不同机器上保持一致，便于复现和核对幂等重放。

单条命令：

```bash
python -m agent_rag_demo ask "绝缘阻抗低报什么码"
python -m agent_rag_demo return "工单 WO-2026-0001 设备 PCS-SH-013 要换货"
python -m agent_rag_demo eval
```

### Docker

```bash
docker build -t agent-rag-demo .
docker run --rm agent-rag-demo

# 覆盖默认命令，跑评测或问答
docker run --rm agent-rag-demo python -m agent_rag_demo eval
docker run --rm agent-rag-demo python -m agent_rag_demo ask "F021 是什么故障"
```

---

## 架构

<details>
<summary>展开查看文字版架构</summary>

```text
                   ┌──────────────────────────────────────────┐
   用户提问 ──────▶ │            AgentHarness                  │
                   │   PLANNING → ACTING → OBSERVING          │
                   │        ↘ NEEDS_INFO                      │
                   │        ↘ NEEDS_CONFIRM ──(人工)──▶ 执行   │
                   └───────────────┬──────────────────────────┘
                                   │ 只能通过 ToolRegistry 调用
                   ┌───────────────▼──────────────────────────┐
                   │  ToolRegistry                            │
                   │   ├─ search_knowledge   (读)             │
                   │   ├─ get_work_order     (读)             │
                   │   ├─ check_warranty     (读)             │
                   │   └─ create_return_order(写,幂等)        │
                   │  WriteLedger（幂等键）· AuditLog（审计）  │
                   └───────────────┬──────────────────────────┘
                                   │
                   ┌───────────────▼──────────────────────────┐
                   │  HybridRetriever                         │
                   │   BM25 ──┐                               │
                   │          ├─ 加权 RRF 融合 ─▶ 可见域过滤  │
                   │  向量 ───┘                               │
                   └──────────────────────────────────────────┘
                                   │
                   ┌───────────────▼──────────────────────────┐
                   │  evaluate.py：Recall@1/3/5 消融          │
                   └──────────────────────────────────────────┘
```

</details>

三层职责：`AgentHarness` 管理状态与人工闸门；`ToolRegistry` 统一收口读写事实的权限、幂等与审计；`HybridRetriever` 负责召回、融合、可见域过滤与引用。评测脚本独立于调用链，把「检索有没有变好」变成一条可重复执行的命令。

---

## 评测结果（`python -m agent_rag_demo eval`）

问答集 20 条 / 文档 8 篇：

| 检索方式 | Recall@1 | Recall@3 | Recall@5 |
|---|---|---|---|
| 纯 BM25 关键词 | 95.0% | 100.0% | 100.0% |
| 纯向量（哈希 n-gram） | 65.0% | 85.0% | 90.0% |
| 混合 · 等权 RRF(1:1) | 85.0% | 100.0% | 100.0% |
| **混合 · 加权 RRF(2:1)** | **95.0%** | **100.0%** | **100.0%** |

**这个表里最值得看的是「等权 RRF 反而变差」那一行。**

直觉上混合检索一定更好，但实测等权 RRF 把 R@1 从 95% 拉到 85%——这套问答集术语密度高（`F021`、`RMA`、`绝缘阻抗`），BM25 的强信号被向量排名稀释了。加权到 2:1 之后才回到 95%。

所以结论不是「用了混合检索」，而是：**融合权重必须用评测集调出来，不能拍脑袋**。这也是我把评测做成一条命令的原因——任何检索侧的改动，跑一次就知道有没有变好。

---

## 测试

```bash
python -m unittest discover -s tests -v
```

```text
Ran 15 tests in 0.110s   # 耗时随环境变化
OK
```

覆盖：关键词召回 / 可见域过滤 / 幂等键稳定性 / 写操作重放 / 审计留痕 / 政策拦截 / 人工闸门未确认前不落库 / RMA 编号确定性 / 评测基线快照。CI 在 Python 3.9–3.13 上运行单测、评测与完整 Demo。

---

## 如何接真实模型

`harness.py` 里的 `RuleBasedPlanner` 只是为了让 demo 零依赖可跑。换成真实 LLM 时只改一处：

```python
class LLMPlanner:
    def decide(self, query: str) -> dict:
        # 调 OpenAI 兼容接口，拿 function calling 的 tool_use 结果
        ...
```

状态机、工具边界、幂等账本、审计、评测**都不用动**——这正是把「模型」和「骨架」分开的价值。

同理，`HashingEmbedder` 可替换为 BGE-M3：

```python
from sentence_transformers import SentenceTransformer

class BGEEmbedder:
    def __init__(self, name="BAAI/bge-m3"):
        self.m = SentenceTransformer(name)
    def encode(self, text): ...
    @staticmethod
    def cosine(a, b): ...
```

---

## 已知局限（诚实声明）

这是一个**演示工程**，不是生产系统。以下都是刻意的简化：

| 简化 | 生产做法 |
|---|---|
| 规划器用规则，不调 LLM | function calling + 重试 + 结构化输出校验 |
| 向量是字符 n-gram 哈希，非语义模型 | BGE-M3 / bge-reranker |
| 幂等账本是单进程内存 dict | Redis / MySQL 唯一索引，带 TTL |
| 没有重排模型 | bge-reranker-v2 + 分数阈值裁剪 |
| 没有多租户与鉴权 | 租户隔离 + 行级权限 + 可见域下发 |
| 评测集只有 20 条 | 业务方标注，季度扩量，含难例回归 |
| 无并发与压测 | 异步服务 + 限流 + P95 监控 |

这些不是缺失，是**边界**：演示清楚「骨架长什么样」，比堆一堆半成品更有意义。

---

## 目录结构

```text
agent-rag-demo/
├── agent_rag_demo/
│   ├── corpus.py       # 虚构售后知识库 + 20 条评测问答
│   ├── retrieval.py    # BM25 / 哈希向量 / RRF 融合 / 可见域过滤
│   ├── tools.py        # 工具注册表 / 幂等账本 / 审计
│   ├── harness.py      # 状态机 / 工具循环 / 人工闸门
│   ├── evaluate.py     # Recall@K 消融
│   └── __main__.py     # CLI
├── tests/
│   └── test_agent_rag_demo.py
├── docs/
│   ├── architecture.png
│   └── DESIGN.md
├── .github/workflows/ci.yml
├── Dockerfile
├── pyproject.toml
└── README.md
```

---

## License

MIT
