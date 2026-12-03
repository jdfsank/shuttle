import ast
import importlib
import sys

from shuttle.analysis import graph
from shuttle.drf import DRFResolver


def write_urls(root, registrations):
    imports = ", ".join(name for name, _ in registrations)
    lines = [
        "from django.urls import include, path",
        "from rest_framework.routers import DefaultRouter",
        f"from http_views import {imports}",
        "router = DefaultRouter()",
    ]
    lines.extend(
        f"router.register('{prefix}', {name}, basename='{prefix}')"
        for name, prefix in registrations
    )
    lines.append("urlpatterns = [path('api/', include(router.urls))]")
    (root / "http_urls.py").write_text("\n".join(lines) + "\n")


def test_inherited_qualified_and_module_http_method_names_match_drf(
    tmp_path, monkeypatch, django_runtime
):
    (tmp_path / "constants.py").write_text("EXTRA_METHODS = ('post',)\n")
    (tmp_path / "http_views.py").write_text(
        "import constants as config\n"
        "from rest_framework.response import Response\n"
        "from rest_framework.viewsets import ViewSet\n"
        "class Base(ViewSet):\n"
        "    http_method_names = ['get', 'head', 'options']\n"
        "    def list(self, request): return Response([])\n"
        "class Users(Base):\n"
        "    http_method_names = Base.http_method_names + [*config.EXTRA_METHODS]\n"
        "    def create(self, request): return Response([], status=201)\n"
        "class FrameworkDefault(ViewSet):\n"
        "    http_method_names = ViewSet.http_method_names + ['post']\n"
        "    def list(self, request): return Response([])\n"
        "    def post(self, request): return Response([], status=202)\n"
    )
    write_urls(tmp_path, [("Users", "users"), ("FrameworkDefault", "framework")])
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.test import RequestFactory
        from django.urls import resolve

        urls = importlib.import_module("http_urls")
        factory = RequestFactory()
        users = resolve("/api/users/", urls).func
        assert users(factory.post("/api/users/")).status_code == 201
        framework = resolve("/api/framework/", urls).func
        assert framework(factory.post("/api/framework/")).status_code == 202

        edges = graph(tmp_path)["edges"]
        users_edges = [edge for edge in edges if edge["source"] == "route:/api/users/"]
        assert any(
            edge["kind"] == "handles_HEAD"
            and edge["target"] == "handler:http_views.py:Base.list"
            for edge in users_edges
        )
        assert any(
            edge["kind"] == "handles_POST"
            and edge["target"] == "handler:http_views.py:Users.create"
            for edge in users_edges
        )
        framework_edges = [
            edge for edge in edges if edge["source"] == "route:/api/framework/"
        ]
        assert any(
            edge["kind"] == "handles_POST"
            and edge["target"] == "handler:http_views.py:FrameworkDefault.post"
            for edge in framework_edges
        )
    finally:
        sys.modules.pop("http_urls", None)
        sys.modules.pop("http_views", None)
        sys.modules.pop("constants", None)


def test_cyclic_http_method_name_constant_remains_unknown(tmp_path):
    file = tmp_path / "views.py"
    source = (
        "from rest_framework.viewsets import ViewSet\n"
        "class Users(ViewSet):\n"
        "    http_method_names = Users.http_method_names + ['post']\n"
        "    def list(self, request): pass\n"
    )
    resolver = DRFResolver(
        tmp_path,
        {file: ast.parse(source)},
        {},
        {file: {"ViewSet": "rest_framework.viewsets.ViewSet"}},
        {},
    )
    mro = resolver._mro((file, "Users"))

    assert resolver._http_methods(mro) is None


def test_action_metadata_class_is_scoped_to_its_route_and_can_be_reenabled(
    tmp_path, monkeypatch, django_runtime
):
    (tmp_path / "http_views.py").write_text(
        "from rest_framework.decorators import action\n"
        "from rest_framework.metadata import SimpleMetadata\n"
        "from rest_framework.response import Response\n"
        "from rest_framework.viewsets import ViewSet\n"
        "class Mixed(ViewSet):\n"
        "    def list(self, request): return Response([])\n"
        "    @action(detail=False, metadata_class=None)\n"
        "    def private_report(self, request): return Response([])\n"
        "class LocalOptions(ViewSet):\n"
        "    @action(detail=False, metadata_class=None)\n"
        "    def custom_report(self, request): return Response([])\n"
        "    def options(self, request, *args, **kwargs):\n"
        "        return Response({'local': True})\n"
        "class Reenabled(ViewSet):\n"
        "    metadata_class = None\n"
        "    @action(detail=False, metadata_class=SimpleMetadata)\n"
        "    def report(self, request): return Response([])\n"
        "class LocallyAllowed(ViewSet):\n"
        "    http_method_names = ['get']\n"
        "    @action(detail=False, http_method_names=['get', 'options'])\n"
        "    def report(self, request): return Response([])\n"
    )
    write_urls(
        tmp_path,
        [
            ("Mixed", "mixed"),
            ("LocalOptions", "local-options"),
            ("Reenabled", "reenabled"),
            ("LocallyAllowed", "local"),
        ],
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.test import RequestFactory
        from django.urls import resolve

        urls = importlib.import_module("http_urls")
        factory = RequestFactory()
        mixed_list = resolve("/api/mixed/", urls).func
        assert mixed_list(factory.options("/api/mixed/")).status_code == 200
        local_options = resolve("/api/local-options/custom_report/", urls).func
        assert (
            local_options(
                factory.options("/api/local-options/custom_report/")
            ).status_code
            == 200
        )
        disabled_options = resolve("/api/mixed/private_report/", urls).func
        assert (
            disabled_options(factory.options("/api/mixed/private_report/")).status_code
            == 405
        )
        reenabled = resolve("/api/reenabled/report/", urls).func
        assert reenabled(factory.options("/api/reenabled/report/")).status_code == 200
        locally_allowed = resolve("/api/local/report/", urls).func
        assert locally_allowed(factory.options("/api/local/report/")).status_code == 200

        edges = graph(tmp_path)["edges"]
        assert any(
            edge["target"] == "route:/api/mixed/" and edge["kind"] == "defines_options"
            for edge in edges
        )
        assert not any(
            edge["target"] == "route:/api/mixed/private_report/"
            and edge["kind"] == "defines_options"
            for edge in edges
        )
        assert any(
            edge["source"] == "route:/api/local-options/custom_report/"
            and edge["kind"] == "handles_OPTIONS"
            and edge["target"] == "handler:http_views.py:LocalOptions.options"
            for edge in edges
        )
        assert any(
            edge["target"] == "route:/api/reenabled/report/"
            and edge["kind"] == "defines_options"
            for edge in edges
        )
        assert any(
            edge["target"] == "route:/api/local/report/"
            and edge["kind"] == "defines_options"
            for edge in edges
        )
    finally:
        sys.modules.pop("http_urls", None)
        sys.modules.pop("http_views", None)
