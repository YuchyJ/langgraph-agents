# MCP Tool Communication — Study Notes

Companion to [`examples/mcp_tool_communication.py`](../examples/mcp_tool_communication.py).
Distilled from a ChatGPT study session (loop engineering / A2A / MCP).

## What MCP solves

Without MCP, every agent hand-writes custom integrations to Splunk,
Kubernetes, Jira, GitLab, Prometheus… and five agents re-implement the
same integrations five times. MCP standardizes how an AI application
discovers and interacts with external tools and contextual resources:
one protocol, many servers, reused by every host.

> MCP is not an alternative to function calling. Function calling is
> how the LLM expresses intent to invoke a tool; MCP is how the
> application discovers, routes, and executes that tool.

## Architecture: Host / Client / Server

| Component | Responsibility |
|---|---|
| MCP Host | The AI application; owns conversation, LLM calls, execution loop |
| MCP Client | Manages one connection to one MCP server |
| MCP Server | Exposes tools, resources, prompts |

One host manages many clients (one session per server). The host owns
the LLM interaction; the client owns protocol communication; the server
owns capabilities.

Three primitives:

| Primitive | Controlled by | Purpose | Example |
|---|---|---|---|
| Tools | Model | Execute actions | `splunk_search`, `kubectl_get_pods` |
| Resources | Application | Contextual data | `incident://12345` |
| Prompts | User | Reusable templates | `root_cause_analysis` |

MCP tools are not LLMs — they are callable capabilities.

## Server side

A tool = **name + description + JSON Schema `inputSchema` + handler**.
The schema tells the LLM what arguments it may provide; it executes
nothing. The handler is your existing business logic (the actual
Splunk/Kubernetes API call) — MCP wraps it in a standard interface.

With the official Python SDK the schema is derived from the function
signature and docstring:

```bash
pip install "mcp[cli]"
uv run mcp dev splunk_server.py                       # local dev
uv run mcp run splunk_server.py --transport streamable-http
# endpoint: http://localhost:8000/mcp
```

```python
from mcp.server import MCPServer

mcp = MCPServer("SplunkServer")

@mcp.tool()
async def splunk_search(service: str, query: str,
                        time_range: str = "30m") -> dict:
    """Search application logs in Splunk."""
    logs = await splunk_api.search(service, query, time_range)
    return {"total": len(logs), "logs": logs}
```

(SDK names as presented in the study session; verify against the SDK
version you install.)

## Client side: discovery and execution

Two operations to remember, over JSON-RPC:

- **`tools/list`** — discover tool definitions (name, description,
  inputSchema). The client never learns the implementation.
- **`tools/call`** — execute a selected tool with arguments.

```python
from mcp import Client

async with Client("http://localhost:8000/mcp") as client:
    tools = await client.list_tools()
    result = await client.call_tool(
        "splunk_search",
        {"service": "payment-service", "query": "ERROR OR timeout"})
```

## The Host bridge (the part beginners get wrong)

MCP does not make the LLM call tools. The Host is the bridge:

```
MCP tool schema -> convert -> LLM provider tool schema
LLM returns a function call (a request; nothing executed yet)
Host validates: known tool? args match schema? permitted?
Host executes via MCP client (tools/call) on the right server
Host appends tool result to conversation, calls LLM again
... bounded loop until no more tool calls / max iterations
```

Quiz traps from the session: the LLM does **not** execute the call;
the JSON Schema does **not** execute anything; the MCP server does not
detect LLM responses. The Host validates, routes, executes, returns.

## Multiple servers

Expose one unified tool list to the LLM; keep a routing table
`tool -> client` in the host. Namespace tools internally as
`(server_name, tool_name)` — names collide across servers. Manage
client lifecycles with proper async context management so connections
close on errors/shutdown.

## Production considerations

| Concern | Approach |
|---|---|
| Too many tools (500 schemas kill context + selection accuracy) | Semantic tool retrieval, top-k per request |
| Name collisions | Namespaced registry |
| Server unavailable | Timeout, retry, circuit breaker |
| Invalid arguments | JSON Schema validation before dispatch |
| Dangerous operations | Permission checks, human approval gates |
| Large results | Filtering, pagination, summarization |
| Tool changes | Refresh discovery, handle list-changed notifications |
| Authentication | Per-server credentials, least privilege |
| Observability | Trace IDs across LLM → client → server |

Tool retrieval is an application-level optimization, not an MCP
requirement.

## Next

Resources vs Tools vs Prompts in depth; transport (stdio vs
Streamable HTTP, auth); MCP security (OAuth, prompt injection, tool
permissions); MCP inside multi-agent systems (per-agent clients and
registries). See the study checklist in the repo README.

## Who uses the MCP client — LLM or your code?

Your code only, same as A2A. Tool *schemas* (name, description,
inputSchema) go into the LLM prompt; the LLM returns a tool-call
request; your Host code validates it and executes it through the MCP
client (`tools/call`), then appends the result to the conversation.
The LLM never holds the client and never touches the network — that
gap is where validation, permissions, timeouts, and tracing live.
