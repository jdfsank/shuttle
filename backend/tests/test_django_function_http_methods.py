import importlib
import sys

from shuttle.analysis import graph


def test_django_function_routes_use_real_decorator_method_policies(
    tmp_path, monkeypatch, django_runtime
):
    (tmp_path / "function_views.py").write_text(
        "from django.http import JsonResponse\n"
        "from django.views.decorators.http import require_http_methods as only_methods\n"
        "from rest_framework.decorators import api_view as drf_view\n"
        "from rest_framework.response import Response\n"
        "ALLOWED_METHODS = ['GET']\n"
        "def configured_methods(): return ['POST']\n"
        "@drf_view(ALLOWED_METHODS)\n"
        "def users_only(request): return Response({'name': 'get'})\n"
        "@drf_view()\n"
        "def default_users(request): return Response({'name': 'default'})\n"
        "@drf_view(configured_methods())\n"
        "def runtime_users(request): return Response({'name': 'runtime'}, status=201)\n"
        "@only_methods(['GET'])\n"
        "def django_read_only(request): return JsonResponse({'name': 'read'})\n"
        "def ordinary(request): return JsonResponse({'name': 'any'})\n"
    )
    (tmp_path / "function_urls.py").write_text(
        "from django.urls import path\n"
        "from function_views import users_only as endpoint, default_users, runtime_users, django_read_only, ordinary\n"
        "urlpatterns = [\n"
        "    path('api/users-only/', endpoint),\n"
        "    path('api/default-users/', default_users),\n"
        "    path('api/runtime-users/', runtime_users),\n"
        "    path('api/read-only/', django_read_only),\n"
        "    path('api/ordinary/', ordinary),\n"
        "]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.test import Client, override_settings

        importlib.import_module("function_urls")
        with override_settings(ROOT_URLCONF="function_urls"):
            client = Client()
            for path in (
                "/api/users-only/",
                "/api/default-users/",
                "/api/read-only/",
                "/api/ordinary/",
            ):
                assert client.get(path).status_code == 200
            assert client.post("/api/users-only/").status_code == 405
            assert client.post("/api/default-users/").status_code == 405
            assert client.post("/api/read-only/").status_code == 405
            assert client.post("/api/ordinary/").status_code == 200
            assert client.post("/api/runtime-users/").status_code == 201
            assert client.get("/api/runtime-users/").status_code == 405

        edges = graph(tmp_path)["edges"]
        nodes = {node["id"]: node for node in graph(tmp_path)["nodes"]}
        source_lines = (tmp_path / "function_views.py").read_text().splitlines()
        for name in (
            "users_only",
            "default_users",
            "runtime_users",
            "django_read_only",
            "ordinary",
        ):
            node = nodes[f"handler:function_views.py:{name}"]
            assert node["path"] == "function_views.py"
            assert source_lines[node["line"] - 1].lstrip().startswith(f"def {name}(")

        def route_edges(path):
            return [edge for edge in edges if edge["source"] == f"route:{path}"]

        static = route_edges("/api/users-only/")
        assert any(
            edge["kind"] == "handles_GET"
            and edge["target"] == "handler:function_views.py:users_only"
            for edge in static
        )
        assert not any(
            edge["kind"] in {"handles_ANY", "handles_POST"} for edge in static
        )
        assert any(
            edge["target"] == "route:/api/users-only/"
            and edge["kind"] == "defines_options"
            for edge in edges
        )
        assert not any(edge["kind"] == "handles_OPTIONS" for edge in static)

        default = route_edges("/api/default-users/")
        assert any(edge["kind"] == "handles_GET" for edge in default)
        assert any(
            edge["target"] == "route:/api/default-users/"
            and edge["kind"] == "defines_options"
            for edge in edges
        )

        readonly = route_edges("/api/read-only/")
        assert any(edge["kind"] == "handles_GET" for edge in readonly)
        assert not any(
            edge["kind"] in {"handles_ANY", "handles_POST", "handles_OPTIONS"}
            for edge in readonly
        )

        dynamic = route_edges("/api/runtime-users/")
        assert any(
            edge["kind"] == "possible_handles_POST"
            and edge["target"] == "handler:function_views.py:runtime_users"
            and edge["confidence"] == "low"
            for edge in dynamic
        )
        assert any(
            edge["kind"] == "possible_handles_GET"
            and edge["target"] == "handler:function_views.py:runtime_users"
            and edge["confidence"] == "low"
            for edge in dynamic
        )
        assert not any(edge["kind"] == "handles_ANY" for edge in dynamic)

        ordinary = route_edges("/api/ordinary/")
        assert any(
            edge["kind"] == "handles_ANY"
            and edge["target"] == "handler:function_views.py:ordinary"
            for edge in ordinary
        )
    finally:
        sys.modules.pop("function_urls", None)
        sys.modules.pop("function_views", None)
