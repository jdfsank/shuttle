import importlib
import sys

from shuttle.analysis import graph


def test_simple_and_default_router_paths_match_django_resolver(
    tmp_path, monkeypatch, django_runtime
):
    (tmp_path / "router_views.py").write_text(
        "from rest_framework.viewsets import ViewSet\n"
        "class Users(ViewSet):\n"
        "    def list(self, request): return []\n"
    )
    (tmp_path / "router_urls.py").write_text(
        "from django.urls import include, path\n"
        "from rest_framework import routers as drf_routers\n"
        "from rest_framework.routers import DefaultRouter as FlatRouter\n"
        "from router_views import Users\n"
        "slash_router = drf_routers.SimpleRouter()\n"
        "slash_router.register(prefix='simple-users', viewset=Users, basename='simple-user')\n"
        "flat_router = FlatRouter(trailing_slash=False)\n"
        "flat_router.register(prefix='flat-users', viewset=Users, basename='flat-user')\n"
        "def choose_trailing_slash(): return False\n"
        "dynamic_router = FlatRouter(trailing_slash=choose_trailing_slash())\n"
        "dynamic_router.register(prefix='dynamic-users', viewset=Users, basename='dynamic-user')\n"
        "urlpatterns = [\n"
        "    path('api/', include(slash_router.urls)),\n"
        "    path('api/', include(flat_router.urls)),\n"
        "    path('api/', include(dynamic_router.urls)),\n"
        "]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.urls import resolve

        urls = importlib.import_module("router_urls")
        assert resolve("/api/simple-users/", urls).url_name == "simple-user-list"
        assert resolve("/api/flat-users", urls).url_name == "flat-user-list"
        assert resolve("/api/dynamic-users", urls).url_name == "dynamic-user-list"

        edges = graph(tmp_path)["edges"]
        assert any(
            edge["source"] == "route:/api/simple-users/"
            and edge["kind"] == "handles_GET"
            and edge["target"] == "handler:router_views.py:Users.list"
            for edge in edges
        )
        assert any(
            edge["source"] == "route:/api/flat-users"
            and edge["kind"] == "handles_GET"
            and edge["target"] == "handler:router_views.py:Users.list"
            for edge in edges
        )
        assert not any(
            edge["target"] == "route:/api/dynamic-users/"
            and edge["kind"] == "defines_get"
            for edge in edges
        )
    finally:
        sys.modules.pop("router_urls", None)
        sys.modules.pop("router_views", None)


def test_action_regex_route_matches_react_template_without_querystring(
    tmp_path, monkeypatch, django_runtime
):
    (tmp_path / "regex_views.py").write_text(
        "from rest_framework.decorators import action\n"
        "from rest_framework.viewsets import GenericViewSet\n"
        "class RegexUsers(GenericViewSet):\n"
        "    @action(detail=False, url_path=r'by-name/(?P<username>[^/.]+)')\n"
        "    def by_name(self, request, username=None): return []\n"
        "    @action(detail=False, url_path=r'by-region/(?P<region>(?:north|south)-[0-9]+)')\n"
        "    def by_region(self, request, region=None): return []\n"
        "class ConverterUsers(GenericViewSet):\n"
        "    @action(detail=False, url_path='by-id/<uuid:identifier>')\n"
        "    def by_id(self, request, identifier=None): return []\n"
    )
    (tmp_path / "regex_urls.py").write_text(
        "from django.urls import include, path\n"
        "from rest_framework.routers import DefaultRouter\n"
        "from regex_views import RegexUsers, ConverterUsers\n"
        "regex_router = DefaultRouter()\n"
        "regex_router.register('users', RegexUsers, basename='regex-user')\n"
        "converter_router = DefaultRouter(use_regex_path=False)\n"
        "converter_router.register('users', ConverterUsers, basename='converter-user')\n"
        "urlpatterns = [path('api/', include(regex_router.urls)), path('api/', include(converter_router.urls))]\n"
    )
    (tmp_path / "frontend.tsx").write_text(
        "export function findByName(username: string) {\n"
        "  return fetch(`/api/users/by-name/${username}/?active=1`);\n"
        "}\n"
        "export function findById(identifier: string) {\n"
        "  return fetch(`/api/users/by-id/${identifier}/?active=1`);\n"
        "}\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.urls import resolve

        urls = importlib.import_module("regex_urls")
        actual = resolve("/api/users/by-name/alice/", urls)
        assert actual.func.actions == {"get": "by_name"}
        actual_converter = resolve(
            "/api/users/by-id/00000000-0000-0000-0000-000000000000/", urls
        )
        assert actual_converter.func.actions == {"get": "by_id"}

        result = graph(tmp_path)
        route_id = "route:/api/users/by-name/{}/"
        route_node = next(node for node in result["nodes"] if node["id"] == route_id)
        assert route_node["label"] == "/api/users/by-name/{}/"
        assert any(
            edge["path"] == "frontend.tsx"
            and edge["line"] == 2
            and edge["kind"] == "calls_api"
            and edge["target"] == route_id
            for edge in result["edges"]
        )
        assert any(
            edge["target"] == route_id and edge["kind"] == "defines_get"
            for edge in result["edges"]
        )
        assert any(
            edge["source"] == route_id
            and edge["kind"] == "handles_GET"
            and edge["target"] == "handler:regex_views.py:RegexUsers.by_name"
            for edge in result["edges"]
        )
        converter_route_id = "route:/api/users/by-id/{}/"
        assert any(
            edge["kind"] == "calls_api"
            and edge["target"] == converter_route_id
            and edge["path"] == "frontend.tsx"
            and edge["line"] == 5
            for edge in result["edges"]
        )
        assert any(
            edge["target"] == converter_route_id and edge["kind"] == "defines_get"
            for edge in result["edges"]
        )
        assert any(
            edge["source"] == converter_route_id
            and edge["kind"] == "handles_GET"
            and edge["target"] == "handler:regex_views.py:ConverterUsers.by_id"
            for edge in result["edges"]
        )
        assert (
            resolve("/api/users/by-region/north-7/", urls).func.actions["get"]
            == "by_region"
        )
        assert any(
            edge["source"] == "route:/api/users/by-region/{}/"
            and edge["target"] == "handler:regex_views.py:RegexUsers.by_region"
            for edge in result["edges"]
        )
        assert not any("active=1" in node["id"] for node in result["nodes"])
    finally:
        sys.modules.pop("regex_urls", None)
        sys.modules.pop("regex_views", None)


def test_include_router_urls_alias_and_imported_urlconf_keep_mount_prefix(
    tmp_path, monkeypatch, django_runtime
):
    (tmp_path / "include_views.py").write_text(
        "from rest_framework.viewsets import ViewSet\n"
        "class Users(ViewSet):\n"
        "    def list(self, request): return []\n"
    )
    (tmp_path / "child_urls.py").write_text(
        "from rest_framework.routers import SimpleRouter\n"
        "from include_views import Users\n"
        "r = SimpleRouter()\n"
        "r.register('accounts', Users, basename='accounts')\n"
        "patterns = r.urls\n"
        "urlpatterns = patterns\n"
    )
    (tmp_path / "include_urls.py").write_text(
        "from django.urls import include, path\n"
        "from child_urls import urlpatterns as child_patterns\n"
        "urlpatterns = [\n"
        " path('v2/', include(child_patterns)),\n"
        "]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.urls import resolve

        urls = importlib.import_module("include_urls")
        assert resolve("/v2/accounts/", urls).url_name == "accounts-list"
        result = graph(tmp_path)
        assert any(
            edge["target"] == "route:/v2/accounts/"
            and edge["kind"] == "defines_get"
            and edge["path"] == "child_urls.py"
            for edge in result["edges"]
        )
        assert not any(edge["target"] == "route:/accounts/" for edge in result["edges"])
        include_edges = [
            edge for edge in result["edges"]
            if edge["kind"] == "includes_django" and edge["path"] == "include_urls.py"
        ]
        assert {(edge["line"], edge["target"]) for edge in include_edges} == {
            (4, "child_urls.py")
        }
    finally:
        for module in ("include_urls", "child_urls", "include_views"):
            sys.modules.pop(module, None)


def test_include_router_urls_local_alias_and_namespaced_tuple(tmp_path, monkeypatch, django_runtime):
    (tmp_path / "alias_urls.py").write_text(
        "from django.urls import include, path\n"
        "from rest_framework.routers import SimpleRouter\n"
        "from include_views import Users\n"
        "r = SimpleRouter()\n"
        "r.register('accounts', Users, basename='accounts')\n"
        "patterns = r.urls\n"
        "urlpatterns = [path('v2/', include((patterns, 'accounts'), namespace='v2'))]\n"
    )
    (tmp_path / "include_views.py").write_text(
        "from rest_framework.viewsets import ViewSet\n"
        "class Users(ViewSet):\n"
        "    def list(self, request): return []\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.urls import resolve

        urls = importlib.import_module("alias_urls")
        assert resolve("/v2/accounts/", urls).url_name == "accounts-list"
        edges = graph(tmp_path)["edges"]
        assert any(edge["target"] == "route:/v2/accounts/" and edge["kind"] == "defines_get" for edge in edges)
        assert not any(edge["target"] == "route:/accounts/" for edge in edges)
    finally:
        for module in ("alias_urls", "include_views"):
            sys.modules.pop(module, None)


def test_include_imported_module_object_preserves_mount_context(tmp_path, monkeypatch, django_runtime):
    package = tmp_path / "module_case"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "views.py").write_text(
        "from rest_framework.viewsets import ViewSet\n"
        "class Users(ViewSet):\n"
        "    def list(self, request): return []\n"
    )
    (package / "child_urls.py").write_text(
        "from rest_framework.routers import SimpleRouter\n"
        "from .views import Users\n"
        "r = SimpleRouter()\n"
        "r.register('accounts', Users, basename='accounts')\n"
        "urlpatterns = r.urls\n"
    )
    (package / "root_urls.py").write_text(
        "from django.urls import include, path\n"
        "import module_case.child_urls as child_urls\n"
        "urlpatterns = [path('v3/', include(child_urls))]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.urls import resolve

        urls = importlib.import_module("module_case.root_urls")
        assert resolve("/v3/accounts/", urls).url_name == "accounts-list"
        result = graph(tmp_path)
        assert any(
            edge["target"] == "route:/v3/accounts/"
            and edge["kind"] == "defines_get"
            and edge["path"] == "module_case/child_urls.py"
            for edge in result["edges"]
        )
        assert not any(edge["target"] == "route:/accounts/" for edge in result["edges"])
    finally:
        for module in ("module_case.root_urls", "module_case.child_urls", "module_case.views", "module_case"):
            sys.modules.pop(module, None)
