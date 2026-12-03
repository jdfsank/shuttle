import importlib
import sys

from shuttle.analysis import graph


def test_router_get_head_and_options_bindings_match_real_drf(
    tmp_path, monkeypatch, django_runtime
):
    (tmp_path / "http_views.py").write_text(
        "from rest_framework.decorators import action\n"
        "from rest_framework.response import Response\n"
        "from rest_framework.viewsets import ViewSet\n"
        "class Users(ViewSet):\n"
        "    def list(self, request): return Response([])\n"
        "    def retrieve(self, request, pk=None): return Response({})\n"
        "    def post(self, request): return Response([], status=201)\n"
        "class NoHead(ViewSet):\n"
        "    http_method_names = ['get', 'options']\n"
        "    def list(self, request): return Response([])\n"
        "class HeadOnly(ViewSet):\n"
        "    http_method_names = ['head', 'options']\n"
        "    def list(self, request): return Response([])\n"
        "class NoOptions(ViewSet):\n"
        "    http_method_names = ['get', 'head']\n"
        "    def list(self, request): return Response([])\n"
        "class NoMetadata(ViewSet):\n"
        "    metadata_class = None\n"
        "    def list(self, request): return Response([])\n"
        "class CustomOptions(ViewSet):\n"
        "    metadata_class = None\n"
        "    def list(self, request): return Response([])\n"
        "    def options(self, request, *args, **kwargs):\n"
        "        return Response({'custom': True})\n"
        "class MappedAction(ViewSet):\n"
        "    @action(methods=['get'], detail=False)\n"
        "    def report(self, request): return Response([])\n"
        "    @report.mapping.head\n"
        "    def report_head(self, request): return Response([], status=202)\n"
        "class RestrictedAction(ViewSet):\n"
        "    @action(methods=['get'], detail=False, http_method_names=['get'])\n"
        "    def report(self, request): return Response([])\n"
        "class LocalOptionsAction(ViewSet):\n"
        "    http_method_names = ['get']\n"
        "    @action(methods=['get'], detail=False, http_method_names=['get', 'options'])\n"
        "    def report(self, request): return Response([])\n"
        "class Empty(ViewSet):\n"
        "    pass\n"
    )
    (tmp_path / "http_urls.py").write_text(
        "from django.urls import include, path\n"
        "from rest_framework.routers import DefaultRouter\n"
        "from http_views import Users, NoHead, HeadOnly, NoOptions, NoMetadata, CustomOptions, MappedAction, RestrictedAction, LocalOptionsAction, Empty\n"
        "router = DefaultRouter()\n"
        "router.register('users', Users, basename='users')\n"
        "router.register('no-head', NoHead, basename='no-head')\n"
        "router.register('head-only', HeadOnly, basename='head-only')\n"
        "router.register('no-options', NoOptions, basename='no-options')\n"
        "router.register('no-metadata', NoMetadata, basename='no-metadata')\n"
        "router.register('custom-options', CustomOptions, basename='custom-options')\n"
        "router.register('mapped', MappedAction, basename='mapped')\n"
        "router.register('restricted-action', RestrictedAction, basename='restricted-action')\n"
        "router.register('local-options-action', LocalOptionsAction, basename='local-options-action')\n"
        "router.register('empty', Empty, basename='empty')\n"
        "urlpatterns = [path('api/', include(router.urls))]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.test import RequestFactory
        from django.urls import resolve

        urls = importlib.import_module("http_urls")
        factory = RequestFactory()
        normal = resolve("/api/users/", urls).func
        assert normal(factory.head("/api/users/")).status_code == 200
        assert normal(factory.options("/api/users/")).status_code == 200
        assert normal(factory.post("/api/users/")).status_code == 201

        head_only = resolve("/api/head-only/", urls).func
        assert head_only(factory.head("/api/head-only/")).status_code == 200
        assert head_only(factory.get("/api/head-only/")).status_code == 405

        no_head = resolve("/api/no-head/", urls).func
        assert no_head(factory.head("/api/no-head/")).status_code == 405
        no_options = resolve("/api/no-options/", urls).func
        assert no_options(factory.options("/api/no-options/")).status_code == 405
        no_metadata = resolve("/api/no-metadata/", urls).func
        assert no_metadata(factory.options("/api/no-metadata/")).status_code == 405

        custom_options = resolve("/api/custom-options/", urls).func
        assert (
            custom_options(factory.options("/api/custom-options/")).status_code == 200
        )

        mapped = resolve("/api/mapped/report/", urls).func
        assert mapped(factory.head("/api/mapped/report/")).status_code == 202
        restricted = resolve("/api/restricted-action/report/", urls).func
        assert (
            restricted(factory.head("/api/restricted-action/report/")).status_code
            == 405
        )
        local_options = resolve("/api/local-options-action/report/", urls).func
        assert (
            local_options(
                factory.options("/api/local-options-action/report/")
            ).status_code
            == 200
        )
        assert not any(
            edge["source"] == "route:/api/empty/" for edge in graph(tmp_path)["edges"]
        )

        edges = graph(tmp_path)["edges"]
        user_edges = [edge for edge in edges if edge["source"] == "route:/api/users/"]
        assert any(
            edge["kind"] == "handles_HEAD"
            and edge["target"] == "handler:http_views.py:Users.list"
            for edge in user_edges
        )
        assert any(
            edge["kind"] == "handles_POST"
            and edge["target"] == "handler:http_views.py:Users.post"
            for edge in user_edges
        )
        assert not any(edge["kind"] == "handles_OPTIONS" for edge in user_edges)
        assert any(
            edge["target"] == "route:/api/users/" and edge["kind"] == "defines_options"
            for edge in edges
        )

        mapped_edges = [
            edge for edge in edges if edge["source"] == "route:/api/mapped/report/"
        ]
        assert any(
            edge["kind"] == "handles_HEAD"
            and edge["target"] == "handler:http_views.py:MappedAction.report_head"
            for edge in mapped_edges
        )
        assert any(
            edge["target"] == "route:/api/mapped/report/"
            and edge["kind"] == "defines_options"
            for edge in edges
        )

        assert not any(
            edge["target"] == "route:/api/no-metadata/"
            and edge["kind"] == "defines_options"
            for edge in edges
        )
        assert not any(
            edge["target"] == "route:/api/no-options/"
            and edge["kind"] == "defines_options"
            for edge in edges
        )
        custom_options_edges = [
            edge for edge in edges if edge["source"] == "route:/api/custom-options/"
        ]
        assert any(
            edge["kind"] == "handles_OPTIONS"
            and edge["target"] == "handler:http_views.py:CustomOptions.options"
            for edge in custom_options_edges
        )
        assert any(
            edge["kind"] == "defines_options"
            and edge["target"] == "route:/api/local-options-action/report/"
            for edge in edges
        )

        restricted_edges = [
            edge
            for edge in edges
            if edge["source"] == "route:/api/restricted-action/report/"
        ]
        assert not any(edge["kind"] == "handles_HEAD" for edge in restricted_edges)
    finally:
        sys.modules.pop("http_urls", None)
        sys.modules.pop("http_views", None)
