# LangGraph Agents — Production Agentic Workflow Patterns

Patterns from building agentic systems with [LangGraph](https://github.com/langchain-ai/langgraph) in production: stateful graphs instead of prompt chains, retrieval as a governed tool, and tracing on every step so failures are debuggable.

> This repository contains my own example implementations of the patterns. No employer code or data.

## Why a graph, not a chain

Real agent tasks branch, retry, and ask for more information. A linear chain can't express "search again with a broader query if the first retrieval was thin" or "stop and ask a human before sending anything externally." LangGraph's explicit state machine makes those paths visible, testable, and resumable — the graph state is checkpointed, so a long-running task survives process restarts.

## Patterns in this repo

### 1. Research agent with a retrieval loop (`examples/research_agent.py`)

A minimal but complete example: plan → retrieve → judge sufficiency → (retrieve again | answer). The sufficiency check is the part most demos omit; without it, agents answer confidently from thin evidence.

```mermaid
flowchart LR
    A[Plan] --> B[Retrieve]
    B --> C{Enough evidence?}
    C -- no --> B
    C -- yes --> D[Synthesize answer<br/>with citations]
```

### 2. Retrieval as a governed tool

In production, agents don't query vector stores directly. They call a shared retrieval service (exposed over MCP) that enforces per-user access control and returns cited chunks. The agent gets evidence; the platform keeps governance. See [enterprise-rag](https://github.com/YuchyJ/enterprise-rag) for the retrieval side.

### 3. Human-in-the-loop gates

Anything irreversible — sending a message, filing a record, sending anything externally — goes through an interrupt node. The graph pauses, a human approves or edits, and execution resumes from the checkpoint. The approval is part of the state, not a side channel.

### 4. Tracing everything

Every node execution is traced (Langfuse in production) with inputs, outputs, latency, and token counts. When an agent misbehaves, the trace shows which node made the wrong turn — debugging agents without traces is guesswork.

### 5. Agent orchestration & the three loops (`examples/agent_orchestration_loops.py`)

Dependency-free runnable demo of the three nested control loops in a multi-agent system, using a log-debugging scenario (Splunk / Kubernetes / Code agents in parallel, dynamic replanning to a Database agent, RCA synthesis):

- **Agent loop** (inner) — one agent: observe → decide → call tool, bounded by a step budget.
- **Orchestration loop** (middle) — supervisor schedules a task DAG, runs agent loops in parallel, evaluates, replans/retries, bounded by max iterations.
- **Workflow loop** (outer) — incident lifecycle state machine with checkpointing: pauses at `AWAITING_APPROVAL`, resumes from checkpoint when the approval event arrives.

```bash
python examples/agent_orchestration_loops.py
```

```mermaid
flowchart TB
    subgraph Workflow["Workflow loop (outer)"]
        R[RECEIVED] --> I[INVESTIGATING] --> RC[ROOT_CAUSE_IDENTIFIED]
        RC --> AP[AWAITING_APPROVAL<br/>checkpoint + pause]
        AP -->|approval event| RM[REMEDIATING] --> V[VERIFYING] --> CL[CLOSED]
    end
    subgraph Orchestration["Orchestration loop (middle)"]
        T1[T1 Splunk] & T2[T2 K8s] & T3[T3 Code] -->|replan: db timeout| T5[T5 Database]
        T1 & T2 & T3 & T5 --> T4[T4 RCA]
    end
    I -.-> Orchestration
    T4 -.-> RC
```

### 6. A2A communication (`examples/a2a_communication.py`, notes in `notes/a2a-communication-notes.md`)

Dependency-free runnable demo of Agent-to-Agent delegation: Agent Card discovery at `/.well-known/agent-card.json`, an application-built registry, capability matching before planning, passing compact skill *descriptions* (never agent instances) to the LLM, plan validation by orchestrator code, and the task lifecycle (submitted → working → completed) with artifacts and a shared `contextId`. MCP is agent → tool; A2A is agent → agent.

```bash
python examples/a2a_communication.py
```

```mermaid
flowchart LR
    D[Discovery<br/>Agent Cards] --> M[Capability<br/>matching]
    M --> P[LLM planning<br/>descriptions in,<br/>plan out]
    P --> V[Validation<br/>orchestrator code]
    V --> DL[Delegation<br/>A2A client]
    DL --> E[Remote agents<br/>own loop + MCP tools]
    E --> A[Artifacts] --> S[Supervisor<br/>synthesis]
```

### 7. MCP tool communication (`examples/mcp_tool_communication.py`, notes in `notes/mcp-tool-communication-notes.md`)

Dependency-free runnable demo of the MCP lifecycle with mocked JSON-RPC transport: server tool definitions (name + description + JSON Schema + handler), `tools/list` discovery across two servers (Splunk, Kubernetes), namespaced routing, MCP-schema → LLM-schema conversion, and the bounded host loop — the LLM requests a call, the Host validates and executes it via `tools/call`, results go back into the conversation. MCP is not an alternative to function calling: function calling expresses intent, MCP discovers/routes/executes.

```bash
python examples/mcp_tool_communication.py
```

```mermaid
sequenceDiagram
    participant LLM
    participant Host as Host (your code)
    participant Client as MCP Client
    participant Server as MCP Server
    Host->>Client: tools/list (discovery)
    Client->>Server: JSON-RPC tools/list
    Server-->>Host: tool schemas
    Host->>LLM: schemas in prompt
    LLM-->>Host: tool call request (nothing executed)
    Host->>Host: validate tool + arguments
    Host->>Client: tools/call
    Client->>Server: JSON-RPC tools/call
    Server-->>Host: tool result
    Host->>LLM: result appended to conversation
    LLM-->>Host: final answer
```

## Agentic engineering study checklist

Topics to work through with pseudocode/runnable examples, in order. Done items link to the example in this repo.

- [x] Agent orchestration & control flow — supervisor, DAG scheduling, replanning (`examples/agent_orchestration_loops.py`)
- [x] Loop engineering — agent / orchestration / workflow loops (`examples/agent_orchestration_loops.py`)
- [x] A2A communication — Agent Cards, registry, delegation, task lifecycle (`examples/a2a_communication.py`)
- [x] MCP tool communication — client/server, tools/list, tools/call, schemas into the LLM (`examples/mcp_tool_communication.py`)
- [ ] **Context engineering & state management** (must learn) — how agents share context, manage state, preserve workflow information. Pseudocode: `StateStore`, `ContextManager`, state propagation, checkpointing.
- [ ] **Memory engineering** (must learn) — short-term, long-term, episodic, semantic memory. Pseudocode: memory retrieval, write, ranking, consolidation, TTL.
- [ ] **Reliability & fault tolerance** (must learn) — how agents recover from failures. Pseudocode: retry, timeout, circuit breaker, idempotency, fallback, Saga.
- [ ] **Observability & distributed tracing** (must learn) — what happened across agents and tools. Pseudocode: trace, spans, correlation IDs, metrics, logging.
- [ ] **Evaluation & guardrails** (must learn) — measure agent quality, prevent unsafe behavior. Pseudocode: evaluator, critic, validation, approval gates.
- [ ] **Security & authorization** (must learn) — identity, RBAC, secrets, prompt injection, permissions. Pseudocode: policy engine, authorization, tool permission checks.
- [ ] **Async execution & event-driven architecture** (important) — long-running workflows, Kafka, streaming, event-driven agents. Pseudocode: event bus, producer, consumer, task resumption.
- [ ] **Code execution & sandboxing** (important) — let agents execute Python/SQL/shell safely. Pseudocode: sandbox, execution limits, output validation.
- [ ] **Model routing & cost optimization** (important) — choose models by complexity, latency, cost. Pseudocode: `ModelRouter`, fallback models, token budgets, caching.
- [ ] **Production deployment & scaling** (important) — deploy and operate distributed agent systems. Pseudocode: worker pools, queues, autoscaling, health checks.

### Advanced subtopics (under the checklist above)

- Context & state: context isolation between subagents, context compression/summarization budgets, schema-versioned state contracts
- Memory: memory poisoning / stale-memory invalidation, per-user memory isolation, retrieval ranking evaluation
- Reliability: error taxonomy (transient vs permanent vs human-needed), compensation design, loop/oscillation detection between agents
- Observability: cost-per-successful-task accounting, trace sampling, replaying a failed run from its trace
- Evaluation: golden datasets per task slice, LLM-as-judge calibration, regression gates in CI
- Security: indirect prompt injection via tool results and Agent Cards, tool permission tiers (read vs write vs approval), secrets handling for MCP servers
- Async/events: backpressure, exactly-once illusions (idempotent consumers), dead-letter handling
- Deployment: graceful shutdown/draining in-flight agent tasks, canary rollout of prompt/model changes

### Repo-level gaps (not topics — engineering hygiene)

- [x] Tests for each example (`tests/test_examples.py`, 10 tests: DAG scheduling/replanning, checkpoint resume, capability filtering, plan validation, MCP discovery/routing/argument validation, agent round trip — `python -m unittest discover tests`)
- [ ] One real-SDK integration example (actual `a2a-sdk` / `mcp` package, not mocks) once the concepts are solid
- [x] Architecture diagram per example (mermaid in README: orchestration loops, A2A flow, MCP sequence)
- [ ] `requirements.txt` / pinned versions for the examples that need dependencies

## Running the example

```bash
pip install langgraph
python examples/research_agent.py
```

The example uses a stub retriever and a stub "judge" so it runs without API keys; swap in a real LLM and retriever to make it live. The orchestration and A2A examples need no dependencies at all.

## Tech stack

LangGraph · LangChain · MCP · A2A · Langfuse · Python

## About

Built by [Yuchy Jiang](https://github.com/YuchyJ), AI Engineer / Data Scientist. Rice MSDS '25 · Fudan Applied Math '24.
