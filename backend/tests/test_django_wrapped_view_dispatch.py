import importlib
import sys

from shuttle.analysis import graph


def test_wrapped_django_and_drf_views_preserve_method_and_handler_evidence(
    tmp_path, monkeypatch, django_runtime
):
    (tmp_path / "wrapped_views.py").write_text(
        "from django.http import HttpResponse\n"
        "from django.views.decorators.http import require_http_methods, require_safe\n"
        "from rest_framework.decorators import api_view\n"
        "from rest_framework.response import Response\n"
        "from rest_framework.viewsets import ViewSet\n"
        "class Users(ViewSet):\n"
        "    def list(self, request): return Response([], status=201)\n"
        "    def create(self, request): return Response([], status=202)\n"
        "actions = {'get': 'list', 'post': 'create'}\n"
        "safe_alias = require_safe(Users.as_view(actions))\n"
        "method_alias = require_http_methods(['GET', 'POST'])(Users.as_view(actions))\n"
        "@require_safe\n"
        "def ordinary(request): return HttpResponse('ok', status=203)\n"
        "@require_safe\n"
        "@api_view(['GET', 'POST'])\n"
        "def api_function(request): return Response([], status=204)\n"
    )
    (tmp_path / "wrapped_urls.py").write_text(
        "from django.urls import include, path\n"
        "from django.views.decorators.http import require_safe\n"
        "from rest_framework.viewsets import ViewSet\n"
        "from wrapped_views import Users, actions, safe_alias, method_alias, ordinary, api_function\n"
        "urlpatterns = [\n"
        "    path('api/direct/', require_safe(Users.as_view(actions))),\n"
        "    path('api/alias/', safe_alias),\n"
        "    path('api/methods/', method_alias),\n"
        "    path('api/ordinary/', ordinary),\n"
        "    path('api/api-view/', api_function),\n"
        "]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.test import Client, override_settings

        importlib.import_module("wrapped_urls")
        with override_settings(ROOT_URLCONF="wrapped_urls"):
            client = Client()
            for prefix in ("direct", "alias"):
                assert client.get(f"/api/{prefix}/").status_code == 201
                assert client.head(f"/api/{prefix}/").status_code == 201
                assert client.post(f"/api/{prefix}/").status_code == 405
                assert client.options(f"/api/{prefix}/").status_code == 405

            assert client.get("/api/methods/").status_code == 201
            assert client.head("/api/methods/").status_code == 405
            assert client.post("/api/methods/").status_code == 202
            assert client.options("/api/methods/").status_code == 405

            assert client.get("/api/ordinary/").status_code == 203
            assert client.head("/api/ordinary/").status_code == 203
            assert client.post("/api/ordinary/").status_code == 405

            assert client.get("/api/api-view/").status_code == 204
            assert client.head("/api/api-view/").status_code == 405
            assert client.post("/api/api-view/").status_code == 405
            assert client.options("/api/api-view/").status_code == 405

        edges = graph(tmp_path)["edges"]
        views_source = (tmp_path / "wrapped_views.py").read_text().splitlines()

        def route_edges(prefix):
            return [edge for edge in edges if edge["source"] == f"route:/api/{prefix}/"]

        for prefix in ("direct", "alias"):
            related = route_edges(prefix)
            for method in ("GET", "HEAD"):
                assert any(
                    edge["kind"] == f"handles_{method}"
                    and edge["target"] == "handler:wrapped_views.py:Users.list"
                    for edge in related
                )
            assert not any(
                edge["kind"] in {"handles_POST", "handles_OPTIONS", "handles_ANY"}
                for edge in related
            )

        method_limited = route_edges("methods")
        assert any(
            edge["kind"] == "handles_GET"
            and edge["target"] == "handler:wrapped_views.py:Users.list"
            for edge in method_limited
        )
        assert any(
            edge["kind"] == "handles_POST"
            and edge["target"] == "handler:wrapped_views.py:Users.create"
            for edge in method_limited
        )
        assert not any(
            edge["kind"] in {"handles_HEAD", "handles_OPTIONS", "handles_ANY"}
            for edge in method_limited
        )

        for prefix, function in (
            ("ordinary", "ordinary"),
            ("api-view", "api_function"),
        ):
            related = route_edges(prefix)
            assert any(
                edge["kind"] == "handles_GET"
                and edge["target"] == f"handler:wrapped_views.py:{function}"
                for edge in related
            )
            assert (
                any(
                    edge["kind"] == "handles_HEAD"
                    and edge["target"] == f"handler:wrapped_views.py:{function}"
                    for edge in related
                )
                if prefix == "ordinary"
                else not any(edge["kind"] == "handles_HEAD" for edge in related)
            )
            assert not any(
                edge["kind"] in {"handles_POST", "handles_ANY"} for edge in related
            )

        for name in ("list", "create", "ordinary", "api_function"):
            node = next(
                node
                for node in graph(tmp_path)["nodes"]
                if node["id"]
                == f"handler:wrapped_views.py:{'Users.' if name in {'list', 'create'} else ''}{name}"
            )
            assert views_source[node["line"] - 1].lstrip().startswith(f"def {name}(")
    finally:
        sys.modules.pop("wrapped_urls", None)
        sys.modules.pop("wrapped_views", None)
