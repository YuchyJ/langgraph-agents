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

Anything irreversible — sending a message, filing a record, spending money — goes through an interrupt node. The graph pauses, a human approves or edits, and execution resumes from the checkpoint. The approval is part of the state, not a side channel.

### 4. Tracing everything

Every node execution is traced (Langfuse in production) with inputs, outputs, latency, and token counts. When an agent misbehaves, the trace shows which node made the wrong turn — debugging agents without traces is guesswork.

## Running the example

```bash
pip install langgraph
python examples/research_agent.py
```

The example uses a stub retriever and a stub "judge" so it runs without API keys; swap in a real LLM and retriever to make it live.

## Tech stack

LangGraph · LangChain · MCP · Langfuse · Python

## About

Built by [Yuchy Jiang](https://github.com/YuchyJ), AI Engineer / Data Scientist. Rice MSDS '25 · Fudan Applied Math '24.
