"""
Agent orchestration & the three loops — runnable demo.

Distilled from a ChatGPT study session on loop engineering / A2A / MCP
(https://chatgpt.com/share/6b24c58e-6074-83ea-a4ef-ca49f6d51c31).
The chat was pseudocode; this file turns it into a self-contained,
dependency-free Python program you can run:

    python3 agent_orchestration_loops.py

The three nested loops
----------------------
1. Agent loop (inner)        — ONE agent: observe -> decide -> call tool
                               -> observe ... until its task is done or
                               its step budget runs out.
2. Orchestration loop (mid)  — the SUPERVISOR: schedule ready tasks
                               (DAG dependencies), run agent loops in
                               parallel, evaluate, replan / retry /
                               escalate, until the investigation ends.
3. Workflow loop (outer)     — the BUSINESS PROCESS: incident lifecycle
                               RECEIVED -> INVESTIGATING ->
                               ROOT_CAUSE_IDENTIFIED -> AWAITING_APPROVAL
                               -> REMEDIATING -> VERIFYING -> CLOSED,
                               with checkpointing so it can pause for a
                               human and resume after a crash.

Scenario: a log-debugging agent investigating payment-service latency.
Splunk / Kubernetes / Code agents run in parallel; their findings make
the supervisor dynamically add a Database agent (replanning); an RCA
agent then synthesizes the root cause. All "LLM" and "MCP tool" calls
are mocks, so the control flow is the real subject.

Production mapping (from the chat):
    Workflow      -> Temporal (durable execution, signals, retries)
    Orchestration -> LangGraph or a custom scheduler (this file)
    Agent runtime -> Python + LLM
    Tool access   -> MCP          Agent-to-agent -> A2A
    Events        -> Kafka        State          -> PostgreSQL
    Observability -> Langfuse + OpenTelemetry
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from enum import Enum


# ----------------------------------------------------------------------
# Core data structures: agents exchange structured contracts, not text
# ----------------------------------------------------------------------

class TaskStatus(Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    DEGRADED = "DEGRADED"  # gave up after retries; workflow continues


@dataclass
class Task:
    task_id: str
    description: str
    assigned_agent: str
    dependencies: list[str] = field(default_factory=list)
    status: TaskStatus = TaskStatus.PENDING
    retry_count: int = 0
    max_retries: int = 3


@dataclass
class AgentResult:
    agent_name: str
    status: TaskStatus
    findings: dict = field(default_factory=dict)
    evidence: list = field(default_factory=list)
    error: str | None = None


@dataclass
class WorkflowState:
    """State owned by the orchestrator (task graph + results)."""
    user_request: str
    tasks: list[Task] = field(default_factory=list)
    results: dict[str, AgentResult] = field(default_factory=dict)
    iteration: int = 0
    max_iterations: int = 10

    def task(self, task_id: str) -> Task:
        return next(t for t in self.tasks if t.task_id == task_id)

    def all_terminal(self) -> bool:
        return all(
            t.status in (TaskStatus.COMPLETED, TaskStatus.DEGRADED)
            for t in self.tasks
        )


# ----------------------------------------------------------------------
# Mock MCP tools + mock LLM decisions (swap these for real MCP / LLM)
# ----------------------------------------------------------------------

MOCK_TOOL_RESULTS = {
    "splunk_search": {
        "errors": ["db connection timeout x412", "p99 latency 2.8s"],
        "signal": "database_timeout",
    },
    "kubectl_get": {"pods": "12/12 Running", "restarts": 0},
    "code_search": {"recent_deploys": [], "note": "no relevant change"},
    "db_pool_metrics": {"pool_size": 50, "active": 50, "waiting": 137},
}


async def mcp_call_tool(name: str, arguments: dict) -> dict:
    """Stand-in for an MCP client call (agent <-> tool protocol)."""
    await asyncio.sleep(0.05)  # pretend network latency
    print(f"      [MCP] {name}({arguments})")
    return MOCK_TOOL_RESULTS[name]


# Each mock agent is a script of (tool, args) steps, then a final answer.
AGENT_SCRIPTS: dict[str, dict] = {
    "SplunkAgent": {
        "steps": [("splunk_search", {"service": "payment-service",
                                     "time_range": "30m"})],
        "findings": {"signal": "database_timeout",
                     "summary": "412 DB connection timeouts in 30m"},
    },
    "K8sAgent": {
        "steps": [("kubectl_get", {"namespace": "payments"})],
        "findings": {"summary": "pods healthy, no restarts"},
    },
    "CodeAgent": {
        "steps": [("code_search", {"service": "payment-service"})],
        "findings": {"summary": "no recent deploys or config changes"},
    },
    "DatabaseAgent": {
        "steps": [("db_pool_metrics", {"service": "payment-service"})],
        "findings": {"summary": "connection pool exhausted (50/50, "
                                 "137 waiting)"},
    },
    "RCAAgent": {
        "steps": [],
        "findings": {"root_cause": "DB connection pool exhaustion "
                                   "causing request queueing and p99 "
                                   "latency spikes"},
    },
}


# ----------------------------------------------------------------------
# Loop 1: the agent loop — how ONE agent works its assigned task
# ----------------------------------------------------------------------

async def agent_loop(task: Task, max_steps: int = 8) -> AgentResult:
    """ReAct-style loop: decide -> call tool -> observe -> repeat.

    Termination: final answer, or step budget exhausted (INCOMPLETE).
    The agent decides what to do *within* its task; it does not decide
    whether the overall investigation is finished.
    """
    script = AGENT_SCRIPTS[task.assigned_agent]
    history: list[dict] = []

    for step in range(max_steps):
        # llm.decide(task, history, tools) in a real system:
        if step < len(script["steps"]):
            tool_name, arguments = script["steps"][step]
            result = await mcp_call_tool(tool_name, arguments)
            history.append({tool_name: result})
        else:
            return AgentResult(
                agent_name=task.assigned_agent,
                status=TaskStatus.COMPLETED,
                findings=script["findings"],
                evidence=history,
            )
    return AgentResult(agent_name=task.assigned_agent,
                       status=TaskStatus.FAILED,
                       error="step budget exhausted")


# ----------------------------------------------------------------------
# Planner + scheduler (DAG): T1/T2/T3 parallel, T4 waits for all three
# ----------------------------------------------------------------------

def create_plan() -> list[Task]:
    return [
        Task("T1", "Search application logs", "SplunkAgent"),
        Task("T2", "Check Kubernetes pod health", "K8sAgent"),
        Task("T3", "Inspect relevant application code", "CodeAgent"),
        Task("T4", "Determine root cause", "RCAAgent",
             dependencies=["T1", "T2", "T3"]),
    ]


def get_ready_tasks(state: WorkflowState) -> list[Task]:
    completed = {t.task_id for t in state.tasks
                 if t.status == TaskStatus.COMPLETED}
    return [
        t for t in state.tasks
        if t.status == TaskStatus.PENDING
        and all(dep in completed for dep in t.dependencies)
    ]


def replan(state: WorkflowState) -> bool:
    """Dynamic replanning: new evidence -> new task in the graph.

    Splunk found database timeouts and no Database task exists yet, so
    insert one and make RCA depend on it too. Returns True if changed.
    """
    signals = {r.findings.get("signal") for r in state.results.values()}
    if "database_timeout" in signals and not any(
            t.assigned_agent == "DatabaseAgent" for t in state.tasks):
        state.tasks.append(Task(
            "T5", "Investigate database connection pool",
            "DatabaseAgent", dependencies=["T1"]))
        state.task("T4").dependencies.append("T5")
        print("  [supervisor] replan: database_timeout -> +T5 "
              "DatabaseAgent, RCA now also waits for T5")
        return True
    return False


async def handle_failures(state: WorkflowState) -> None:
    """Retry transient failures with backoff; degrade, don't crash."""
    for task in state.tasks:
        if task.status != TaskStatus.FAILED:
            continue
        if task.retry_count < task.max_retries:
            task.retry_count += 1
            await asyncio.sleep(0.1 * 2 ** task.retry_count)
            task.status = TaskStatus.PENDING
            print(f"  [supervisor] retry {task.task_id} "
                  f"(attempt {task.retry_count})")
        else:
            task.status = TaskStatus.DEGRADED
            print(f"  [supervisor] {task.assigned_agent} unavailable; "
                  f"{task.task_id} DEGRADED, continuing without it")


# ----------------------------------------------------------------------
# Loop 2: the orchestration loop — how MULTIPLE agents work together
# ----------------------------------------------------------------------

async def orchestration_loop(state: WorkflowState) -> WorkflowState:
    """Supervisor loop: schedule -> run in parallel -> evaluate ->
    replan / retry / escalate, bounded by max_iterations so agents
    can never loop (or delegate) forever."""
    while state.iteration < state.max_iterations:
        state.iteration += 1
        ready = get_ready_tasks(state)
        if not ready:
            break

        print(f"  [orchestration #{state.iteration}] dispatch "
              f"{[t.task_id + ':' + t.assigned_agent for t in ready]}")
        for t in ready:
            t.status = TaskStatus.RUNNING

        results = await asyncio.gather(
            *(agent_loop(t) for t in ready), return_exceptions=True)

        for task, result in zip(ready, results):
            if isinstance(result, Exception):
                result = AgentResult(task.assigned_agent,
                                     TaskStatus.FAILED,
                                     error=str(result))
            task.status = result.status
            state.results[task.task_id] = result
            print(f"    {task.task_id} {result.agent_name}: "
                  f"{result.status.value} "
                  f"{result.findings.get('summary', '')}")

        await handle_failures(state)
        replan(state)

        if state.all_terminal():
            break
    return state


# ----------------------------------------------------------------------
# Loop 3: the workflow loop — the whole incident lifecycle
# ----------------------------------------------------------------------

class IncidentStatus(Enum):
    RECEIVED = "RECEIVED"
    INVESTIGATING = "INVESTIGATING"
    ROOT_CAUSE_IDENTIFIED = "ROOT_CAUSE_IDENTIFIED"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    REMEDIATING = "REMEDIATING"
    VERIFYING = "VERIFYING"
    CLOSED = "CLOSED"


@dataclass
class Incident:
    """State owned by the workflow engine (durable, checkpointed)."""
    incident_id: str
    request: str
    status: IncidentStatus = IncidentStatus.RECEIVED
    root_cause: str | None = None
    approved: bool = False


# In production this is PostgreSQL / Temporal; a dict proves the point:
# state survives the process pausing or crashing between events.
CHECKPOINTS: dict[str, str] = {}


def save_checkpoint(incident: Incident) -> None:
    CHECKPOINTS[incident.incident_id] = json.dumps({
        "request": incident.request,
        "status": incident.status.value,
        "root_cause": incident.root_cause,
        "approved": incident.approved,
    })
    print(f"[workflow] checkpoint saved: {incident.status.value}")


def load_checkpoint(incident_id: str) -> Incident:
    data = json.loads(CHECKPOINTS[incident_id])
    return Incident(incident_id, data["request"],
                    IncidentStatus(data["status"]),
                    data["root_cause"], data["approved"])


async def workflow_loop(incident: Incident) -> Incident:
    """State machine over hours/days. AWAITING_APPROVAL persists state
    and returns — no LLM idles while a human decides. An external
    event (approval) resumes it, even after a restart, reusing
    completed findings instead of starting over."""
    while incident.status != IncidentStatus.CLOSED:
        print(f"[workflow] {incident.status.value}")

        if incident.status == IncidentStatus.RECEIVED:
            incident.status = IncidentStatus.INVESTIGATING

        elif incident.status == IncidentStatus.INVESTIGATING:
            state = WorkflowState(user_request=incident.request,
                                  tasks=create_plan())
            await orchestration_loop(state)
            incident.root_cause = (
                state.results["T4"].findings["root_cause"])
            incident.status = IncidentStatus.ROOT_CAUSE_IDENTIFIED

        elif incident.status == IncidentStatus.ROOT_CAUSE_IDENTIFIED:
            print(f"[workflow] root cause: {incident.root_cause}")
            incident.status = IncidentStatus.AWAITING_APPROVAL
            save_checkpoint(incident)
            return incident  # suspend; wait for approval event

        elif incident.status == IncidentStatus.AWAITING_APPROVAL:
            if not incident.approved:
                return incident  # still waiting on the human
            incident.status = IncidentStatus.REMEDIATING

        elif incident.status == IncidentStatus.REMEDIATING:
            print("[workflow] human approved; executing remediation "
                  "(raise pool size 50 -> 200)")
            incident.status = IncidentStatus.VERIFYING

        elif incident.status == IncidentStatus.VERIFYING:
            print("[workflow] verifying: p99 latency back to 180ms")
            incident.status = IncidentStatus.CLOSED

    print(f"[workflow] {incident.status.value} — incident closed")
    return incident


# ----------------------------------------------------------------------
# Demo
# ----------------------------------------------------------------------

async def main() -> None:
    incident = Incident(
        "INC-001",
        "Payment service is experiencing high latency. "
        "Please investigate the root cause.")

    # Phase 1: investigate, then pause for human approval.
    incident = await workflow_loop(incident)

    # Simulate: process restarts; an engineer approves 20 min later.
    print("\n--- approval event arrives; resuming from checkpoint ---")
    incident = load_checkpoint("INC-001")
    incident.approved = True
    await workflow_loop(incident)


if __name__ == "__main__":
    asyncio.run(main())
