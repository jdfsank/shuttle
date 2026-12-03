import importlib
import sys
from uuid import uuid4

from django.test import Client, override_settings
from django.urls import clear_url_caches

from shuttle.analysis import graph


def test_api_view_and_require_safe_stack_matches_real_dispatch(
    tmp_path, monkeypatch, django_runtime
):
    module_name = f"drf_decorator_stack_{uuid4().hex}"
    package = tmp_path / module_name
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "urls.py").write_text(
        "from django.urls import path\n"
        "from django.views.decorators.http import require_safe\n"
        "from rest_framework.decorators import api_view\n"
        "from rest_framework.response import Response\n"
        "@require_safe\n"
        "@api_view(['GET'])\n"
        "def outer_safe(request): return Response({'view': 'outer'})\n"
        "@api_view(['GET'])\n"
        "@require_safe\n"
        "def inner_safe(request): return Response({'view': 'inner'})\n"
        "@api_view(['OPTIONS'])\n"
        "def explicit_options(request): return Response({'view': 'options'})\n"
        "urlpatterns = [\n"
        "    path('api/outer-safe/', outer_safe),\n"
        "    path('api/inner-safe/', inner_safe),\n"
        "    path('api/explicit-options/', explicit_options),\n"
        "]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.invalidate_caches()
    importlib.import_module(f"{module_name}.urls")
    clear_url_caches()

    try:
        with override_settings(ROOT_URLCONF=f"{module_name}.urls"):
            client = Client()
            assert client.get("/api/outer-safe/").status_code == 200
            assert client.options("/api/outer-safe/").status_code == 405
            assert client.post("/api/outer-safe/").status_code == 405

            assert client.get("/api/inner-safe/").status_code == 200
            assert client.options("/api/inner-safe/").status_code == 200
            assert client.post("/api/inner-safe/").status_code == 405

            assert client.options("/api/explicit-options/").status_code == 200
            assert client.get("/api/explicit-options/").status_code == 405
            assert client.post("/api/explicit-options/").status_code == 405

        edges = graph(package)["edges"]

        def route_edges(path):
            return [edge for edge in edges if edge["source"] == f"route:{path}"]

        def handlers(path):
            return {edge["kind"] for edge in route_edges(path)}

        def declarations(path):
            route = f"route:{path}"
            return {
                edge["kind"]
                for edge in edges
                if edge["target"] == route and edge["kind"].startswith("defines_")
            }

        outer = handlers("/api/outer-safe/")
        assert "handles_GET" in outer
        assert "handles_OPTIONS" not in outer
        assert "defines_options" not in declarations("/api/outer-safe/")
        assert not any("POST" in kind for kind in outer | declarations("/api/outer-safe/"))

        inner = handlers("/api/inner-safe/")
        assert "handles_GET" in inner
        assert "handles_OPTIONS" not in inner
        assert "defines_options" in declarations("/api/inner-safe/")
        assert not any("POST" in kind for kind in inner | declarations("/api/inner-safe/"))

        explicit = handlers("/api/explicit-options/")
        assert "defines_options" in declarations("/api/explicit-options/")
        assert "handles_OPTIONS" in explicit
        assert not any("POST" in kind for kind in explicit | declarations("/api/explicit-options/"))
    finally:
        clear_url_caches()
        sys.modules.pop(f"{module_name}.urls", None)
        sys.modules.pop(module_name, None)
