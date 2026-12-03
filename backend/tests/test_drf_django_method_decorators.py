import importlib
import sys

from shuttle.analysis import graph


def test_django_method_decorators_limit_real_viewset_dispatch(
    tmp_path, monkeypatch, django_runtime
):
    (tmp_path / "decorated_views.py").write_text(
        "from django.utils.decorators import method_decorator\n"
        "from django.views.decorators.http import require_http_methods, require_safe\n"
        "from rest_framework.response import Response\n"
        "from rest_framework.viewsets import ViewSet\n"
        "@method_decorator(require_safe, name='dispatch')\n"
        "class SafeUsers(ViewSet):\n"
        "    def list(self, request): return Response([], status=201)\n"
        "    def create(self, request): return Response([], status=202)\n"
        "class MethodLimitedUsers(ViewSet):\n"
        "    @method_decorator(require_http_methods(['GET']))\n"
        "    def list(self, request): return Response([], status=203)\n"
        "    def create(self, request): return Response([], status=204)\n"
        "def require_safe(view):\n"
        "    return view\n"
        "@method_decorator(require_safe, name='dispatch')\n"
        "class SameNamedUsers(ViewSet):\n"
        "    def list(self, request): return Response([], status=205)\n"
        "    def create(self, request): return Response([], status=206)\n"
    )
    (tmp_path / "decorated_urls.py").write_text(
        "from django.urls import include, path\n"
        "from rest_framework.routers import DefaultRouter\n"
        "from decorated_views import SafeUsers, MethodLimitedUsers, SameNamedUsers\n"
        "router = DefaultRouter()\n"
        "router.register('safe', SafeUsers, basename='safe')\n"
        "router.register('method-limited', MethodLimitedUsers, basename='method-limited')\n"
        "router.register('same-named', SameNamedUsers, basename='same-named')\n"
        "urlpatterns = [path('api/', include(router.urls))]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.test import Client, override_settings

        importlib.import_module("decorated_urls")
        with override_settings(ROOT_URLCONF="decorated_urls"):
            client = Client()
            assert client.get("/api/safe/").status_code == 201
            assert client.head("/api/safe/").status_code == 201
            assert client.post("/api/safe/").status_code == 405
            assert client.options("/api/safe/").status_code == 405

            assert client.get("/api/method-limited/").status_code == 203
            assert client.head("/api/method-limited/").status_code == 405
            assert client.post("/api/method-limited/").status_code == 204

            assert client.get("/api/same-named/").status_code == 205
            assert client.post("/api/same-named/").status_code == 206

        edges = graph(tmp_path)["edges"]

        def handler_edges(path):
            return [edge for edge in edges if edge["source"] == f"route:{path}"]

        safe = handler_edges("/api/safe/")
        assert any(
            edge["kind"] == "handles_GET"
            and edge["target"] == "handler:decorated_views.py:SafeUsers.list"
            for edge in safe
        )
        assert any(
            edge["kind"] == "handles_HEAD"
            and edge["target"] == "handler:decorated_views.py:SafeUsers.list"
            for edge in safe
        )
        assert not any(
            edge["kind"] in {"handles_POST", "handles_OPTIONS"} for edge in safe
        )

        method_limited = handler_edges("/api/method-limited/")
        assert any(
            edge["kind"] == "handles_GET"
            and edge["target"] == "handler:decorated_views.py:MethodLimitedUsers.list"
            for edge in method_limited
        )
        assert not any(
            edge["kind"] == "handles_HEAD"
            and edge["target"] == "handler:decorated_views.py:MethodLimitedUsers.list"
            for edge in method_limited
        )
        assert any(
            edge["kind"] == "handles_POST"
            and edge["target"] == "handler:decorated_views.py:MethodLimitedUsers.create"
            for edge in method_limited
        )

        same_named = handler_edges("/api/same-named/")
        assert any(
            edge["kind"] == "handles_POST"
            and edge["target"] == "handler:decorated_views.py:SameNamedUsers.create"
            for edge in same_named
        )
    finally:
        sys.modules.pop("decorated_urls", None)
        sys.modules.pop("decorated_views", None)
