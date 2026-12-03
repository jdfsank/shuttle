import importlib
import sys

from shuttle.analysis import graph


def test_conditional_class_attributes_match_runtime_and_use_possible_edges(
    tmp_path, monkeypatch, django_runtime
):
    (tmp_path / "conditional_views.py").write_text(
        "from django.conf import settings\n"
        "from rest_framework.response import Response\n"
        "from rest_framework.viewsets import ViewSet\n"
        "class ConditionalUsers(ViewSet):\n"
        "    if settings.DEBUG:\n"
        "        http_method_names = ['get', 'head', 'options']\n"
        "    def list(self, request): return Response([])\n"
        "    def create(self, request): return Response([], status=201)\n"
        "class ConditionalMetadata(ViewSet):\n"
        "    if settings.DEBUG:\n"
        "        metadata_class = None\n"
        "    def list(self, request): return Response([])\n"
        "class AlwaysReadOnly(ViewSet):\n"
        "    if True:\n"
        "        http_method_names = ['get', 'head', 'options']\n"
        "    def list(self, request): return Response([])\n"
        "    def create(self, request): return Response([], status=201)\n"
        "class DefaultMethods(ViewSet):\n"
        "    if False:\n"
        "        http_method_names = ['get', 'head', 'options']\n"
        "    def list(self, request): return Response([])\n"
        "    def create(self, request): return Response([], status=201)\n"
    )
    (tmp_path / "conditional_urls.py").write_text(
        "from django.urls import include, path\n"
        "from rest_framework.routers import DefaultRouter\n"
        "from conditional_views import ConditionalMetadata, ConditionalUsers, AlwaysReadOnly, DefaultMethods\n"
        "router = DefaultRouter()\n"
        "router.register('conditional-users', ConditionalUsers, basename='conditional-user')\n"
        "router.register('conditional-metadata', ConditionalMetadata, basename='conditional-metadata')\n"
        "router.register('always-read-only', AlwaysReadOnly, basename='always-read-only')\n"
        "router.register('default-methods', DefaultMethods, basename='default-methods')\n"
        "urlpatterns = [path('api/', include(router.urls))]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))

    from django.test import RequestFactory, override_settings
    from django.urls import resolve

    factory = RequestFactory()
    for debug, post_status, options_status in ((True, 405, 405), (False, 201, 200)):
        sys.modules.pop("conditional_urls", None)
        sys.modules.pop("conditional_views", None)
        with override_settings(DEBUG=debug):
            urls = importlib.import_module("conditional_urls")
            users = resolve("/api/conditional-users/", urls).func
            metadata = resolve("/api/conditional-metadata/", urls).func
            assert (
                users(factory.post("/api/conditional-users/")).status_code
                == post_status
            )
            assert (
                metadata(factory.options("/api/conditional-metadata/")).status_code
                == options_status
            )

    resolver_result = graph(tmp_path)
    edges = resolver_result["edges"]
    users_route = "route:/api/conditional-users/"
    assert any(
        edge["target"] == users_route
        and edge["kind"] == "possible_defines_post"
        and edge["confidence"] == "low"
        for edge in edges
    )
    assert any(
        edge["source"] == users_route
        and edge["kind"] == "possible_handles_POST"
        and edge["confidence"] == "low"
        for edge in edges
    )
    metadata_route = "route:/api/conditional-metadata/"
    assert any(
        edge["target"] == metadata_route
        and edge["kind"] == "possible_defines_options"
        and edge["confidence"] == "low"
        for edge in edges
    )

    always_read_only = "route:/api/always-read-only/"
    assert any(
        edge["target"] == always_read_only and edge["kind"] == "defines_get"
        for edge in edges
    )
    assert not any(
        edge["target"] == always_read_only
        and edge["kind"] in {"defines_post", "possible_defines_post"}
        for edge in edges
    )
    default_methods = "route:/api/default-methods/"
    assert any(
        edge["target"] == default_methods and edge["kind"] == "defines_post"
        for edge in edges
    )
    assert not any(
        edge["target"] == default_methods and edge["kind"] == "possible_defines_post"
        for edge in edges
    )

    sys.modules.pop("conditional_urls", None)
    sys.modules.pop("conditional_views", None)
