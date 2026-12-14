"""隔离演示专用的确定性对话脚本。工具、检索结果和引用均经过正常链路。"""
from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from typing import Any

from backend.core.providers.llm import ChatResult, LLMProvider, ToolCall


class ReplayProvider(LLMProvider):
    def __init__(self) -> None:
        super().__init__("offline://demo", "", "offline-replay")

    async def chat(self, messages: list[dict], tools: list[dict] | None = None, **params: Any) -> ChatResult:
        text = messages[-1]["content"]
        return ChatResult(content="{}" if "JSON" in text else "模拟接诊 · " + text.splitlines()[-1][:12])

    async def chat_stream(
        self, messages: list[dict], tools: list[dict] | None = None, **params: Any
    ) -> AsyncIterator[dict]:
        def call(name: str, **args: Any) -> dict:
            tool = ToolCall(f"demo_{name}_{len(messages)}", name, json.dumps(args, ensure_ascii=False))
            return {"type": "finish", "reason": "tool_calls", "tool_calls": [tool], "usage": {}}

        last = next((m for m in reversed(messages) if m["role"] != "system"), {})
        content = str(last.get("content", ""))
        if last.get("role") == "user" and "模拟超时" in content:
            yield {"type": "error", "message": "模拟响应：主模型超时，可直接预约或转人工。"}
            return
        if last.get("role") == "user" and not re.search(r"80\s*[%％].*慢", content):
            yield call("ask_user", questions=[{
                "id": "period", "question": "模拟问诊：充电速度在什么情况下变慢？",
                "options": ["仅充到80%后", "低电量时也慢", "不是充电问题"], "allow_free": True,
            }])
            return
        if last.get("role") == "user" or content.startswith("车主已补充回答"):
            yield call("kb_search", query="充电慢 充到80%后变慢", top_k=5)
            return

        evidence = re.search(r"\[(E\d+)\] 来源：[^\n]*\n[^\[]*?(?:80[%％]|高电量|高荷电)", content)
        facts = [str(m.get("content", "")) for m in messages if m["role"] == "user" or
                 (m["role"] == "tool" and str(m.get("content", "")).startswith("车主已补充回答"))]
        tapered = bool(facts and "80" in facts[-1] and evidence)
        summary = ("高电量阶段可能出现正常限流，仍需核对车辆和充电条件。" if tapered else
                   "信息不足，当前演示只覆盖充电变慢场景，无法确认原因。")
        diag = {
            "outcome": "preliminary" if tapered else "insufficient",
            "severity": "yellow", "summary": "模拟响应：" + summary,
            "hypotheses": [{"title": "高电量阶段充电功率回落", "evidence": [evidence[1]]}]
            if tapered and evidence else [],
            "steps": [], "pending_checks": ["由技师核对原始报告和实际发生条件"],
        }
        yield {"type": "delta", "content": "【模拟响应，不作实车判断】" + summary +
               "\n```json\n" + json.dumps(diag, ensure_ascii=False) + "\n```"}
        yield {"type": "finish", "reason": "stop", "tool_calls": [], "usage": {}}
