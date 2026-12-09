"""Research agent with a retrieval loop, built on LangGraph.

Graph: plan -> retrieve -> judge sufficiency -> (retrieve again | answer).

The sufficiency judge is the interesting node: if the retrieved evidence is
thin, the graph loops back with a broadened query instead of answering from
weak evidence. Retriever and judge are stubs so the example runs without
API keys; swap in a real LLM/retriever to make it live.

    pip install langgraph
    python research_agent.py
"""

from typing import TypedDict

from langgraph.graph import END, StateGraph

# --- Stub knowledge base -------------------------------------------------
KB = {
    "paged attention": "PagedAttention stores the KV cache in non-contiguous "
                       "blocks, cutting memory waste from fragmentation.",
    "continuous batching": "Continuous batching schedules new requests at "
                           "each decoding step instead of waiting for a "
                           "whole batch to finish.",
    "vllm": "vLLM is an LLM serving engine combining PagedAttention with "
            "continuous batching for high-throughput inference.",
}


class State(TypedDict):
    question: str
    queries: list[str]
    evidence: list[str]
    answer: str
    rounds: int


def plan(state: State) -> State:
    # A real planner would ask an LLM to decompose the question.
    q = state["question"].lower()
    queries = [term for term in KB if term in q] or ["vllm"]
    return {**state, "queries": queries, "rounds": 0, "evidence": []}


def retrieve(state: State) -> State:
    found = [KB[q] for q in state["queries"] if q in KB]
    return {**state, "evidence": state["evidence"] + found,
            "rounds": state["rounds"] + 1}


def judge(state: State) -> str:
    # Sufficiency: at least two pieces of evidence, or give up after 3 rounds.
    if len(state["evidence"]) >= 2 or state["rounds"] >= 3:
        return "answer"
    return "retrieve"


def broaden(state: State) -> State:
    # Thin evidence: widen the query set before retrieving again.
    extra = [term for term in KB if term not in state["queries"]]
    return {**state, "queries": state["queries"] + extra[:1]}


def answer(state: State) -> State:
    if not state["evidence"]:
        text = "I could not find enough evidence to answer that."
    else:
        text = " ".join(state["evidence"])
    return {**state, "answer": text}


def build_graph():
    g = StateGraph(State)
    g.add_node("plan", plan)
    g.add_node("retrieve", retrieve)
    g.add_node("broaden", broaden)
    g.add_node("answer", answer)
    g.set_entry_point("plan")
    g.add_edge("plan", "retrieve")
    g.add_conditional_edges("retrieve", judge,
                            {"retrieve": "broaden", "answer": "answer"})
    g.add_edge("broaden", "retrieve")
    g.add_edge("answer", END)
    return g.compile()


if __name__ == "__main__":
    app = build_graph()
    result = app.invoke({
        "question": "How does vLLM use paged attention?",
        "queries": [], "evidence": [], "answer": "", "rounds": 0,
    })
    print(f"rounds: {result['rounds']}")
    print(f"answer: {result['answer']}")
