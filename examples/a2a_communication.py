"""
A2A (Agent-to-Agent) communication — runnable demo.

Distilled from a ChatGPT study session on loop engineering / A2A / MCP
(https://chatgpt.com/share/6b24c58e-6074-83ea-a4ef-ca49f6d51c31).
The chat was pseudocode; this file turns it into a self-contained,
dependency-free Python program you can run:

    python3 a2a_communication.py

Core idea
---------
MCP = Agent -> Tool   (invoke a specific capability; like hiring a tool)
A2A = Agent -> Agent  (delegate a whole assignment to another agent,
                       which owns its own LLM + MCP tools + logic)

A2A is an interoperability protocol, not "one LLM calling another LLM".
The pieces modelled here:

  Agent Card   machine-readable self-description an agent publishes at
               /.well-known/agent-card.json
               capabilities = communication features (streaming, push)
               skills       = actual work it can do (log analysis)
  Registry     application-built directory of discovered cards
               (NOT a mandatory A2A protocol component)
  Client/Server supervisor is the A2A client; each specialist agent
               runs an A2A server wrapping its internal logic
  Task         tracked unit of delegated work (submitted -> working
               -> completed / failed / canceled / input-required ...)
  Message      communication between agents
  Artifact     the deliverable a task produces
  contextId    groups related tasks/interactions

How the LLM picks an agent (the part people get wrong):
  You never pass an agent *instance* to the LLM. You pass compact
  *descriptions* of skills (Approach A: planning) or expose delegation
  as callable functions (Approach B: tool-style execution). The LLM
  only *selects*; your orchestrator code validates and dispatches.
  With many agents, capability-match/filter first — don't dump every
  Agent Card into the context.

Everything remote is mocked in-process, so the protocol shape —
discovery, matching, planning, validation, dispatch, task lifecycle
polling, artifact aggregation — is the real subject.
"""

from __future__ import annotations

import asyncio
import itertools
import uuid
from dataclasses import dataclass, field
from enum import Enum


# ----------------------------------------------------------------------
# Agent Cards: how agents introduce themselves
# ----------------------------------------------------------------------

@dataclass
class Skill:
    id: str
    name: str
    description: str
    tags: list[str]
    examples: list[str] = field(default_factory=list)


@dataclass
class AgentCard:
    name: str
    description: str
    url: str
    version: str = "1.0.0"
    capabilities: dict = field(default_factory=lambda: {
        "streaming": True, "pushNotifications": True})
    skills: list[Skill] = field(default_factory=list)
    default_input_modes: list[str] = field(default_factory=lambda: ["text"])
    default_output_modes: list[str] = field(default_factory=lambda: ["text"])

    def compact(self) -> dict:
        """What actually goes into the LLM prompt: descriptions only."""
        return {"name": self.name, "description": self.description,
                "skills": [s.description for s in self.skills]}


# Each specialist agent publishes its card at a well-known endpoint.
# Mocked here as a dict of URL -> card JSON.
WELL_KNOWN: dict[str, AgentCard] = {
    "https://splunk-agent.company.com": AgentCard(
        name="SplunkAgent",
        description="Searches and analyzes application logs",
        url="https://splunk-agent.company.com",
        skills=[Skill("log_analysis", "Application Log Analysis",
                      "Search and analyze application logs",
                      ["splunk", "logs", "debugging", "error analysis"],
                      ["Find timeout errors in payment-service"])]),
    "https://k8s-agent.company.com": AgentCard(
        name="K8sAgent",
        description="Investigates Kubernetes infrastructure",
        url="https://k8s-agent.company.com",
        skills=[Skill("infra_health", "Infrastructure Health",
                      "Check pod health and resource utilization",
                      ["kubernetes", "pods", "infrastructure"])]),
    "https://db-agent.company.com": AgentCard(
        name="DatabaseAgent",
        description="Investigates database performance",
        url="https://db-agent.company.com",
        skills=[Skill("db_diagnostics", "Database Diagnostics",
                      "Investigate database connection latency and pools",
                      ["database", "connection pool", "latency"])]),
    "https://billing-agent.company.com": AgentCard(
        name="BillingAgent",
        description="Answers billing and invoice questions",
        url="https://billing-agent.company.com",
        skills=[Skill("billing", "Billing Support",
                      "Look up invoices and charges",
                      ["billing", "invoice"])]),
}


async def discover_agent(agent_url: str) -> AgentCard:
    """GET {url}/.well-known/agent-card.json, then validate it.
    Treat card contents as untrusted data in production."""
    await asyncio.sleep(0.01)
    card = WELL_KNOWN[agent_url]          # mock HTTP GET
    assert card.name and card.skills      # mock validate_agent_card()
    print(f"  [discovery] {agent_url}/.well-known/agent-card.json"
          f" -> {card.name} v{card.version}")
    return card


class AgentRegistry:
    """Directory of discovered agents: card, endpoint, health, auth.
    You build this; A2A does not mandate a registry component."""

    def __init__(self) -> None:
        self._cards: dict[str, AgentCard] = {}

    async def discover(self, urls: list[str]) -> list[AgentCard]:
        for url in urls:
            card = await discover_agent(url)
            self._cards[card.name] = card
        return list(self._cards.values())

    def get(self, name: str) -> AgentCard:
        return self._cards[name]


def capability_matcher(request: str, cards: list[AgentCard],
                       top_k: int = 3) -> list[AgentCard]:
    """Filter before planning: with hundreds of agents, retrieve the
    relevant cards (tags / semantic search) instead of dumping all
    of them into the LLM context."""
    words = set(request.lower().replace("-", " ").split())
    scored = []
    for card in cards:
        tags = {t for s in card.skills for t in s.tags}
        desc_words = set(card.description.lower().split())
        score = len(words & tags) * 2 + len(words & desc_words)
        scored.append((score, card))
    ranked = [c for s, c in sorted(scored, key=lambda x: -x[0]) if s > 0]
    return ranked[:top_k]


# ----------------------------------------------------------------------
# Message / Task / Artifact + task lifecycle
# ----------------------------------------------------------------------

class TaskState(Enum):
    SUBMITTED = "submitted"
    WORKING = "working"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELED = "canceled"
    INPUT_REQUIRED = "input-required"
    AUTH_REQUIRED = "auth-required"


TERMINAL = {TaskState.COMPLETED, TaskState.FAILED, TaskState.CANCELED}


@dataclass
class Message:
    role: str                      # "user" (delegating) / "agent"
    parts: list[str]
    context_id: str


@dataclass
class Artifact:
    name: str
    parts: list[dict]


@dataclass
class A2ATask:
    id: str
    agent_name: str
    message: Message
    state: TaskState = TaskState.SUBMITTED
    artifacts: list[Artifact] = field(default_factory=list)
    history: list[Message] = field(default_factory=list)

    def is_terminal(self) -> bool:
        return self.state in TERMINAL


# ----------------------------------------------------------------------
# A2A server side: each specialist agent wraps its internal logic.
# Internally it would run its own agent loop + MCP tools; the client
# neither knows nor cares.
# ----------------------------------------------------------------------

MOCK_FINDINGS = {
    "SplunkAgent": {"database_timeouts": 412,
                    "affected_service": "payment-service"},
    "K8sAgent": {"pods": "12/12 Running", "restarts": 0},
    "DatabaseAgent": {"pool_size": 50, "active": 50, "waiting": 137},
}


class A2AServer:
    """One per specialist agent, independently deployed in production."""

    def __init__(self, card: AgentCard) -> None:
        self.card = card
        self._tasks: dict[str, A2ATask] = {}
        self._counter = itertools.count(1)

    async def send_message(self, message: Message) -> A2ATask:
        """Accept delegated work; return immediately with a Task.
        Execution continues asynchronously — A2A is task-oriented,
        not plain request/response."""
        task = A2ATask(id=f"task_{next(self._counter)}",
                       agent_name=self.card.name, message=message,
                       history=[message])
        self._tasks[task.id] = task
        asyncio.create_task(self._execute(task))
        return task

    async def _execute(self, task: A2ATask) -> None:
        task.state = TaskState.WORKING
        await asyncio.sleep(0.15)  # internal LLM + MCP tool calls
        task.artifacts.append(Artifact(
            name=f"{self.card.name} Report",
            parts=[MOCK_FINDINGS.get(self.card.name, {"note": "done"})]))
        task.state = TaskState.COMPLETED

    async def get_task(self, task_id: str) -> A2ATask:
        return self._tasks[task_id]


# In production these are separate services reached over HTTP; here the
# "network" is a dict from card URL to server object.
SERVERS: dict[str, A2AServer] = {}


# ----------------------------------------------------------------------
# A2A client side: the supervisor delegates through this
# ----------------------------------------------------------------------

class A2AClient:
    def __init__(self, registry: AgentRegistry) -> None:
        self.registry = registry

    async def send_message(self, agent_name: str, text: str,
                           context_id: str) -> A2ATask:
        card = self.registry.get(agent_name)
        server = SERVERS[card.url]
        message = Message(role="user", parts=[text],
                          context_id=context_id)
        task = await server.send_message(message)
        print(f"  [A2A] -> {agent_name}: {text!r} "
              f"({task.id}, {task.state.value})")
        return task

    async def collect(self, tasks: list[A2ATask],
                      timeout: float = 10.0) -> list[A2ATask]:
        """Track lifecycle. Polling shown; production prefers
        streaming or push notifications for long-running tasks."""
        async def wait(task: A2ATask) -> A2ATask:
            server = SERVERS[self.registry.get(task.agent_name).url]
            elapsed = 0.0
            while not task.is_terminal():
                await asyncio.sleep(0.05)
                elapsed += 0.05
                if elapsed > timeout:      # timeout + cancellation
                    task.state = TaskState.CANCELED
                    break
                task = await server.get_task(task.id)
            print(f"  [A2A] <- {task.agent_name}: {task.state.value} "
                  f"artifacts={[a.parts for a in task.artifacts]}")
            return task
        return list(await asyncio.gather(*(wait(t) for t in tasks)))


# ----------------------------------------------------------------------
# Passing agents to the LLM
# ----------------------------------------------------------------------

@dataclass
class Delegation:
    agent: str
    task: str


def planner_generate(request: str,
                     candidates: list[AgentCard]) -> list[Delegation]:
    """Approach A (planning): compact skill descriptions go into the
    prompt; the LLM returns a structured delegation plan.

    Mocked with keyword rules. The real prompt looks like:

        You are a supervisor agent. Available agents:
        {json of [card.compact() for card in candidates]}
        Given the request, identify relevant agents, decide what can
        run in parallel, return structured delegation requests.
        Do not execute the investigation yourself.

    Approach B (execution) instead exposes each agent as a callable
    function, e.g. delegate_to_splunk_agent(task_description), and
    translates the LLM's tool calls into A2A requests. A for planning,
    B for execution is a good default; either way the LLM only
    *selects* — application code validates and dispatches.
    """
    plan = []
    for card in candidates:
        plan.append(Delegation(
            agent=card.name,
            task=f"Investigate payment-service latency "
                 f"({card.skills[0].description.lower()})"))
    return plan


def validate_plan(plan: list[Delegation],
                  candidates: list[AgentCard]) -> list[Delegation]:
    """Never blindly trust an LLM-generated plan: agent must exist in
    the candidate set, task text must be sane, permissions checked."""
    allowed = {c.name for c in candidates}
    validated = [d for d in plan if d.agent in allowed and d.task.strip()]
    dropped = [d.agent for d in plan if d not in validated]
    if dropped:
        print(f"  [validate] dropped invalid delegations: {dropped}")
    return validated


# ----------------------------------------------------------------------
# Supervisor: discovery -> matching -> planning -> delegation -> RCA
# ----------------------------------------------------------------------

class SupervisorAgent:
    def __init__(self) -> None:
        self.registry = AgentRegistry()
        self.client = A2AClient(self.registry)

    async def investigate(self, user_request: str) -> str:
        context_id = f"ctx_{uuid.uuid4().hex[:8]}"
        print(f"[supervisor] request: {user_request!r} "
              f"(contextId={context_id})")

        # 1. Discover available agents via their Agent Cards
        cards = await self.registry.discover(list(WELL_KNOWN))

        # 2. Capability matching: relevant agents only (BillingAgent
        #    is discovered but filtered out for this request)
        candidates = capability_matcher(user_request, cards)
        print(f"[supervisor] candidates: {[c.name for c in candidates]}")

        # 3. LLM creates delegation plan from compact descriptions
        plan = planner_generate(user_request, candidates)

        # 4. Orchestrator validates selection + permissions
        plan = validate_plan(plan, candidates)

        # 5. Dispatch through A2A (parallel; same contextId)
        tasks = await asyncio.gather(*(
            self.client.send_message(d.agent, d.task, context_id)
            for d in plan))

        # 6. Track task lifecycle until terminal
        results = await self.client.collect(list(tasks))

        # 7. Aggregate artifacts into a final report
        evidence = {t.agent_name: t.artifacts[0].parts[0]
                    for t in results if t.artifacts}
        root_cause = (
            "DB connection pool exhaustion (50/50 active, 137 waiting) "
            "causing 412 timeouts and p99 latency spikes; "
            "infrastructure healthy")
        print(f"[supervisor] evidence: {evidence}")
        print(f"[supervisor] root cause: {root_cause}")
        return root_cause


async def main() -> None:
    # Boot the specialist A2A servers (separate services in prod).
    for url, card in WELL_KNOWN.items():
        SERVERS[url] = A2AServer(card)

    supervisor = SupervisorAgent()
    await supervisor.investigate(
        "Investigate why payment-service has high latency, "
        "splunk logs debugging error analysis, database latency, "
        "check kubernetes pods infrastructure")


if __name__ == "__main__":
    asyncio.run(main())


# ----------------------------------------------------------------------
# Reference: the real A2A SDK client (not run by this demo).
# The SDK client lives in YOUR orchestrator code — it is never passed
# to the LLM. The LLM only sees Agent Card descriptions and outputs a
# plan; your code executes the plan with this. Same pattern as MCP:
# schemas/descriptions into the prompt, client stays in code.
# Requires: pip install a2a-sdk httpx  (API varies by SDK version)
# ----------------------------------------------------------------------

async def delegate_with_sdk(base_url: str, task: str) -> None:
    import httpx
    from uuid import uuid4
    from a2a.client import (A2ACardResolver, ClientConfig,
                            ClientFactory)
    from a2a.types import Message, Part, Role, TextPart

    async with httpx.AsyncClient() as http:
        # 1. Fetch the Agent Card from /.well-known/agent-card.json
        card = await A2ACardResolver(http, base_url).get_agent_card()
        # 2. Build a client from the card
        client = ClientFactory(
            ClientConfig(httpx_client=http)).create(card)
        # 3. Send the task; stream status updates + artifacts back
        msg = Message(role=Role.user, message_id=uuid4().hex,
                      parts=[Part(TextPart(text=task))])
        async for event in client.send_message(msg):
            print(event)  # task working -> completed, with artifacts
