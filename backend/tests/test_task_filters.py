"""验证任务列表的 Store 与 API 筛选语义。"""

import pytest
from fastapi.testclient import TestClient
from shuttle.app import create_app
from shuttle.store import Store

NEW_GOAL = ("awaiting_goal", "较新的目标确认任务")
OLD_GOAL = ("awaiting_goal", "较早的目标确认任务")
PLAN = ("awaiting_plan", "方案确认任务")
READY = ("ready", "等待发布任务")
BLOCKED = ("blocked", "需要处理的任务")


@pytest.fixture
def seeded_store(tmp_path, monkeypatch):
    store = Store(tmp_path)
    repo = store.add_repo({"id": "test-repo", "commit": "1" * 40})
    with monkeypatch.context() as clock:
        for day, (status, request) in (
            (2, PLAN),
            (5, READY),
            (1, OLD_GOAL),
            (4, NEW_GOAL),
            (3, BLOCKED),
        ):
            stamp = f"2026-01-{day:02}T00:00:00+00:00"
            clock.setattr("shuttle.store.now", lambda stamp=stamp: stamp)
            task = store.new_task(repo, request, None)
            store.update(task["id"], status=status)
    return store


@pytest.fixture(params=["store", "api"])
def query_tasks(request, seeded_store):
    if request.param == "store":
        yield seeded_store.tasks
        return

    app = create_app(seeded_store.home)
    with TestClient(app, base_url="http://127.0.0.1") as client:

        def fetch(status=None, page=1, page_size=25):
            params = {"page": page, "page_size": page_size}
            if status is not None:
                params["status"] = status
            response = client.get("/api/tasks", params=params)
            assert response.status_code == 200, response.text
            return response.json()

        yield fetch


def assert_task_page(result, *, total, page, page_size, expected):
    assert result["total"] == total
    assert result["page"] == page
    assert result["page_size"] == page_size
    assert [(item["status"], item["request"]) for item in result["items"]] == expected


@pytest.mark.parametrize(
    ("page", "page_size", "expected"),
    [
        (1, 2, [NEW_GOAL, PLAN]),
        (2, 2, [OLD_GOAL]),
        (3, 2, []),
        (1, 8, [NEW_GOAL, PLAN, OLD_GOAL]),
    ],
)
def test_needs_confirmation_paginates_filtered_tasks(
    query_tasks, page, page_size, expected
):
    result = query_tasks(status="needs_confirmation", page=page, page_size=page_size)
    assert_task_page(result, total=3, page=page, page_size=page_size, expected=expected)


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (None, [READY, NEW_GOAL, BLOCKED, PLAN, OLD_GOAL]),
        ("awaiting_goal", [NEW_GOAL, OLD_GOAL]),
        ("awaiting_plan", [PLAN]),
        ("ready", [READY]),
        ("blocked", [BLOCKED]),
        ("unknown", []),
    ],
)
def test_existing_task_filters(query_tasks, status, expected):
    result = query_tasks(status=status, page=1, page_size=8)
    assert_task_page(result, total=len(expected), page=1, page_size=8, expected=expected)
