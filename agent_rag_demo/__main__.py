# -*- coding: utf-8 -*-
"""命令行入口：python -m agent_rag_demo {eval,ask,return,demo}"""

import sys

from .corpus import DOCS
from .evaluate import format_report, run_ablation
from .harness import AgentHarness, State
from .retrieval import HybridRetriever
from .tools import ToolRegistry

USAGE = """用法:
  python -m agent_rag_demo eval                  # 检索消融评测
  python -m agent_rag_demo ask "质保期多久"       # 问答路径
  python -m agent_rag_demo return "工单 WO-2026-0002 设备 PCS-SH-013 要换货"   # 换货路径（含人工确认）
  python -m agent_rag_demo demo                  # 跑完整演示（问答 + 换货 + 幂等重放）
"""


def build():
    retriever = HybridRetriever(DOCS)
    registry = ToolRegistry(retriever)
    return retriever, registry, AgentHarness(registry)


def show(run):
    print(f"\n[状态] {run.state}")
    print(f"[回答] {run.answer}")
    if run.citations:
        print("[引用] " + "、".join(f"{c['title']}({c['doc_id']})" for c in run.citations))
    print("[轨迹]")
    for s in run.trace:
        print(f"   {s.state:<14} {s.action:<18} {s.detail}")


def cmd_ask(query):
    _, _, agent = build()
    show(agent.run(query))


def cmd_return(query):
    _, registry, agent = build()
    run = agent.run(query)
    show(run)
    if run.state == State.NEEDS_CONFIRM:
        print("\n[人工复核] 已挂起，执行 confirmed=True 后写入…")
        run = agent.confirm(run)
        show(run)
        print("\n[幂等验证] 再次确认同一请求：")
        again = agent.run(query)
        again = agent.confirm(again)
        print("   " + again.answer)
    print(f"\n[审计] 共 {len(registry.audit.dump())} 条记录，账本 {len(registry.ledger)} 个幂等键")
    for r in registry.audit.dump():
        print("   " + str(r))


def cmd_eval():
    print(format_report(run_ablation()))


def cmd_demo():
    print("=" * 62)
    print("① 问答路径：检索 → 引用溯源")
    print("=" * 62)
    cmd_ask("质保期是多久")

    print("\n" + "=" * 62)
    print("② 换货路径 · 不满足条件：政策校验拦下写操作")
    print("=" * 62)
    cmd_return("工单 WO-2026-0002 设备 PCS-SH-013 要换货")

    print("\n" + "=" * 62)
    print("③ 换货路径 · 满足条件：人工确认 + 幂等重放")
    print("=" * 62)
    cmd_return("工单 WO-2026-0001 设备 PCS-SH-013 要换货")

    print("\n" + "=" * 62)
    print("④ 检索消融：BM25 / 向量 / 等权 RRF / 加权 RRF")
    print("=" * 62)
    cmd_eval()


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print(USAGE)
        return 0
    cmd, rest = argv[0], argv[1:]
    if cmd == "eval":
        cmd_eval()
    elif cmd == "ask" and rest:
        cmd_ask(" ".join(rest))
    elif cmd == "return" and rest:
        cmd_return(" ".join(rest))
    elif cmd == "demo":
        cmd_demo()
    else:
        print(USAGE)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
