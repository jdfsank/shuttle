import importlib
import inspect
import sys

from shuttle.analysis import graph


def test_lookup_regex_and_converter_routes_keep_canonical_handlers(
    tmp_path, monkeypatch, django_runtime
):
    (tmp_path / "lookup_views.py").write_text(
        "from rest_framework.decorators import action\n"
        "from rest_framework.response import Response\n"
        "from rest_framework.viewsets import ViewSet\n"
        "class NumericLookup(ViewSet):\n"
        "    lookup_field = 'id'\n"
        "    lookup_url_kwarg = 'user_id'\n"
        "    lookup_value_regex = '[0-9]+'\n"
        "class RegexUsers(NumericLookup):\n"
        "    def retrieve(self, request, user_id=None): return Response([], status=201)\n"
        "    @action(detail=False, url_path=r'(?P<name>[A-Za-z]+)')\n"
        "    def by_name(self, request, name=None): return Response([], status=202)\n"
        "    @action(detail=True, url_path=r'tags/(?P<tag>[A-Za-z]+)')\n"
        "    def tag(self, request, user_id=None, tag=None): return Response([], status=203)\n"
        "class ConverterLookup(ViewSet):\n"
        "    lookup_field = 'id'\n"
        "    lookup_url_kwarg = 'record_id'\n"
        "    lookup_value_converter = 'int'\n"
        "class ConverterUsers(ConverterLookup):\n"
        "    def retrieve(self, request, record_id=None): return Response([], status=204)\n"
        "    @action(detail=False, url_path='by-name/<slug:name>')\n"
        "    def by_name(self, request, name=None): return Response([], status=205)\n"
        "    @action(detail=True, url_path='tags/<slug:tag>')\n"
        "    def tag(self, request, record_id=None, tag=None): return Response([], status=206)\n"
    )
    (tmp_path / "lookup_urls.py").write_text(
        "from django.urls import include, path\n"
        "from rest_framework.routers import DefaultRouter\n"
        "from lookup_views import RegexUsers, ConverterUsers\n"
        "regex_router = DefaultRouter()\n"
        "regex_router.register('users', RegexUsers, basename='users')\n"
        "converter_router = DefaultRouter(use_regex_path=False)\n"
        "converter_router.register('converter-users', ConverterUsers, basename='converter-users')\n"
        "urlpatterns = [path('api/', include(regex_router.urls)), path('api/', include(converter_router.urls))]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.test import RequestFactory
        from django.urls import resolve

        urls = importlib.import_module("lookup_urls")
        views = importlib.import_module("lookup_views")
        factory = RequestFactory()

        def implementation_line(handler):
            source, first_line = inspect.getsourcelines(handler)
            offset = next(
                index
                for index, line in enumerate(source)
                if line.lstrip().startswith(f"def {handler.__name__}(")
            )
            return first_line + offset

        requests = {
            "/api/users/7/": ("retrieve", 201, views.RegexUsers.retrieve),
            "/api/users/Alice/": ("by_name", 202, views.RegexUsers.by_name),
            "/api/users/7/tags/green/": ("tag", 203, views.RegexUsers.tag),
            "/api/converter-users/7/": (
                "retrieve",
                204,
                views.ConverterUsers.retrieve,
            ),
            "/api/converter-users/by-name/alice/": (
                "by_name",
                205,
                views.ConverterUsers.by_name,
            ),
            "/api/converter-users/7/tags/green/": (
                "tag",
                206,
                views.ConverterUsers.tag,
            ),
        }
        runtime_routes = {}
        for path, (action, status, handler) in requests.items():
            match = resolve(path, urls)
            assert match.func.actions["get"] == action
            assert match.func(factory.get(path)).status_code == status
            runtime_routes[path] = (handler, implementation_line(handler))

        edges = graph(tmp_path)["edges"]
        shared_numeric_alpha_id = "route:/api/users/{}/"
        assert any(
            node["id"] == shared_numeric_alpha_id for node in graph(tmp_path)["nodes"]
        )
        shared_edges = [
            edge for edge in edges if edge["source"] == shared_numeric_alpha_id
        ]
        expected_shared = {
            "handler:lookup_views.py:RegexUsers.retrieve": runtime_routes[
                "/api/users/7/"
            ][1],
            "handler:lookup_views.py:RegexUsers.by_name": runtime_routes[
                "/api/users/Alice/"
            ][1],
        }
        for target, line in expected_shared.items():
            edge = next(
                edge
                for edge in shared_edges
                if edge["kind"] == "handles_GET" and edge["target"] == target
            )
            assert edge["path"] == "lookup_views.py"
            assert edge["line"] == line

        expected_routes = {
            "route:/api/users/{}/tags/{}/": (
                "handler:lookup_views.py:RegexUsers.tag",
                runtime_routes["/api/users/7/tags/green/"][1],
            ),
            "route:/api/converter-users/{}/": (
                "handler:lookup_views.py:ConverterUsers.retrieve",
                runtime_routes["/api/converter-users/7/"][1],
            ),
            "route:/api/converter-users/by-name/{}/": (
                "handler:lookup_views.py:ConverterUsers.by_name",
                runtime_routes["/api/converter-users/by-name/alice/"][1],
            ),
            "route:/api/converter-users/{}/tags/{}/": (
                "handler:lookup_views.py:ConverterUsers.tag",
                runtime_routes["/api/converter-users/7/tags/green/"][1],
            ),
        }
        for route, (target, line) in expected_routes.items():
            edge = next(
                edge
                for edge in edges
                if edge["source"] == route
                and edge["kind"] == "handles_GET"
                and edge["target"] == target
            )
            assert edge["path"] == "lookup_views.py"
            assert edge["line"] == line
    finally:
        sys.modules.pop("lookup_urls", None)
        sys.modules.pop("lookup_views", None)
