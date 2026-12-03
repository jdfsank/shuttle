import importlib
import inspect
import sys

from shuttle.analysis import graph


def test_parameterized_and_aliased_generic_mixin_bases_keep_list_routes(
    tmp_path, monkeypatch, django_runtime
):
    (tmp_path / "generic_views.py").write_text(
        "from typing import Generic, TypeVar\n"
        "from rest_framework.response import Response\n"
        "from rest_framework.viewsets import GenericViewSet\n"
        "T = TypeVar('T')\n"
        "class UserListMixin(Generic[T]):\n"
        "    def list(self, request): return Response([], status=207)\n"
        "class ParameterizedUsers(UserListMixin[str], GenericViewSet):\n"
        "    pass\n"
        "class PlainUsers(UserListMixin, GenericViewSet):\n"
        "    pass\n"
        "ConcreteMixin = UserListMixin[str]\n"
        "class AliasedUsers(ConcreteMixin, GenericViewSet):\n"
        "    pass\n"
    )
    (tmp_path / "generic_urls.py").write_text(
        "from django.urls import include, path\n"
        "from rest_framework.routers import DefaultRouter\n"
        "from generic_views import ParameterizedUsers, PlainUsers, AliasedUsers\n"
        "router = DefaultRouter()\n"
        "router.register('parameterized', ParameterizedUsers, basename='parameterized')\n"
        "router.register('plain', PlainUsers, basename='plain')\n"
        "router.register('aliased', AliasedUsers, basename='aliased')\n"
        "urlpatterns = [path('api/', include(router.urls))]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.test import RequestFactory
        from django.urls import resolve

        urls = importlib.import_module("generic_urls")
        views = importlib.import_module("generic_views")
        factory = RequestFactory()
        source, first_line = inspect.getsourcelines(views.UserListMixin.list)
        implementation_line = first_line + next(
            index
            for index, line in enumerate(source)
            if line.lstrip().startswith("def list(")
        )

        edges = graph(tmp_path)["edges"]
        for prefix in ("parameterized", "plain", "aliased"):
            path = f"/api/{prefix}/"
            callback = resolve(path, urls).func
            assert callback(factory.get(path)).status_code == 207
            assert callback(factory.head(path)).status_code == 207
            for method in ("GET", "HEAD"):
                edge = next(
                    edge
                    for edge in edges
                    if edge["source"] == f"route:{path}"
                    and edge["kind"] == f"handles_{method}"
                    and edge["target"] == "handler:generic_views.py:UserListMixin.list"
                )
                assert edge["path"] == "generic_views.py"
                assert edge["line"] == implementation_line
    finally:
        sys.modules.pop("generic_urls", None)
        sys.modules.pop("generic_views", None)
