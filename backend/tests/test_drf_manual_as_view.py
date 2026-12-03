import importlib
import sys

from shuttle.analysis import graph


def test_manual_viewset_action_maps_match_real_django_paths(
    tmp_path, monkeypatch, django_runtime
):
    (tmp_path / "manual_views.py").write_text(
        "from rest_framework.response import Response\n"
        "from rest_framework.viewsets import ViewSet\n"
        "def load_methods(): return ['get']\n"
        "class Users(ViewSet):\n"
        "    def list(self, request): return Response([])\n"
        "    def create(self, request): return Response([], status=201)\n"
        "class GetOnly(ViewSet):\n"
        "    http_method_names = ['get']\n"
        "    def list(self, request): return Response([])\n"
        "class DynamicMethods(ViewSet):\n"
        "    http_method_names = load_methods()\n"
        "    def list(self, request): return Response([])\n"
    )
    (tmp_path / "manual_urls.py").write_text(
        "from django.urls import path\n"
        "from rest_framework.viewsets import ViewSet\n"
        "from manual_views import DynamicMethods, GetOnly, Users\n"
        "LIST_ACTIONS = {'get': 'list'}\n"
        "listing = Users.as_view(actions=LIST_ACTIONS)\n"
        "urlpatterns = [\n"
        "    path('api/users-positional/', Users.as_view({'get': 'list'})),\n"
        "    path('api/users-keyword/', Users.as_view(actions={'get': 'list'})),\n"
        "    path('api/users-listing/', listing),\n"
        "    path('api/users-get-only/', GetOnly.as_view({'get': 'list'})),\n"
        "    path('api/users-dynamic/', DynamicMethods.as_view({'get': 'list'})),\n"
        "]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.test import RequestFactory
        from django.urls import resolve

        urls = importlib.import_module("manual_urls")
        factory = RequestFactory()
        positional = resolve("/api/users-positional/", urls).func
        assert positional(factory.get("/api/users-positional/")).status_code == 200
        assert positional(factory.head("/api/users-positional/")).status_code == 200
        assert positional(factory.post("/api/users-positional/")).status_code == 405
        keyword = resolve("/api/users-keyword/", urls).func
        assert keyword.actions == {"get": "list"}
        listing = resolve("/api/users-listing/", urls).func
        assert listing.actions == {"get": "list"}

        edges = graph(tmp_path)["edges"]
        for route in (
            "route:/api/users-positional/",
            "route:/api/users-keyword/",
            "route:/api/users-listing/",
        ):
            assert any(
                edge["target"] == route and edge["kind"] == "defines_get"
                for edge in edges
            )
            assert any(
                edge["target"] == route and edge["kind"] == "defines_head"
                for edge in edges
            )
            assert any(
                edge["source"] == route
                and edge["kind"] == "handles_GET"
                and edge["target"] == "handler:manual_views.py:Users.list"
                for edge in edges
            )
            assert any(
                edge["source"] == route
                and edge["kind"] == "handles_HEAD"
                and edge["target"] == "handler:manual_views.py:Users.list"
                for edge in edges
            )

        get_only = resolve("/api/users-get-only/", urls).func
        assert get_only(factory.get("/api/users-get-only/")).status_code == 200
        get_only_route = "route:/api/users-get-only/"
        assert any(
            edge["target"] == get_only_route and edge["kind"] == "defines_get"
            for edge in edges
        )
        assert not any(
            edge["target"] == get_only_route and edge["kind"] == "defines_head"
            for edge in edges
        )
        dynamic_route = "route:/api/users-dynamic/"
        assert any(
            edge["target"] == dynamic_route
            and edge["kind"] == "possible_defines_get"
            and edge["confidence"] == "low"
            for edge in edges
        )
    finally:
        sys.modules.pop("manual_urls", None)
        sys.modules.pop("manual_views", None)
