from langgraph.graph import StateGraph, START, END
from .state import GraphState


def build_graph(planner):
    """构建 LangGraph 工作流"""
    graph = StateGraph(GraphState)
    graph.add_node("search_attractions", planner._search_attractions)
    graph.add_node("get_weather", planner._get_weather)
    graph.add_node("search_hotels", planner._search_hotels)
    graph.add_node("search_restaurants", planner._search_restaurants)
    graph.add_node("build_rag_context", planner._build_rag_context)
    graph.add_node("generate_trip_plan", planner._generate_trip_plan)

    # 数据节点彼此无依赖，扇出并行后在生成节点汇合；降低高德 I/O 等待时间。
    graph.add_edge(START, "search_attractions")
    graph.add_edge(START, "get_weather")
    graph.add_edge(START, "search_hotels")
    graph.add_edge(START, "search_restaurants")
    graph.add_edge("search_attractions", "build_rag_context")
    graph.add_edge(
        ["search_attractions", "get_weather", "search_hotels", "search_restaurants", "build_rag_context"],
        "generate_trip_plan",
    )
    graph.add_edge("generate_trip_plan", END)
    return graph.compile()
