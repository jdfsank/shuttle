import ast
import importlib
import sys

from shuttle.analysis import graph
from shuttle.drf import DRFResolver


def test_callable_aliases_keep_real_drf_targets_and_head_bindings(
    tmp_path, monkeypatch, django_runtime
):
    (tmp_path / "handlers.py").write_text(
        "from rest_framework.response import Response\n"
        "def module_list(self, request): return Response([], status=201)\n"
        "def imported_list_impl(self, request): return Response([], status=202)\n"
        "imported_list = imported_list_impl\n"
        "def make_handler(): return None\n"
    )
    (tmp_path / "base_views.py").write_text(
        "from rest_framework.response import Response\n"
        "from rest_framework.viewsets import ViewSet\n"
        "class ImportedBase(ViewSet):\n"
        "    def old_list(self, request): return Response([], status=205)\n"
    )
    (tmp_path / "http_views.py").write_text(
        "from handlers import imported_list, make_handler, module_list\n"
        "from base_views import ImportedBase as ParentView\n"
        "from rest_framework.mixins import ListModelMixin\n"
        "from rest_framework.response import Response\n"
        "from rest_framework.viewsets import ViewSet\n"
        "class Base(ViewSet):\n"
        "    def list(self, request): return Response([], status=203)\n"
        "    def old_list(self, request): return Response([], status=204)\n"
        "class InheritedAlias(Base):\n"
        "    list = Base.list\n"
        "class ChainedAlias(Base):\n"
        "    original_list = Base.list\n"
        "    list = original_list\n"
        "class RenamedAlias(Base):\n"
        "    list = Base.old_list\n"
        "class ModuleAlias(ViewSet):\n"
        "    list = module_list\n"
        "class ImportedAlias(ViewSet):\n"
        "    list = imported_list\n"
        "class ImportedParentAlias(ParentView):\n"
        "    list = ParentView.old_list\n"
        "class MixinAlias(ViewSet):\n"
        "    list = ListModelMixin.list\n"
        "class HiddenAlias(Base):\n"
        "    list = None\n"
        "class DynamicAlias(Base):\n"
        "    list = make_handler()\n"
    )
    (tmp_path / "http_urls.py").write_text(
        "from django.urls import include, path\n"
        "from rest_framework.routers import DefaultRouter\n"
        "from http_views import InheritedAlias, ChainedAlias, RenamedAlias, ModuleAlias, ImportedAlias, ImportedParentAlias, MixinAlias, HiddenAlias, DynamicAlias\n"
        "router = DefaultRouter()\n"
        "router.register('inherited', InheritedAlias, basename='inherited')\n"
        "router.register('chained', ChainedAlias, basename='chained')\n"
        "router.register('renamed', RenamedAlias, basename='renamed')\n"
        "router.register('module', ModuleAlias, basename='module')\n"
        "router.register('imported', ImportedAlias, basename='imported')\n"
        "router.register('imported-parent', ImportedParentAlias, basename='imported-parent')\n"
        "router.register('mixin', MixinAlias, basename='mixin')\n"
        "router.register('hidden', HiddenAlias, basename='hidden')\n"
        "router.register('dynamic', DynamicAlias, basename='dynamic')\n"
        "urlpatterns = [path('api/', include(router.urls))]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.test import RequestFactory
        from django.urls import resolve

        urls = importlib.import_module("http_urls")
        factory = RequestFactory()
        responses = {
            "inherited": 203,
            "chained": 203,
            "renamed": 204,
            "module": 201,
            "imported": 202,
            "imported-parent": 205,
        }
        for prefix, expected_status in responses.items():
            view = resolve(f"/api/{prefix}/", urls).func
            assert view(factory.get(f"/api/{prefix}/")).status_code == expected_status
            assert view(factory.head(f"/api/{prefix}/")).status_code == expected_status

        edges = graph(tmp_path)["edges"]
        expected_targets = {
            "inherited": "handler:http_views.py:Base.list",
            "chained": "handler:http_views.py:Base.list",
            "renamed": "handler:http_views.py:Base.old_list",
            "module": "handler:handlers.py:module_list",
            "imported": "handler:handlers.py:imported_list_impl",
            "imported-parent": "handler:base_views.py:ImportedBase.old_list",
        }
        for prefix, target in expected_targets.items():
            route_edges = [
                edge for edge in edges if edge["source"] == f"route:/api/{prefix}/"
            ]
            assert any(
                edge["kind"] == "handles_GET" and edge["target"] == target
                for edge in route_edges
            )
            assert any(
                edge["kind"] == "handles_HEAD" and edge["target"] == target
                for edge in route_edges
            )

        mixin_edges = [edge for edge in edges if edge["source"] == "route:/api/mixin/"]
        assert any(
            edge["kind"] == "defines_get"
            for edge in edges
            if edge["target"] == "route:/api/mixin/"
        )
        assert not any(
            edge["kind"] in {"handles_GET", "handles_HEAD"} for edge in mixin_edges
        )
        assert not any(
            edge["source"] in {"route:/api/hidden/", "route:/api/dynamic/"}
            and edge["kind"] in {"handles_GET", "handles_HEAD"}
            for edge in edges
        )
    finally:
        sys.modules.pop("http_urls", None)
        sys.modules.pop("http_views", None)
        sys.modules.pop("handlers", None)


def test_callable_alias_cycle_is_not_resolved_as_a_handler(tmp_path):
    file = tmp_path / "views.py"
    source = (
        "from rest_framework.viewsets import ViewSet\n"
        "class Users(ViewSet):\n"
        "    list = list\n"
    )
    resolver = DRFResolver(
        tmp_path,
        {file: ast.parse(source)},
        {},
        {file: {"ViewSet": "rest_framework.viewsets.ViewSet"}},
        {},
    )
    mro = resolver._mro((file, "Users"))
    binding = resolver._lookup(mro, "list")

    assert binding is not None
    assert isinstance(binding[1], ast.Assign)
    assert resolver.resolve(file, "Users") == []
