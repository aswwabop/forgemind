"""Read synthetic v1 responses without a server, database or model key."""

import json
import sys
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from forgemind.client import Client


GRAPH_ID = "demo/雪"
TASK = {
    "id": "sample", "status": "running", "version": 2, "expert_id": "architect",
    "attempts": 1, "revisions": 0, "input_tokens": 0, "output_tokens": 0,
    "deadline_at": None, "retry_at": None,
}
RESPONSES = {
    "/v1/graph?" + urlencode({"graph_id": GRAPH_ID}): {
        "graph_id": GRAPH_ID, "nodes": [{"name": "plan", "parents": [], "task": TASK}],
    },
    "/v1/tasks/sample": TASK,
    "/v1/tasks/sample/events?limit=1": {
        "task_version": 2, "next_cursor": "next",
        "events": [{"id": "e1", "type": "task.assigned", "created_at": 10, "reason_code": None}],
    },
    "/v1/tasks/sample/events?limit=1&cursor=next": {
        "task_version": 2, "next_cursor": None,
        "events": [{"id": "e2", "type": "task.running", "created_at": 11, "reason_code": None}],
    },
}


def offline_get(target: str, *, timeout: float) -> tuple[int, bytes]:
    """Look up a fixture immediately. A network adapter would apply the timeout."""
    if target not in RESPONSES:
        return 404, b""
    return 200, json.dumps(RESPONSES[target]).encode("utf-8")


def main() -> None:
    client = Client(offline_get, timeout=2.0)
    graph = client.get_graph(GRAPH_ID)
    for node in graph.nodes:
        task = client.get_task(node.task.id)
        print(graph.graph_id, node.name, task.status, task.version)
        for event in client.iter_events(task.id, page_size=1):
            print(event.id, event.type)


if __name__ == "__main__":
    main()
