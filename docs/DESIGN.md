# 设计说明：为什么这样搭

这份文档解释 `agent-rag-demo` 里的关键取舍。它不是生产系统设计文档；目标是用尽可能小的代码，把 Agent 落地时真正容易出问题的骨架跑通、跑明白、可复现。

## 目标与非目标

**目标**

- 零第三方依赖、无 API Key、离线可复现，任何人都能在几分钟内跑完；
- 把「模型之外」的工程层写成可读代码：状态机、工具边界、人工确认、幂等、审计、可见域、评测；
- 每个结论都能用命令复现，而不是只写在介绍里。

**非目标**

- 不是通用 Agent 框架，不追求插件生态；
- 不接入真实 LLM、真实向量库或真实业务库；
- 不把 20 条合成问答的评测结果当作线上效果证明。

## 一次请求走过的路径

`AgentHarness.run()` 先让 `RuleBasedPlanner.decide()` 给出意图和槽位，随后走两条分支：

- 问答：`search_knowledge` → `HybridRetriever` 召回 → 取 Top-1 证据生成回答 → 返回 `citations` 与状态轨迹 `trace`；
- 换货：`get_work_order` → `check_warranty` → 政策校验 → 满足条件时只生成 `pending`，进入 `NEEDS_CONFIRM`；`confirm()` 后才调用写工具 `create_return_order`。

每次工具调用都经过 `ToolRegistry.execute()`，所以权限边界、幂等账本和审计不需要散落在业务分支里。

## 关键取舍

### 1. 规划器默认是规则版

目的不是假装规则可以替代 LLM，而是把演示和模型解耦：没有 Key、网络和模型版本差异，任何人跑出的轨迹都一样。真实工程里可以把 `planner.decide()` 换成 function calling 的结构化输出，但外围状态机、工具边界与幂等审计仍然保留。

换模型时真正要补的是模型层自己的工程：JSON Schema 校验、重试、超时、拒答与降级。这些不在本 demo 的演示范围里。

### 2. 模型只能通过 `ToolRegistry` 读写事实

当前注册四个工具：`search_knowledge`、`get_work_order`、`check_warranty` 是只读；`create_return_order` 标记 `mutating=True`。未知工具、参数异常都会转成 `ToolResult(ok=False)` 并留审计记录，而不是让异常直接穿透整个对话。

这层边界是幂等和审计能够统一实现的前提。

### 3. 写操作与人工确认分离

换货单属于不可逆或代价较高的写操作。`_run_return()` 在写之前完成三件事：工单存在、设备存在且在保、重复维修次数达到政策阈值。不满足条件时直接结束，不创建 `pending`。

即使满足条件，也只把动作放进 `run.pending`，返回 `NEEDS_CONFIRM`；在 `confirm(run)` 被显式调用之前，`WriteLedger` 仍为空。`confirm()` 会把 pending 清空并记录 `human confirmed` 的轨迹。

### 4. 幂等键与确定性 RMA 编号

`WriteLedger.make_key()` 把 `tool + args + scope` 规范化成排序后的 JSON，再取 SHA-1 前 16 位。参数顺序不同不会产生不同键；不同 `scope` 的相同请求也不会混在一起。

- 第一次写：执行工具、结果记账、`replayed=False`；
- 相同键重放：不再执行写入，直接返回首次结果、`replayed=True`；
- 读工具：不进入幂等账本。

`create_return_order` 的示例 RMA 编号由 `device_id` 的 SHA-256 前 8 位十六进制取模派生，因此跨进程、跨机器可复现。早期若用 Python 内置 `hash()` 会受进程随机盐影响，同一个设备每次可能产生不同示例编号；这会影响文档复现与幂等演示，现已修正并有测试覆盖。

**边界**：`WriteLedger` 是单进程内存字典。生产实现应把「业务行写入 + 幂等键唯一约束」放进同一个数据库事务，跨实例用数据库或分布式锁保证；同时考虑 TTL、服务重启恢复和审计落盘。

### 5. 审计是调用级记录

`AuditLog` 每次调用都记录 `ts / tool / args / mutating / replayed / ok / key`，失败调用与重放也会记录。演示中它只在内存里，生产一般需要追加写入、防篡改与访问审计。

### 6. 检索：用可解释的基线说明混合融合

- **BM25**：中文按字符 bigram、英文数字按词切分，经过 Okapi BM25 打分，擅长故障码、型号等强术语；
- **哈希向量**：字符 n-gram 经 MD5 映射到 512 维并归一化，是无依赖的离线替代品，不是语义模型；
- **可见域过滤**：在候选文档进入融合前，按调用方允许的 `domain` 过滤；测试里只允许 `public` 时，`internal` 的 RMA 文档不会返回；
- **加权 RRF**：`score(d) = Σ w_i / (k + rank_i(d))`，默认 `k=60`，加权模式 BM25:向量 = 2:1。

换成真实 BGE-M3、重排模型或 Milvus 时，接口是 `encode()` 与 `search()`；评测仍然可以对比同口径的 `Recall@K`。

### 7. 评测不是装饰

`corpus.py` 里有 8 篇虚构售后文档和 20 条人工标注问答（gold 文档 id）。`python -m agent_rag_demo eval` 的输出：

| 检索方式 | Recall@1 | Recall@3 | Recall@5 |
|---|---:|---:|---:|
| 纯 BM25 关键词 | 95.0% | 100.0% | 100.0% |
| 纯向量（哈希 n-gram） | 65.0% | 85.0% | 90.0% |
| 混合 · 等权 RRF(1:1) | 85.0% | 100.0% | 100.0% |
| 混合 · 加权 RRF(2:1) | 95.0% | 100.0% | 100.0% |

结论不是「混合一定更好」。等权融合把 R@1 从 95% 拉到 85%，因为术语密集问题里 BM25 的强信号被低权重的向量排名稀释；把权重调到 2:1 后才回到 95%。这说明融合权重应该在带标注的评测集上做选择，并且改检索就回归。

**局限**：只有 20 条合成问答、8 篇虚构文档，标签只到文档级，且权重也是在这套集合上比较的，没有独立验证集；结果只说明这个 demo 的融合现象，不能外推到真实业务。真实项目需要业务方标注、难例分层和留出集。

## 对应到生产系统

| demo 实现 | 生产化时要补的能力 |
|---|---|
| `RuleBasedPlanner` | LLM function calling、结构化输出校验、重试与降级 |
| 单进程 `WriteLedger` | 数据库唯一索引/事务、TTL、跨实例幂等 |
| 内存 `AuditLog` | 追加写入、不可篡改、链路追踪与告警 |
| 哈希 n-gram 向量 | BGE-M3 等语义模型 + 重排模型 + 维度/版本管理 |
| 8 篇文档内存检索 | 向量库/全文索引、租户与行级权限、增量同步 |
| 20 条合成问答 | 业务标注集、留出集、难例回归、人工通过率 |
| 人工 `confirm()` 阻断 | 审批流、操作人身份、过期时间、幂等键绑定 |

## 复现

```bash
python -m unittest discover -s tests -v   # 15 tests
python -m agent_rag_demo eval             # 消融评测表
python -m agent_rag_demo demo             # 问答 + 换货 + 人工确认 + 幂等重放
```

CI（`.github/workflows/ci.yml`）在 Python 3.9–3.13 上执行以上单测、评测输出和完整 demo。
