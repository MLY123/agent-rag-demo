# -*- coding: utf-8 -*-
"""工具层：工具注册表 + 幂等账本 + 调用审计。

这三件东西是 Agent 落地的真正门槛，也是 demo 想演示的重点：
1. 工具边界：Agent 只能通过受控工具读写外部事实，LLM 不直接拼 SQL 或改状态；
2. 幂等：写操作按 (工具 + 规范参数 + 业务对象) 生成幂等键，重放直接返回首次结果，
   这是「同一工单多次派工导致重复建单」的标准解法；
3. 审计：每一次调用都留痕，便于事后追查「这条 RMA 是谁、因为什么生成的」。
"""

import hashlib
import json
import time
from dataclasses import dataclass, field


@dataclass
class ToolResult:
    ok: bool
    data: object = None
    error: str = ""
    replayed: bool = False

    def as_text(self) -> str:
        if not self.ok:
            return f"ERROR: {self.error}"
        return json.dumps(self.data, ensure_ascii=False)


@dataclass
class Tool:
    name: str
    description: str
    params: dict
    fn: object
    mutating: bool = False


# ---------------- 业务假数据（demo 用） ----------------

WORK_ORDERS = {
    "WO-2026-0001": {
        "order_id": "WO-2026-0001",
        "device_id": "PCS-SH-013",
        "fault_code": "F021",
        "status": "closed",
        "reopen_count": 2,
        "created": "2026-01-08",
    },
    "WO-2026-0002": {
        "order_id": "WO-2026-0002",
        "device_id": "PCS-SH-013",
        "fault_code": "F021",
        "status": "closed",
        "reopen_count": 1,
        "created": "2026-01-19",
    },
}

DEVICES = {
    "PCS-SH-013": {
        "device_id": "PCS-SH-013",
        "accepted_on": "2024-11-02",
        "warranty_months": 60,
        "site": "上海临港园区",
    }
}


class WriteLedger:
    """幂等账本：同一业务键只允许落一次。"""

    def __init__(self):
        self._store = {}

    @staticmethod
    def make_key(tool: str, args: dict, scope: str = "") -> str:
        payload = json.dumps(
            {"tool": tool, "args": args, "scope": scope},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        )
        return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]

    def get(self, key):
        return self._store.get(key)

    def put(self, key, value):
        self._store[key] = value

    def __len__(self):
        return len(self._store)


class AuditLog:
    def __init__(self):
        self.records = []

    def add(self, **kw):
        self.records.append({"ts": time.strftime("%H:%M:%S"), **kw})

    def dump(self) -> list:
        return list(self.records)


class ToolRegistry:
    def __init__(self, retriever, ledger=None, audit=None):
        self.retriever = retriever
        self.ledger = ledger or WriteLedger()
        self.audit = audit or AuditLog()
        self._tools = {}
        self._register_defaults()

    # ---- 注册 ----
    def register(self, tool: Tool):
        self._tools[tool.name] = tool

    def specs(self) -> list:
        return [
            {"name": t.name, "description": t.description, "params": t.params}
            for t in self._tools.values()
        ]

    def _register_defaults(self):
        self.register(Tool(
            "search_knowledge",
            "检索内部知识库，返回带出处引用的文档片段",
            {"query": "string", "top_k": "int=3"},
            self._search_knowledge,
        ))
        self.register(Tool(
            "get_work_order",
            "按工单号查询历史工单",
            {"order_id": "string"},
            self._get_work_order,
        ))
        self.register(Tool(
            "check_warranty",
            "按设备编号查询质保状态",
            {"device_id": "string"},
            self._check_warranty,
        ))
        self.register(Tool(
            "create_return_order",
            "创建换货单（写操作，幂等）",
            {"order_id": "string", "device_id": "string", "reason": "string"},
            self._create_return_order,
            mutating=True,
        ))

    # ---- 实现 ----
    def _search_knowledge(self, query, top_k=3):
        hits = self.retriever.search(query, top_k=int(top_k), allowed_domains=["public", "internal"])
        return [
            {
                "doc_id": did,
                "title": self.retriever.by_id[did]["title"],
                "snippet": self.retriever.by_id[did]["text"][:120],
                "score": round(score, 4),
            }
            for did, score in hits
        ]

    def _get_work_order(self, order_id):
        wo = WORK_ORDERS.get(order_id)
        if not wo:
            raise KeyError(f"工单不存在: {order_id}")
        return wo

    def _check_warranty(self, device_id):
        dev = DEVICES.get(device_id)
        if not dev:
            raise KeyError(f"设备不存在: {device_id}")
        return {
            **dev,
            "in_warranty": True,
            "note": "demo 固定返回在保，真实实现需按验收日 + 质保月数计算",
        }

    def _create_return_order(self, order_id, device_id, reason):
        # 由设备号确定性派生，避免 Python 进程级 hash 随机化导致示例编号漂移。
        digest = hashlib.sha256(device_id.encode("utf-8")).hexdigest()[:8]
        serial = 1000 + int(digest, 16) % 9000
        return {
            "rma_no": f"RMA-SH-2026-{serial}",
            "order_id": order_id,
            "device_id": device_id,
            "reason": reason,
            "status": "created",
        }

    # ---- 执行（幂等 + 审计） ----
    def execute(self, name: str, args: dict, scope: str = "") -> ToolResult:
        tool = self._tools.get(name)
        if not tool:
            self.audit.add(tool=name, args=args, ok=False, error="unknown tool")
            return ToolResult(ok=False, error=f"未知工具: {name}")

        key = self.ledger.make_key(name, args, scope)
        if tool.mutating:
            cached = self.ledger.get(key)
            if cached is not None:
                self.audit.add(tool=name, args=args, mutating=True,
                               replayed=True, ok=True, key=key)
                return ToolResult(ok=True, data=cached, replayed=True)

        try:
            data = tool.fn(**args)
        except Exception as exc:  # noqa: BLE001 - demo 里统一转成可读错误
            self.audit.add(tool=name, args=args, mutating=tool.mutating,
                           ok=False, error=str(exc), key=key)
            return ToolResult(ok=False, error=str(exc))

        if tool.mutating:
            self.ledger.put(key, data)
        self.audit.add(tool=name, args=args, mutating=tool.mutating,
                       replayed=False, ok=True, key=key)
        return ToolResult(ok=True, data=data)
