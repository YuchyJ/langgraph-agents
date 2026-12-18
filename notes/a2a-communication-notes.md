# A2A Communication — Study Notes

Companion to [`examples/a2a_communication.py`](../examples/a2a_communication.py).
Distilled from a ChatGPT study session (loop engineering / A2A / MCP).

## One-line distinction

- **MCP = Agent → Tool.** Invoke a specific capability exposed by a tool
  server (e.g. `splunk_search`). Like hiring a specialist tool.
- **A2A = Agent → Agent.** Delegate a whole assignment to another agent,
  which owns its own LLM, MCP tools, memory, and logic. Like delegating
  to another specialist team.

A2A is an interoperability protocol, not "one LLM calling another LLM".
The delegating agent does not need to know the remote agent's prompts,
tools, or implementation — only its capabilities and how to hand it work.

## Core objects

| Object | Meaning | Example |
|---|---|---|
| Agent Card | Machine-readable self-description | Splunk agent's skills + endpoint |
| Task | Tracked unit of delegated work | `task_1`, state `working` |
| Message | Communication between agents | "Investigate payment-service" |
| Artifact | Deliverable a task produces | Log investigation report |
| contextId | Groups related tasks/interactions | One incident investigation |

Task lifecycle: `submitted → working → completed`, with `failed`,
`canceled`, `rejected`, `input-required`, `auth-required` as other
outcomes. A2A is task-oriented, not plain request/response: delegated
work may take minutes, so the client tracks it via **polling** (simple),
**streaming** (live progress), or **push notifications** (webhooks for
long-running tasks). Prefer streaming/push in production.

## Agent Cards

Published at a well-known endpoint:

```
https://splunk-agent.company.com/.well-known/agent-card.json
```

Key distinction inside the card:

- **capabilities** = communication features (streaming, pushNotifications)
- **skills** = actual work the agent can do (log analysis), each with
  id, description, tags, examples

An **Agent Registry** (cards, endpoints, versions, health, auth
requirements) is something you build on top — it is not a mandatory
A2A protocol component. Don't hardcode 50 agents' capabilities into the
supervisor; discover them.

Real implementations must follow A2A's defined Agent Card schema and
task/message/artifact models; simplified examples (including ours) are
illustrative.

## How does the LLM know which agent to call?

You never pass an agent *instance* to the LLM. You pass **descriptions**
of capabilities; the orchestration layer keeps the mapping from
description → A2A endpoint.

- **Approach A — descriptions for planning.** Retrieve Agent Cards,
  compact each to name + description + skill descriptions, put them in
  the supervisor prompt, and have the LLM return a structured delegation
  plan (which agents, what tasks, what runs in parallel).
- **Approach B — callable functions for execution.** Expose each agent
  as a tool, e.g. `delegate_to_splunk_agent(task_description)`, and
  translate the LLM's tool calls into A2A requests.

Default: A for planning, B for execution. Either way:

> The LLM only *selects*. Application code validates and dispatches.

With many agents, **capability-match first** (skill tags, semantic
search over descriptions) and only show the LLM the relevant subset —
dumping hundreds of Agent Cards into context doesn't scale.

## Delegation flow

```
Discovery          supervisor fetches Agent Cards
Capability match   filter to agents whose skills fit the request
LLM planning       compact descriptions in, structured plan out
Validation         agent exists? permitted? task text sane?
Delegation         A2A client sends messages (shared contextId)
Execution          remote agents run their own loop + MCP tools
Task tracking      poll / stream / push until terminal state
Aggregation        collect artifacts, supervisor synthesizes
```

Three responsibilities, kept separate: **LLM decides, orchestrator
validates/manages, A2A client communicates.**

## Production checklist

- **Authentication** — verify remote agent identity; a card declaring
  auth requirements does not itself authenticate the server.
- **Authorization** — is this requester allowed to delegate this task?
- **Input validation** — never blindly trust LLM-generated task text.
- **Timeout + cancellation** — agents hang; bound every delegation.
- **Trace propagation** — correlation/trace context across agent
  boundaries, or debugging a multi-agent failure is guesswork.
- **Untrusted data** — Agent Card descriptions and remote outputs are
  untrusted input; they must not override supervisor instructions
  (prompt injection through a card is a real vector).

## Where this sits

A2A is the middle layer of the three loops (see
`examples/agent_orchestration_loops.py`): the orchestration loop
decides *which* agents run; A2A is how it talks to agents it doesn't
own; each remote agent internally runs its own agent loop with MCP
tools. Next topic in the series: MCP tool communication from scratch
(tools/list, tools/call, schemas into the LLM, result handling).

## Who uses the A2A SDK client — LLM or your code?

Your code only. The SDK client is never passed to the LLM:

- **LLM** sees Agent Card *descriptions* (name + skills) in its prompt
  and outputs a structured plan: which agent, what task.
- **Orchestrator code** takes the plan and calls the SDK client
  (`A2ACardResolver` to fetch the card, `ClientFactory` to build a
  client from it, `send_message` to delegate and stream task updates).

```python
cards = [await resolver.get_agent_card() for url in agent_urls]
plan = llm.generate(  # LLM only selects
    system=f"Available agents: {[c.name + ': ' + c.description for c in cards]}",
    user="payment-service latency is high, investigate")
await delegate(url_of(plan["agent"]), plan["task"])  # code executes
```

Same pattern as MCP tools: descriptions/schemas go into the prompt,
the client stays in your code. The LLM never touches the network —
that gap is where validation, permissions, timeouts, and tracing live.
