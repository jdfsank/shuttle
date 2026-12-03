import importlib
import sys

import pytest

from shuttle.analysis import graph


def test_django_and_drf_as_view_dispatch_matches_runtime_methods(
    tmp_path, monkeypatch, django_runtime
):
    (tmp_path / "dispatch_views.py").write_text(
        "from django.http import HttpResponse\n"
        "from django.views import View\n"
        "from rest_framework.response import Response\n"
        "from rest_framework.views import APIView\n"
        "from rest_framework.viewsets import ViewSet\n"
        "class ManualMapping(ViewSet):\n"
        "    http_method_names = ['head', 'options']\n"
        "    def list(self, request): return Response([], status=201)\n"
        "class DisabledOptions(ViewSet):\n"
        "    http_method_names = ['get']\n"
        "    def list(self, request): return Response([], status=202)\n"
        "    def options(self, request, *args, **kwargs): return Response([], status=203)\n"
        "class ApiImplicit(APIView):\n"
        "    def get(self, request): return Response([], status=204)\n"
        "    def post(self, request): return Response([], status=205)\n"
        "class ApiExplicit(APIView):\n"
        "    def get(self, request): return Response([], status=206)\n"
        "    def head(self, request): return Response([], status=207)\n"
        "    def post(self, request): return Response([], status=208)\n"
        "    def options(self, request, *args, **kwargs): return Response([], status=209)\n"
        "class ApiConfigured(APIView):\n"
        "    http_method_names = ['post']\n"
        "    def get(self, request): return Response([], status=210)\n"
        "    def post(self, request): return Response([], status=211)\n"
        "    def options(self, request, *args, **kwargs): return Response([], status=212)\n"
        "class LiteralPath(APIView):\n"
        "    def get(self, request): return Response([], status=213)\n"
        "class PlainDjangoView(View):\n"
        "    def get(self, request): return HttpResponse('get', status=214)\n"
        "    def post(self, request): return HttpResponse('post', status=215)\n"
    )
    (tmp_path / "dispatch_urls.py").write_text(
        "from django.urls import path\n"
        "from dispatch_views import ManualMapping, DisabledOptions, ApiImplicit, ApiExplicit, ApiConfigured, LiteralPath, PlainDjangoView\n"
        "urlpatterns = [\n"
        "    path('api/manual/', ManualMapping.as_view({'get': 'list'})),\n"
        "    path('api/no-options/', DisabledOptions.as_view({'get': 'list'})),\n"
        "    path('api/implicit/', ApiImplicit.as_view()),\n"
        "    path('api/explicit/', ApiExplicit.as_view()),\n"
        "    path('api/configured/', ApiConfigured.as_view(http_method_names=['get', 'head'], metadata_class=None)),\n"
        "    path('api/literal', LiteralPath.as_view()),\n"
        "    path('api/django/', PlainDjangoView.as_view()),\n"
        "]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.test import Client, override_settings
        from django.urls import Resolver404, resolve

        urls = importlib.import_module("dispatch_urls")
        with override_settings(ROOT_URLCONF="dispatch_urls"):
            client = Client()
            assert client.head("/api/manual/").status_code == 201
            assert client.get("/api/manual/").status_code == 405
            assert client.options("/api/no-options/").status_code == 405
            assert client.options("/api/implicit/").status_code == 200
            assert client.get("/api/implicit/").status_code == 204
            assert client.head("/api/implicit/").status_code == 204
            assert client.post("/api/implicit/").status_code == 205
            assert client.get("/api/explicit/").status_code == 206
            assert client.head("/api/explicit/").status_code == 207
            assert client.post("/api/explicit/").status_code == 208
            assert client.options("/api/explicit/").status_code == 209
            assert client.get("/api/configured/").status_code == 210
            assert client.head("/api/configured/").status_code == 210
            assert client.post("/api/configured/").status_code == 405
            assert client.options("/api/configured/").status_code == 405
            assert client.get("/api/literal").status_code == 213
            with pytest.raises(Resolver404):
                resolve("/api/literal/", urls)
            assert client.get("/api/django/").status_code == 214
            assert client.post("/api/django/").status_code == 215

        edges = graph(tmp_path)["edges"]

        def related(path):
            return [edge for edge in edges if edge["source"] == f"route:{path}"]

        manual = related("/api/manual/")
        assert any(
            edge["kind"] == "handles_HEAD"
            and edge["target"] == "handler:dispatch_views.py:ManualMapping.list"
            for edge in manual
        )
        assert not any(edge["kind"] == "handles_GET" for edge in manual)

        disabled_options = related("/api/no-options/")
        assert not any(
            edge["kind"] in {"defines_options", "handles_OPTIONS"}
            for edge in disabled_options
        )

        implicit = related("/api/implicit/")
        assert any(
            edge["kind"] == "handles_GET"
            and edge["target"] == "handler:dispatch_views.py:ApiImplicit.get"
            for edge in implicit
        )
        assert any(
            edge["kind"] == "handles_HEAD"
            and edge["target"] == "handler:dispatch_views.py:ApiImplicit.get"
            for edge in implicit
        )
        assert any(
            edge["kind"] == "handles_POST"
            and edge["target"] == "handler:dispatch_views.py:ApiImplicit.post"
            for edge in implicit
        )
        assert any(
            edge["target"] == "route:/api/implicit/"
            and edge["kind"] == "defines_options"
            for edge in edges
        )
        assert not any(edge["kind"] == "handles_OPTIONS" for edge in implicit)

        explicit = related("/api/explicit/")
        for method, target in (
            ("GET", "handler:dispatch_views.py:ApiExplicit.get"),
            ("HEAD", "handler:dispatch_views.py:ApiExplicit.head"),
            ("POST", "handler:dispatch_views.py:ApiExplicit.post"),
            ("OPTIONS", "handler:dispatch_views.py:ApiExplicit.options"),
        ):
            assert any(
                edge["kind"] == f"handles_{method}" and edge["target"] == target
                for edge in explicit
            )

        configured = related("/api/configured/")
        assert any(edge["kind"] == "handles_GET" for edge in configured)
        assert any(edge["kind"] == "handles_HEAD" for edge in configured)
        assert not any(
            edge["kind"] in {"handles_POST", "defines_options", "handles_OPTIONS"}
            for edge in configured
        )

        assert any(
            edge["target"] == "route:/api/literal" and edge["kind"] == "defines_get"
            for edge in edges
        )
        plain = related("/api/django/")
        assert any(edge["kind"] == "handles_GET" for edge in plain)
        assert any(edge["kind"] == "handles_POST" for edge in plain)
    finally:
        sys.modules.pop("dispatch_urls", None)
        sys.modules.pop("dispatch_views", None)
