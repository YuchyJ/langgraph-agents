"""Control-flow tests for the examples.

The value of these examples is the control flow (scheduling,
replanning, filtering, lifecycle), so that is what we assert —
with mock LLMs/tools, no API keys, no network.

Run: python -m pytest tests/ -q   (or: python -m unittest discover tests)
"""

import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "examples"))

import a2a_communication as a2a
import agent_orchestration_loops as loops
import mcp_tool_communication as mcp


def run(coro):
    return asyncio.run(coro)


class TestOrchestrationLoops(unittest.TestCase):
    def test_dag_scheduling_and_replanning(self):
        state = loops.WorkflowState(user_request="latency",
                                    tasks=loops.create_plan())
        run(loops.orchestration_loop(state))
        # Replanning inserted the Database task; RCA waited for it.
        self.assertIn("T5", [t.task_id for t in state.tasks])
        self.assertTrue(state.all_terminal())
        self.assertIn("connection pool",
                      state.results["T4"].findings["root_cause"])

    def test_ready_tasks_respect_dependencies(self):
        state = loops.WorkflowState(user_request="x",
                                    tasks=loops.create_plan())
        ready = {t.task_id for t in loops.get_ready_tasks(state)}
        self.assertEqual(ready, {"T1", "T2", "T3"})  # T4 blocked

    def test_workflow_pauses_and_resumes_from_checkpoint(self):
        incident = loops.Incident("INC-T", "latency")
        incident = run(loops.workflow_loop(incident))
        self.assertEqual(incident.status,
                         loops.IncidentStatus.AWAITING_APPROVAL)
        resumed = loops.load_checkpoint("INC-T")
        self.assertEqual(resumed.root_cause, incident.root_cause)
        resumed.approved = True
        resumed = run(loops.workflow_loop(resumed))
        self.assertEqual(resumed.status, loops.IncidentStatus.CLOSED)


class TestA2A(unittest.TestCase):
    def test_capability_matching_filters_irrelevant_agents(self):
        cards = list(a2a.WELL_KNOWN.values())
        candidates = a2a.capability_matcher(
            "splunk logs debugging, database latency, "
            "kubernetes pods infrastructure", cards)
        names = {c.name for c in candidates}
        self.assertNotIn("BillingAgent", names)
        self.assertEqual(names,
                         {"SplunkAgent", "K8sAgent", "DatabaseAgent"})

    def test_validate_plan_drops_unknown_agents(self):
        candidates = list(a2a.WELL_KNOWN.values())[:1]
        plan = [a2a.Delegation("SplunkAgent", "search logs"),
                a2a.Delegation("GhostAgent", "haunt")]
        validated = a2a.validate_plan(plan, candidates)
        self.assertEqual([d.agent for d in validated], ["SplunkAgent"])

    def test_delegation_lifecycle_and_artifacts(self):
        for url, card in a2a.WELL_KNOWN.items():
            a2a.SERVERS[url] = a2a.A2AServer(card)
        supervisor = a2a.SupervisorAgent()
        root_cause = run(supervisor.investigate(
            "splunk logs debugging error analysis, database latency, "
            "kubernetes pods infrastructure"))
        self.assertIn("connection pool", root_cause)


class TestMCP(unittest.TestCase):
    def test_discovery_and_namespaced_routing(self):
        manager = mcp.MCPManager()
        run(manager.connect_all(mcp.build_servers()))
        self.assertEqual(set(manager.routing),
                         {"splunk__splunk_search",
                          "k8s__kubectl_get_pods"})

    def test_unknown_tool_rejected(self):
        manager = mcp.MCPManager()
        run(manager.connect_all(mcp.build_servers()))
        with self.assertRaises(ValueError):
            run(manager.call("splunk__rm_rf", {}))

    def test_argument_validation(self):
        manager = mcp.MCPManager()
        run(manager.connect_all(mcp.build_servers()))
        # Missing required 'query' -> structured error from server.
        with self.assertRaises(RuntimeError):
            run(manager.call("splunk__splunk_search",
                             {"service": "payment-service"}))
        # Enum violation on time_range.
        with self.assertRaises(RuntimeError):
            run(manager.call("splunk__splunk_search",
                             {"service": "payment-service",
                              "query": "ERROR", "time_range": "7d"}))

    def test_agent_loop_round_trip(self):
        manager = mcp.MCPManager()
        run(manager.connect_all(mcp.build_servers()))
        answer = run(mcp.run_agent("find errors", manager, mcp.MockLLM()))
        self.assertIn("412", answer)


if __name__ == "__main__":
    unittest.main()
