import importlib
import inspect
import sys

from shuttle.analysis import graph


def test_local_and_imported_viewset_base_aliases_match_runtime_mro(
    tmp_path, monkeypatch, django_runtime
):
    package = tmp_path / "fixture_api"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "base.py").write_text(
        "from rest_framework.response import Response\n"
        "from rest_framework.viewsets import ViewSet\n"
        "class ImportedReadUsers(ViewSet):\n"
        "    def list(self, request): return Response([], status=205)\n"
    )
    (package / "views.py").write_text(
        "from rest_framework.response import Response\n"
        "from rest_framework.viewsets import ViewSet\n"
        "from .base import ImportedReadUsers as Imported\n"
        "class ReadUsers(ViewSet):\n"
        "    def list(self, request): return Response([], status=201)\n"
        "class OtherUsers(ViewSet):\n"
        "    def list(self, request): return Response([], status=202)\n"
        "BaseUsers = ReadUsers\n"
        "class Users(BaseUsers):\n"
        "    pass\n"
        "BaseUsers = OtherUsers\n"
        "ImportedUsers = Imported\n"
        "class ImportedUsersView(ImportedUsers):\n"
        "    pass\n"
        "ImportedUsers = OtherUsers\n"
    )
    (package / "urls.py").write_text(
        "from django.urls import include, path\n"
        "from rest_framework.routers import DefaultRouter\n"
        "from .views import Users, ImportedUsersView\n"
        "router = DefaultRouter()\n"
        "router.register('users', Users, basename='users')\n"
        "router.register('imported-users', ImportedUsersView, basename='imported-users')\n"
        "urlpatterns = [path('api/', include(router.urls))]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.test import RequestFactory
        from django.urls import resolve

        urls = importlib.import_module("fixture_api.urls")
        views = importlib.import_module("fixture_api.views")
        base = importlib.import_module("fixture_api.base")
        factory = RequestFactory()
        cases = {
            "users": (
                201,
                views.Users.list,
                "handler:fixture_api/views.py:ReadUsers.list",
                "fixture_api/views.py",
            ),
            "imported-users": (
                205,
                views.ImportedUsersView.list,
                "handler:fixture_api/base.py:ImportedReadUsers.list",
                "fixture_api/base.py",
            ),
        }
        assert views.Users.__mro__[1] is views.ReadUsers
        assert views.ImportedUsersView.__mro__[1] is base.ImportedReadUsers

        edges = graph(tmp_path)["edges"]
        for prefix, (status, handler, target, source_path) in cases.items():
            route_path = f"/api/{prefix}/"
            callback = resolve(route_path, urls).func
            assert callback(factory.get(route_path)).status_code == status
            assert callback(factory.head(route_path)).status_code == status
            implementation_lines, start_line = inspect.getsourcelines(handler)
            implementation_offset = next(
                index
                for index, line in enumerate(implementation_lines)
                if line.lstrip().startswith("def list(")
            )
            implementation_line = start_line + implementation_offset
            route_edges = [
                edge for edge in edges if edge["source"] == f"route:{route_path}"
            ]
            for method in ("GET", "HEAD"):
                edge = next(
                    edge
                    for edge in route_edges
                    if edge["kind"] == f"handles_{method}" and edge["target"] == target
                )
                assert edge["path"] == source_path
                assert edge["line"] == implementation_line
    finally:
        sys.modules.pop("fixture_api.urls", None)
        sys.modules.pop("fixture_api.views", None)
        sys.modules.pop("fixture_api.base", None)
        sys.modules.pop("fixture_api", None)
