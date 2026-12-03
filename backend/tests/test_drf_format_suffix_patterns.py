import importlib
import sys

from shuttle.analysis import graph


def test_format_suffix_patterns_required_and_optional_match_django(
    tmp_path, monkeypatch, django_runtime
):
    (tmp_path / "suffix_views.py").write_text(
        "from rest_framework.viewsets import ViewSet\n"
        "class Users(ViewSet):\n"
        "    def list(self, request): return []\n"
    )
    (tmp_path / "suffix_urls.py").write_text(
        "from django.urls import path\n"
        "from rest_framework.urlpatterns import format_suffix_patterns as suffixes\n"
        "from suffix_views import Users\n"
        "routes = [path('users/', Users.as_view({'get': 'list'}))]\n"
        "required_urls = suffixes(routes, suffix_required=True, allowed=['json'])\n"
        "optional_urls = suffixes([path('optional/', Users.as_view({'get': 'list'}))], allowed=['json'])\n"
        "urlpatterns = required_urls + optional_urls\n"
    )
    (tmp_path / "client.ts").write_text(
        "fetch('/users.json');\nfetch('/optional/');\nfetch('/optional.json');\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.urls import resolve

        urls = importlib.import_module("suffix_urls")
        assert resolve("/users.json", urls).func.actions == {"get": "list"}
        try:
            resolve("/users/", urls)
        except Exception as exc:
            assert exc.__class__.__name__ == "Resolver404"
        else:
            raise AssertionError("required suffix unexpectedly matched without suffix")
        assert resolve("/optional/", urls).func.actions == {"get": "list"}
        assert resolve("/optional.json", urls).func.actions == {"get": "list"}

        result = graph(tmp_path)
        edges = result["edges"]
        assert any(
            e["target"] == "route:/users.json" and e["kind"] == "defines_get"
            for e in edges
        )
        assert any(
            e["source"] == "route:/users.json" and e["kind"] == "handles_GET"
            for e in edges
        )
        assert not any(
            e.get("pattern") == "/users/" and e["kind"] == "defines_get" for e in edges
        )
        assert any(
            e["target"] == "route:/optional.json" and e["kind"] == "defines_get"
            for e in edges
        )
        assert any(
            e["target"] == "route:/optional/" and e["kind"] == "defines_get"
            for e in edges
        )
        assert any(
            e.get("format_suffix_source", {}).get("required") is True for e in edges
        )
    finally:
        sys.modules.pop("suffix_urls", None)
        sys.modules.pop("suffix_views", None)


def test_default_router_format_variants_match_resolver_and_reference_real_nodes(
    tmp_path, monkeypatch, django_runtime
):
    (tmp_path / "suffix_router_views.py").write_text(
        "from rest_framework.viewsets import ViewSet\n"
        "from rest_framework.response import Response\n"
        "class Users(ViewSet):\n"
        "    def list(self, request, format=None): return Response([])\n"
    )
    (tmp_path / "suffix_router_urls.py").write_text(
        "from django.urls import include, path\n"
        "from rest_framework.routers import DefaultRouter, SimpleRouter\n"
        "from suffix_router_views import Users\n"
        "enabled = DefaultRouter()\nenabled.register('users', Users, basename='on')\n"
        "disabled = DefaultRouter()\ndisabled.include_format_suffixes = False\n"
        "disabled.register('users', Users, basename='off')\n"
        "simple = SimpleRouter()\nsimple.register('users', Users, basename='simple')\n"
        "urlpatterns=[path('on/',include(enabled.urls)), path('off/',include(disabled.urls)), path('simple/',include(simple.urls))]\n"
    )
    (tmp_path / "client.ts").write_text(
        "fetch('/on/users.json'); fetch('/off/users.json'); fetch('/simple/users.json');"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        import pytest
        from django.urls import resolve, Resolver404

        urls = importlib.import_module("suffix_router_urls")
        for path in ("/on/users.json", "/on/users.json/", "/on/users/"):
            assert resolve(path, urls).func.actions["get"] == "list"
        for path in ("/off/users.json", "/simple/users.json"):
            with pytest.raises(Resolver404):
                resolve(path, urls)
        result = graph(tmp_path)
        bound = {e["source"] for e in result["edges"] if e["kind"] == "handles_GET"}
        assert {
            "route:/on/users.json",
            "route:/on/users.json/",
            "route:/on/users/",
        } <= bound
        assert not {"route:/off/users.json", "route:/simple/users.json"} & bound
        nodes = {n["id"] for n in result["nodes"]}
        assert all(
            e["source"] in nodes and e["target"] in nodes for e in result["edges"]
        )
    finally:
        sys.modules.pop("suffix_router_urls", None)
        sys.modules.pop("suffix_router_views", None)
