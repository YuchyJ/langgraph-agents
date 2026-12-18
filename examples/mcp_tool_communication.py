"""
MCP tool communication from scratch — runnable demo.

Distilled from a ChatGPT study session on loop engineering / A2A / MCP
(https://chatgpt.com/share/6b24c58e-6074-83ea-a4ef-ca49f6d51c31).
Dependency-free: the JSON-RPC transport is mocked in-process so the
protocol lifecycle is visible. In production use the official SDK
(pip install "mcp[cli]") over stdio or Streamable HTTP — see notes.

    python3 mcp_tool_communication.py

The lifecycle this file demonstrates
------------------------------------
1. Server defines tools: name + description + JSON Schema inputSchema
   + execution handler. (Schema describes; handler executes.)
2. Client discovers them: JSON-RPC `tools/list`.
3. Host converts MCP schemas -> LLM provider function-calling schemas.
4. LLM *requests* a call. It executes nothing.
5. Host validates (known tool? arguments match schema? permitted?)
   and executes via MCP `tools/call` on the right client.
6. Host appends the tool result to the conversation; LLM continues.
   Bounded loop: max iterations, stop when no more tool calls.

Roles: Host = the AI application (owns LLM + loop), Client = one
connection per server, Server = exposes Tools (model-controlled),
Resources (application-controlled), Prompts (user-controlled).

Key line: MCP is not an alternative to function calling. Function
calling is how the LLM expresses intent; MCP is how the application
discovers, routes, and executes that tool through a standard protocol.
"""

from __future__ import annotations

import asyncio
import itertools
import json
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable


# ----------------------------------------------------------------------
# Server side: tool definitions + handlers, JSON-RPC dispatch
# ----------------------------------------------------------------------

@dataclass
class ToolDefinition:
    name: str
    description: str
    input_schema: dict          # JSON Schema; tells the LLM the args


Handler = Callable[[dict], Awaitable[dict]]


class ToolNotFoundError(Exception):
    pass


class MCPServer:
    """Wraps existing API integrations in a standardized interface.
    MCP itself knows nothing about Splunk/Kubernetes — the handler
    is your business logic."""

    def __init__(self, name: str) -> None:
        self.name = name
        self._tools: dict[str, tuple[ToolDefinition, Handler]] = {}

    def register_tool(self, definition: ToolDefinition,
                      handler: Handler) -> None:
        self._tools[definition.name] = (definition, handler)

    async def handle_jsonrpc(self, request: dict) -> dict:
        """Mock transport: in production this arrives over stdio or
        Streamable HTTP (e.g. http://localhost:8000/mcp)."""
        method, params, req_id = (request["method"],
                                  request.get("params", {}),
                                  request["id"])
        try:
            if method == "tools/list":
                result = {"tools": [
                    {"name": d.name, "description": d.description,
                     "inputSchema": d.input_schema}
                    for d, _ in self._tools.values()]}
            elif method == "tools/call":
                result = await self._call_tool(params["name"],
                                               params.get("arguments", {}))
            else:
                raise ValueError(f"unknown method {method}")
            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        except Exception as error:  # structured error, never crash host
            return {"jsonrpc": "2.0", "id": req_id,
                    "error": {"message": str(error)}}

    async def _call_tool(self, name: str, arguments: dict) -> dict:
        if name not in self._tools:
            raise ToolNotFoundError(name)
        definition, handler = self._tools[name]
        validate_arguments(definition, arguments)
        content = await handler(arguments)
        return {"content": content, "structuredContent": content,
                "isError": False}


def validate_arguments(definition: ToolDefinition, arguments: dict) -> None:
    """Minimal JSON-Schema check (required + enum). Production: use a
    real validator, plus permission/human-approval gates for
    dangerous tools."""
    schema = definition.input_schema
    for required in schema.get("required", []):
        if required not in arguments:
            raise ValueError(f"{definition.name}: missing '{required}'")
    for key, spec in schema.get("properties", {}).items():
        if key in arguments and "enum" in spec \
                and arguments[key] not in spec["enum"]:
            raise ValueError(f"{definition.name}: '{key}' must be one "
                             f"of {spec['enum']}")


# --- Two servers: Splunk + Kubernetes -------------------------------

async def splunk_search(arguments: dict) -> dict:
    await asyncio.sleep(0.02)  # mock Splunk API call
    logs = ["ERROR db connection timeout"] * 3
    return {"service": arguments["service"],
            "time_range": arguments.get("time_range", "30m"),
            "total": 412, "sample_logs": logs}


async def kubectl_get_pods(arguments: dict) -> dict:
    await asyncio.sleep(0.02)  # mock Kubernetes API call
    return {"namespace": arguments["namespace"],
            "pods": "12/12 Running", "restarts": 0}


def build_servers() -> dict[str, MCPServer]:
    splunk = MCPServer("SplunkServer")
    splunk.register_tool(ToolDefinition(
        name="splunk_search",
        description="Search application logs in Splunk. Useful for "
                    "investigating production errors and timeouts.",
        input_schema={
            "type": "object",
            "properties": {
                "service": {"type": "string",
                            "description": "Service name"},
                "query": {"type": "string",
                          "description": "Splunk search query"},
                "time_range": {"type": "string",
                               "enum": ["15m", "30m", "1h", "24h"]},
            },
            "required": ["service", "query"],
        }), splunk_search)

    k8s = MCPServer("K8sServer")
    k8s.register_tool(ToolDefinition(
        name="kubectl_get_pods",
        description="List Kubernetes pods and health in a namespace.",
        input_schema={
            "type": "object",
            "properties": {
                "namespace": {"type": "string",
                              "description": "Kubernetes namespace"},
            },
            "required": ["namespace"],
        }), kubectl_get_pods)

    return {"splunk": splunk, "k8s": k8s}


# ----------------------------------------------------------------------
# Client side: one client connection per server
# ----------------------------------------------------------------------

@dataclass
class DiscoveredTool:
    server_name: str
    name: str
    description: str
    input_schema: dict

    @property
    def namespaced_name(self) -> str:
        """Tool names can collide across servers; namespace internally
        as (server, tool) and expose a unique name to the LLM."""
        return f"{self.server_name}__{self.name}"


class MCPClient:
    def __init__(self, server_name: str, server: MCPServer) -> None:
        self.server_name = server_name
        self._server = server
        self._ids = itertools.count(1)
        self.tools: list[DiscoveredTool] = []

    async def _request(self, method: str, params: dict) -> dict:
        request = {"jsonrpc": "2.0", "id": next(self._ids),
                   "method": method, "params": params}
        print(f"  [JSON-RPC -> {self.server_name}] "
              f"{json.dumps(request)}")
        response = await self._server.handle_jsonrpc(request)
        if "error" in response:
            raise RuntimeError(response["error"]["message"])
        return response["result"]

    async def list_tools(self) -> list[DiscoveredTool]:
        """tools/list: discovery. Client learns name/description/
        schema — never the implementation."""
        result = await self._request("tools/list", {})
        self.tools = [DiscoveredTool(self.server_name, t["name"],
                                     t["description"],
                                     t["inputSchema"])
                      for t in result["tools"]]
        return self.tools

    async def call_tool(self, name: str, arguments: dict) -> dict:
        """tools/call: execution."""
        return await self._request(
            "tools/call", {"name": name, "arguments": arguments})


class MCPManager:
    """Host-side manager: many clients, one routing table. The LLM
    sees one unified tool list and doesn't know servers exist."""

    def __init__(self) -> None:
        self.clients: dict[str, MCPClient] = {}
        self.routing: dict[str, DiscoveredTool] = {}

    async def connect_all(self, servers: dict[str, MCPServer]) -> None:
        for name, server in servers.items():
            client = MCPClient(name, server)
            self.clients[name] = client
            for tool in await client.list_tools():
                self.routing[tool.namespaced_name] = tool
        print(f"[host] discovered tools: {list(self.routing)}")

    async def call(self, namespaced_name: str,
                   arguments: dict) -> dict:
        tool = self.routing.get(namespaced_name)
        if tool is None:  # only allow discovered tools
            raise ValueError(f"unknown tool {namespaced_name}")
        return await self.clients[tool.server_name].call_tool(
            tool.name, arguments)


# ----------------------------------------------------------------------
# Host bridge: MCP schema -> LLM schema -> tool call -> MCP execution
# ----------------------------------------------------------------------

def convert_to_llm_tool(tool: DiscoveredTool) -> dict:
    """Adapter to the provider's function-calling format (OpenAI-style
    here). The model doesn't need to know the tool came from MCP."""
    return {"type": "function", "name": tool.namespaced_name,
            "description": tool.description,
            "parameters": tool.input_schema}


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass
class LLMResponse:
    text: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)


class MockLLM:
    """Scripted stand-in: first turn requests both tools, second turn
    answers from the tool results appended to the conversation."""

    async def chat(self, messages: list[dict],
                   tools: list[dict]) -> LLMResponse:
        tool_results = [m for m in messages if m["role"] == "tool"]
        if not tool_results:
            names = {t["name"] for t in tools}
            calls = []
            if "splunk__splunk_search" in names:
                calls.append(ToolCall(
                    "call_1", "splunk__splunk_search",
                    {"service": "payment-service",
                     "query": "ERROR OR timeout",
                     "time_range": "30m"}))
            if "k8s__kubectl_get_pods" in names:
                calls.append(ToolCall(
                    "call_2", "k8s__kubectl_get_pods",
                    {"namespace": "payments"}))
            return LLMResponse(tool_calls=calls)
        return LLMResponse(text=(
            "Found 412 DB connection timeouts in payment-service in "
            "the last 30m; all 12 pods are Running with no restarts, "
            "so this looks like a database/pool issue, not infra."))


async def run_agent(user_request: str, manager: MCPManager,
                    llm: MockLLM, max_iterations: int = 10) -> str:
    """The agent tool-calling loop. The LLM requests; the Host
    validates, executes through MCP, and returns results."""
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": user_request}]
    llm_tools = [convert_to_llm_tool(t)
                 for t in manager.routing.values()]
    print(f"[host] exposing {len(llm_tools)} tools to LLM: "
          f"{[t['name'] for t in llm_tools]}")

    for iteration in range(1, max_iterations + 1):
        response = await llm.chat(messages, llm_tools)
        if not response.tool_calls:
            return response.text or ""

        for call in response.tool_calls:
            print(f"[llm] requests {call.name}({call.arguments}) "
                  f"— requested, not executed")
            try:
                result = await manager.call(call.name, call.arguments)
                content: Any = result["structuredContent"]
            except Exception as error:
                content = {"error": True, "message": str(error)}
            print(f"[host] executed via MCP -> {content}")
            messages.append({"role": "assistant", "tool_call": call.id})
            messages.append({"role": "tool", "tool_call_id": call.id,
                             "content": content})
    return "Maximum tool iterations reached"


async def main() -> None:
    manager = MCPManager()
    await manager.connect_all(build_servers())
    answer = await run_agent(
        "Find payment-service errors and check pod health",
        manager, MockLLM())
    print(f"\n[agent] {answer}")


if __name__ == "__main__":
    asyncio.run(main())
