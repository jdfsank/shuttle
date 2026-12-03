import importlib
import inspect
import sys

from shuttle.analysis import graph


def test_overloaded_viewset_handlers_point_to_runtime_implementation_lines(
    tmp_path, monkeypatch, django_runtime
):
    (tmp_path / "overload_handlers.py").write_text(
        "from typing import Literal, overload\n"
        "from rest_framework.response import Response\n"
        "@overload\n"
        "def module_list(self, request, mode: Literal['brief']): ...\n"
        "@overload\n"
        "def module_list(self, request, mode: Literal['full']): ...\n"
        "def module_list(self, request, mode='brief'):\n"
        "    return Response([], status=203)\n"
    )
    (tmp_path / "overload_views.py").write_text(
        "from typing import Literal, overload\n"
        "from rest_framework.response import Response\n"
        "from rest_framework.viewsets import ViewSet\n"
        "from overload_handlers import module_list\n"
        "class Direct(ViewSet):\n"
        "    @overload\n"
        "    def list(self, request, mode: Literal['brief']): ...\n"
        "    @overload\n"
        "    def list(self, request, mode: Literal['full']): ...\n"
        "    def list(self, request, mode='brief'):\n"
        "        return Response([], status=201)\n"
        "class Base(ViewSet):\n"
        "    @overload\n"
        "    def list(self, request, mode: Literal['brief']): ...\n"
        "    @overload\n"
        "    def list(self, request, mode: Literal['full']): ...\n"
        "    def list(self, request, mode='brief'):\n"
        "        return Response([], status=202)\n"
        "class Inherited(Base):\n"
        "    pass\n"
        "class Alias(Base):\n"
        "    list = Base.list\n"
        "class ModuleAlias(ViewSet):\n"
        "    list = module_list\n"
    )
    (tmp_path / "overload_urls.py").write_text(
        "from django.urls import include, path\n"
        "from rest_framework.routers import DefaultRouter\n"
        "from overload_views import Direct, Inherited, Alias, ModuleAlias\n"
        "router = DefaultRouter()\n"
        "router.register('direct', Direct, basename='direct')\n"
        "router.register('inherited', Inherited, basename='inherited')\n"
        "router.register('alias', Alias, basename='alias')\n"
        "router.register('module-alias', ModuleAlias, basename='module-alias')\n"
        "urlpatterns = [path('api/', include(router.urls))]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.test import RequestFactory
        from django.urls import resolve

        urls = importlib.import_module("overload_urls")
        views = importlib.import_module("overload_views")
        handlers = importlib.import_module("overload_handlers")
        factory = RequestFactory()
        expected = {
            "direct": (201, "handler:overload_views.py:Direct.list", views.Direct.list),
            "inherited": (
                202,
                "handler:overload_views.py:Base.list",
                views.Inherited.list,
            ),
            "alias": (202, "handler:overload_views.py:Base.list", views.Alias.list),
            "module-alias": (
                203,
                "handler:overload_handlers.py:module_list",
                handlers.module_list,
            ),
        }

        edges = graph(tmp_path)["edges"]
        for prefix, (status, target, function) in expected.items():
            callback = resolve(f"/api/{prefix}/", urls).func
            path = f"/api/{prefix}/"
            assert callback(factory.get(path)).status_code == status
            assert callback(factory.head(path)).status_code == status
            implementation_line = inspect.getsourcelines(function)[1]
            for method in ("GET", "HEAD"):
                edge = next(
                    edge
                    for edge in edges
                    if edge["source"] == f"route:{path}"
                    and edge["kind"] == f"handles_{method}"
                    and edge["target"] == target
                )
                assert edge["path"] == (
                    "overload_handlers.py"
                    if prefix == "module-alias"
                    else "overload_views.py"
                )
                assert edge["line"] == implementation_line
    finally:
        sys.modules.pop("overload_urls", None)
        sys.modules.pop("overload_views", None)
        sys.modules.pop("overload_handlers", None)
