import importlib
import sys

from shuttle.analysis import graph


def test_overlapping_canonical_routes_keep_patterns_bound_to_handlers(
    tmp_path, monkeypatch, django_runtime
):
    (tmp_path / "pattern_views.py").write_text(
        "from rest_framework.decorators import action\n"
        "from rest_framework.viewsets import GenericViewSet\n"
        "class UserLookup(GenericViewSet):\n"
        "    @action(detail=False, url_path=r'lookup/(?P<user_id>[0-9]+)')\n"
        "    def lookup_by_id(self, request, user_id=None): return []\n"
        "    @action(detail=False, url_path=r'lookup/(?P<slug>[a-z]+)')\n"
        "    def lookup_by_slug(self, request, slug=None): return []\n"
    )
    (tmp_path / "pattern_urls.py").write_text(
        "from django.urls import include, path\n"
        "from rest_framework.routers import DefaultRouter\n"
        "from pattern_views import UserLookup\n"
        "router = DefaultRouter()\n"
        "router.register('users', UserLookup, basename='user')\n"
        "urlpatterns = [path('api/', include(router.urls))]\n"
    )
    (tmp_path / "frontend.tsx").write_text(
        "export function lookupUser(value: string) {\n"
        "  return fetch(`/api/users/lookup/${value}/?source=search`);\n"
        "}\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.urls import resolve

        urls = importlib.import_module("pattern_urls")
        numeric = resolve("/api/users/lookup/123/", urls)
        alphabetic = resolve("/api/users/lookup/alice/", urls)
        assert numeric.func.actions == {"get": "lookup_by_id"}
        assert alphabetic.func.actions == {"get": "lookup_by_slug"}

        result = graph(tmp_path)
        route_id = "route:/api/users/lookup/{}/"
        route_nodes = [node for node in result["nodes"] if node["id"] == route_id]
        assert route_nodes == [
            {
                "id": route_id,
                "label": route_id.removeprefix("route:"),
                "kind": "endpoint",
                "path": "",
                "line": 0,
            }
        ]

        patterns_to_handlers = {
            edge["pattern"]: edge["target"]
            for edge in result["edges"]
            if edge["source"] == route_id and edge["kind"] == "handles_GET"
        }
        assert patterns_to_handlers == {
            "/api/users/lookup/(?P<user_id>[0-9]+)/": "handler:pattern_views.py:UserLookup.lookup_by_id",
            "/api/users/lookup/(?P<slug>[a-z]+)/": "handler:pattern_views.py:UserLookup.lookup_by_slug",
        }

        declaration_patterns = {
            edge["pattern"]
            for edge in result["edges"]
            if edge["target"] == route_id and edge["kind"] == "defines_get"
        }
        assert declaration_patterns == set(patterns_to_handlers)
        client_edges = [
            edge
            for edge in result["edges"]
            if edge["path"] == "frontend.tsx" and edge["kind"] == "calls_api"
        ]
        assert len(client_edges) == 1
        assert client_edges[0]["target"] == route_id
        assert client_edges[0]["pattern"] == "/api/users/lookup/${value}/"
    finally:
        sys.modules.pop("pattern_urls", None)
        sys.modules.pop("pattern_views", None)
