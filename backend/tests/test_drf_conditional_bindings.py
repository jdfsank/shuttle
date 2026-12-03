import importlib
import inspect
import sys

from shuttle.analysis import graph


def test_conditional_viewset_methods_follow_static_and_runtime_bindings(
    tmp_path, monkeypatch, django_runtime
):
    (tmp_path / "conditional_views.py").write_text(
        "from typing import Callable\n"
        "from rest_framework.response import Response\n"
        "from rest_framework.viewsets import ViewSet\n"
        "EXPOSE_CURRENT_LIST = True\n"
        "EXPOSE_BASE_LIST = False\n"
        "def runtime_switch(): return True\n"
        "class BaseUsers(ViewSet):\n"
        "    def list(self, request): return Response([], status=200)\n"
        "class EnabledUsers(BaseUsers):\n"
        "    if EXPOSE_CURRENT_LIST:\n"
        "        def list(self, request): return Response([], status=201)\n"
        "class BaseOnlyUsers(BaseUsers):\n"
        "    if EXPOSE_BASE_LIST:\n"
        "        def list(self, request): return Response([], status=202)\n"
        "class DynamicUsers(BaseUsers):\n"
        "    if runtime_switch():\n"
        "        def list(self, request): return Response([], status=203)\n"
        "class AnnotatedUsers(BaseUsers):\n"
        "    list: Callable[..., Response]\n"
    )
    (tmp_path / "conditional_urls.py").write_text(
        "from django.urls import include, path\n"
        "from rest_framework.routers import DefaultRouter\n"
        "from conditional_views import EnabledUsers, BaseOnlyUsers, DynamicUsers, AnnotatedUsers\n"
        "router = DefaultRouter()\n"
        "router.register('enabled', EnabledUsers, basename='enabled')\n"
        "router.register('base-only', BaseOnlyUsers, basename='base-only')\n"
        "router.register('dynamic', DynamicUsers, basename='dynamic')\n"
        "router.register('annotated', AnnotatedUsers, basename='annotated')\n"
        "urlpatterns = [path('api/', include(router.urls))]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.test import RequestFactory
        from django.urls import resolve

        urls = importlib.import_module("conditional_urls")
        views = importlib.import_module("conditional_views")
        factory = RequestFactory()
        expected_runtime = {
            "enabled": (201, views.EnabledUsers.list),
            "base-only": (200, views.BaseUsers.list),
            "dynamic": (203, views.DynamicUsers.list),
            "annotated": (200, views.BaseUsers.list),
        }
        for prefix, (status, handler) in expected_runtime.items():
            callback = resolve(f"/api/{prefix}/", urls).func
            path = f"/api/{prefix}/"
            assert callback(factory.get(path)).status_code == status
            assert callback(factory.head(path)).status_code == status

        edges = graph(tmp_path)["edges"]
        expected_static = {
            "enabled": (
                "handler:conditional_views.py:EnabledUsers.list",
                "high",
                views.EnabledUsers.list,
            ),
            "base-only": (
                "handler:conditional_views.py:BaseUsers.list",
                "high",
                views.BaseUsers.list,
            ),
            "annotated": (
                "handler:conditional_views.py:BaseUsers.list",
                "high",
                views.BaseUsers.list,
            ),
        }
        for prefix, (target, confidence, handler) in expected_static.items():
            implementation_line = inspect.getsourcelines(handler)[1]
            for method in ("GET", "HEAD"):
                edge = next(
                    edge
                    for edge in edges
                    if edge["source"] == f"route:/api/{prefix}/"
                    and edge["kind"] == f"handles_{method}"
                    and edge["target"] == target
                )
                assert edge["confidence"] == confidence
                assert edge["line"] == implementation_line

        dynamic_edges = [
            edge for edge in edges if edge["source"] == "route:/api/dynamic/"
        ]
        expected_dynamic = {
            "handler:conditional_views.py:DynamicUsers.list": views.DynamicUsers.list,
            "handler:conditional_views.py:BaseUsers.list": views.BaseUsers.list,
        }
        for method in ("GET", "HEAD"):
            for target, handler in expected_dynamic.items():
                edge = next(
                    edge
                    for edge in dynamic_edges
                    if edge["kind"] == f"possible_handles_{method}"
                    and edge["target"] == target
                )
                assert edge["confidence"] == "low"
                assert edge["line"] == inspect.getsourcelines(handler)[1]
        assert not any(
            edge["kind"] in {"handles_GET", "handles_HEAD"} for edge in dynamic_edges
        )
    finally:
        sys.modules.pop("conditional_urls", None)
        sys.modules.pop("conditional_views", None)
