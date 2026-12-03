import ast
import importlib
import sys

from shuttle.analysis import graph
from shuttle.drf import resolve_viewset_actions


SOURCE = """
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.viewsets import ViewSet

class Users(ViewSet):
    def list(self, request): return Response([])
    def create(self, request): return Response([])
    def retrieve(self, request, pk=None): return Response([])

    @action(detail=False, methods=['post'], url_path='sync')
    def a_post(self, request): return Response([])

    @action(detail=False, methods=['get'], url_path='sync')
    def z_get(self, request): return Response([])

    @action(detail=True, methods=['get'], url_path='archive')
    def archive(self, request, pk=None): return Response([])
"""


def test_callback_order_matches_real_router_order_and_groups_methods(
    tmp_path, monkeypatch, django_runtime
):
    source = tmp_path / "ordered_views.py"
    source.write_text(SOURCE)
    (tmp_path / "ordered_urls.py").write_text(
        "from django.urls import include, path\n"
        "from rest_framework.routers import DefaultRouter\n"
        "from ordered_views import Users\n"
        "router = DefaultRouter()\n"
        "router.register('users', Users, basename='users')\n"
        "urlpatterns = [path('api/', include(router.urls))]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.test import RequestFactory
        from django.urls import resolve

        urls = importlib.import_module("ordered_urls")
        factory = RequestFactory()
        sync = resolve("/api/users/sync/", urls).func
        assert sync.actions == {"post": "a_post"}
        assert sync(factory.post("/api/users/sync/")).status_code == 200
        assert sync(factory.get("/api/users/sync/")).status_code == 405

        archive = resolve("/api/users/7/archive/", urls).func
        assert archive.actions == {"get": "archive"}

        mapped = importlib.import_module("ordered_views").Users.as_view(
            {"get": "list", "post": "create"}
        )
        assert mapped(factory.get("/api/mapped/")).status_code == 200
        assert mapped(factory.post("/api/mapped/")).status_code == 200

        edges = graph(tmp_path)["edges"]
        assert any(
            e["kind"] == "handles_POST"
            and e["source"] == "route:/api/users/sync/"
            and e["target"].endswith("Users.a_post")
            for e in edges
        )
        assert not any(
            e["kind"] == "handles_GET" and e["source"] == "route:/api/users/sync/"
            for e in edges
        )
        assert any(
            e["kind"] == "shadowed_handles_GET"
            and e["source"] == "route:/api/users/sync/"
            and e["target"].endswith("Users.z_get")
            for e in edges
        )

        tree = ast.parse(SOURCE)
        class_expression = ast.parse("Users").body[0].value
        class_expression.lineno = 100
        actions = resolve_viewset_actions(
            tmp_path,
            source,
            class_expression,
            None,
            {source: tree},
            {source: {}},
            {
                source: {
                    "action": "rest_framework.decorators.action",
                    "ViewSet": "rest_framework.viewsets.ViewSet",
                }
            },
            {},
        )
        collection = [action for action in actions if action.suffix == ""]
        assert_callback_order(collection, {"list", "create"}, (0, ""))

        detail = [
            action
            for action in actions
            if action.suffix == "{lookup}/" and action.name == "retrieve"
        ]
        assert detail and all(action.callback_order == (2, "") for action in detail)

        custom_list = [action for action in actions if action.suffix == "sync/"]
        assert_callback_order(custom_list, {"a_post"}, (1, "a_post"))
        assert_callback_order(custom_list, {"z_get"}, (1, "z_get"))
        custom_detail = [
            action for action in actions if action.suffix == "{lookup}/archive/"
        ]
        assert_callback_order(custom_detail, {"archive"}, (3, "archive"))
    finally:
        sys.modules.pop("ordered_urls", None)
        sys.modules.pop("ordered_views", None)


def assert_callback_order(actions, names, expected):
    selected = [action for action in actions if action.name in names]
    assert selected
    assert all(action.callback_order == expected for action in selected)
