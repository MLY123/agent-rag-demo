# -*- coding: utf-8 -*-
"""Agent 运行时（Harness）：状态机 + 工具循环 + 人工复核闸门。

刻意做成「没有 LLM 也能跑」：规划器是规则版（RuleBasedPlanner），
这样 demo 零 API Key 可复现。真实工程里把 planner.decide() 换成
LLM 的 function calling 输出即可，状态机、工具边界、幂等、审计都不用改——
这正说明「Agent Harness」的核心不是模型调用，而是模型外面那层骨架。
"""

import re
from dataclasses import dataclass, field

ORDER_RE = re.compile(r"WO-\d{4}-\d{4}")
DEVICE_RE = re.compile(r"PCS-[A-Z]{2}-\d{3}")
RETURN_WORDS = ("换货", "退货", "退换", "换新")


class State:
    PLANNING = "PLANNING"
    ACTING = "ACTING"
    OBSERVING = "OBSERVING"
    NEEDS_INFO = "NEEDS_INFO"
    NEEDS_CONFIRM = "NEEDS_CONFIRM"
    ANSWERING = "ANSWERING"
    DONE = "DONE"


@dataclass
class Step:
    state: str
    action: str
    detail: str = ""


@dataclass
class AgentRun:
    query: str
    state: str = State.PLANNING
    answer: str = ""
    citations: list = field(default_factory=list)
    trace: list = field(default_factory=list)
    pending: dict = None

    def add(self, state, action, detail=""):
        self.state = state
        self.trace.append(Step(state, action, detail))
        return self


class RuleBasedPlanner:
    """规则版规划器：只做意图分类与参数抽取。"""

    def decide(self, query: str) -> dict:
        if any(w in query for w in RETURN_WORDS):
            order = ORDER_RE.search(query)
            device = DEVICE_RE.search(query)
            return {
                "intent": "create_return",
                "order_id": order.group(0) if order else None,
                "device_id": device.group(0) if device else None,
            }
        return {"intent": "qa"}


class AgentHarness:
    def __init__(self, registry, planner=None, max_steps: int = 6):
        self.registry = registry
        self.planner = planner or RuleBasedPlanner()
        self.max_steps = max_steps

    # ---------------- 主循环 ----------------
    def run(self, query: str, scope: str = "") -> AgentRun:
        run = AgentRun(query=query).add(State.PLANNING, "plan", f"query={query}")
        plan = self.planner.decide(query)
        run.add(State.PLANNING, "intent", plan.get("intent", "qa"))

        if plan["intent"] == "create_return":
            return self._run_return(run, plan, scope)

        return self._run_qa(run, query, scope)

    # ---------------- 问答路径 ----------------
    def _run_qa(self, run: AgentRun, query: str, scope: str) -> AgentRun:
        run.add(State.ACTING, "search_knowledge", query)
        res = self.registry.execute("search_knowledge", {"query": query, "top_k": 3}, scope)
        run.add(State.OBSERVING, "search_knowledge", f"ok={res.ok}")

        if not res.ok or not res.data:
            run.add(State.DONE, "finish", "无检索结果")
            run.answer = "知识库里没有找到相关内容，建议转人工处理。"
            return run

        hits = res.data
        run.citations = [{"doc_id": h["doc_id"], "title": h["title"]} for h in hits]
        top = hits[0]
        run.add(State.ANSWERING, "compose", f"top={top['doc_id']}")
        run.answer = (
            f"{top['snippet']}…\n\n"
            f"依据：《{top['title']}》（doc_id={top['doc_id']}）"
        )
        run.add(State.DONE, "finish")
        return run

    # ---------------- 换货路径（含人工闸门） ----------------
    def _run_return(self, run: AgentRun, plan: dict, scope: str) -> AgentRun:
        order_id, device_id = plan.get("order_id"), plan.get("device_id")
        if not order_id or not device_id:
            run.add(State.NEEDS_INFO, "ask", "缺少工单号或设备编号")
            run.answer = "申请换货需要提供工单号（WO-YYYY-NNNN）和设备编号（PCS-XX-NNN），请补充。"
            return run

        run.add(State.ACTING, "get_work_order", order_id)
        wo = self.registry.execute("get_work_order", {"order_id": order_id}, scope)
        run.add(State.OBSERVING, "get_work_order", f"ok={wo.ok}")
        if not wo.ok:
            run.answer = f"查不到工单 {order_id}：{wo.error}"
            run.add(State.DONE, "finish")
            return run

        run.add(State.ACTING, "check_warranty", device_id)
        wr = self.registry.execute("check_warranty", {"device_id": device_id}, scope)
        run.add(State.OBSERVING, "check_warranty", f"ok={wr.ok}")
        if not wr.ok:
            run.answer = f"查不到设备 {device_id}：{wr.error}"
            run.add(State.DONE, "finish")
            return run

        # 政策校验：30 日内同一故障重复维修 → 可换货
        if wo.data["reopen_count"] < 2:
            run.add(State.DONE, "finish", "不满足换货条件")
            run.answer = (
                f"工单 {order_id} 的重复维修次数为 {wo.data['reopen_count']}，"
                "未达到「同一故障连续两次维修未解决」的换货条件，建议继续维修。"
            )
            return run

        # 写操作：不直接执行，先挂起等人工确认
        run.pending = {
            "tool": "create_return_order",
            "args": {
                "order_id": order_id,
                "device_id": device_id,
                "reason": f"同一故障重复维修 {wo.data['reopen_count']} 次未解决",
            },
        }
        run.add(State.NEEDS_CONFIRM, "await_human", "写操作需人工确认")
        run.answer = (
            f"已核验：工单 {order_id}（故障码 {wo.data['fault_code']}）重复维修 "
            f"{wo.data['reopen_count']} 次，设备 {device_id} 在保，符合换货条件。\n"
            "换货单属于写操作，需人工确认后才能创建。确认请调用 confirm()。"
        )
        return run

    def confirm(self, run: AgentRun, scope: str = "") -> AgentRun:
        """人工确认后执行挂起的写操作（幂等：重复确认返回同一单号）。"""
        if not run.pending:
            raise RuntimeError("没有待确认的写操作")
        tool, args = run.pending["tool"], run.pending["args"]
        run.add(State.ACTING, tool, "human confirmed")
        res = self.registry.execute(tool, args, scope)
        run.add(State.OBSERVING, tool, f"ok={res.ok} replayed={res.replayed}")
        if res.ok:
            run.answer = (
                f"换货单已创建：{res.data['rma_no']}（设备 {args['device_id']}）。"
                + ("重复确认已复用同一单号。" if res.replayed else "")
            )
        else:
            run.answer = f"创建失败：{res.error}"
        run.pending = None
        run.add(State.DONE, "finish")
        return run
