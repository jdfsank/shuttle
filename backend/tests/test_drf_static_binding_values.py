import importlib
import sys

from shuttle.analysis import graph


def test_static_none_metadata_and_sequential_http_method_bindings(
    tmp_path, monkeypatch, django_runtime
):
    (tmp_path / "metadata_values.py").write_text(
        "DISABLED_METADATA = None\nACTION_METADATA = DISABLED_METADATA\n"
    )
    (tmp_path / "binding_views.py").write_text(
        "from rest_framework.decorators import action\n"
        "from rest_framework.metadata import SimpleMetadata\n"
        "from rest_framework.response import Response\n"
        "from rest_framework.viewsets import ViewSet\n"
        "from metadata_values import ACTION_METADATA, DISABLED_METADATA\n"
        "def choose_metadata(): return SimpleMetadata\n"
        "READ_METHODS = ['get', 'head', 'options']\n"
        "class DisabledMetadata(ViewSet):\n"
        "    metadata_class = DISABLED_METADATA\n"
        "    http_method_names = READ_METHODS\n"
        "    def list(self, request): return Response([])\n"
        "    def create(self, request): return Response([], status=201)\n"
        "class ActionMetadata(ViewSet):\n"
        "    @action(detail=False, metadata_class=ACTION_METADATA)\n"
        "    def report(self, request): return Response([])\n"
        "class UnknownMetadata(ViewSet):\n"
        "    metadata_class = choose_metadata()\n"
        "    def list(self, request): return Response([])\n"
        "class AugmentedMethods(ViewSet):\n"
        "    http_method_names = ['get', 'head', 'options']\n"
        "    http_method_names += ['post']\n"
        "    http_method_names = http_method_names + ['put']\n"
        "    http_method_names.append('patch')\n"
        "    http_method_names.extend(['delete'])\n"
        "    def list(self, request): return Response([])\n"
        "    def create(self, request): return Response([], status=201)\n"
        "    def update(self, request, pk=None): return Response([])\n"
        "    def partial_update(self, request, pk=None): return Response([])\n"
        "    def destroy(self, request, pk=None): return Response([], status=204)\n"
    )
    (tmp_path / "binding_urls.py").write_text(
        "from django.urls import include, path\n"
        "from rest_framework.routers import DefaultRouter\n"
        "from binding_views import ActionMetadata, AugmentedMethods, DisabledMetadata, UnknownMetadata\n"
        "router = DefaultRouter()\n"
        "router.register('disabled', DisabledMetadata, basename='disabled')\n"
        "router.register('action', ActionMetadata, basename='action')\n"
        "router.register('unknown', UnknownMetadata, basename='unknown')\n"
        "router.register('augmented', AugmentedMethods, basename='augmented')\n"
        "urlpatterns = [path('api/', include(router.urls))]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.test import RequestFactory
        from django.urls import resolve

        urls = importlib.import_module("binding_urls")
        factory = RequestFactory()
        collection = resolve("/api/augmented/", urls).func
        detail = resolve("/api/augmented/1/", urls).func
        assert collection.actions == {"get": "list", "post": "create"}
        assert detail.actions == {
            "put": "update",
            "patch": "partial_update",
            "delete": "destroy",
        }
        disabled = resolve("/api/disabled/", urls).func
        assert disabled(factory.options("/api/disabled/")).status_code == 405
        assert disabled(factory.post("/api/disabled/")).status_code == 405
        action_metadata = resolve("/api/action/report/", urls).func
        assert (
            action_metadata(factory.options("/api/action/report/")).status_code == 405
        )
        unknown_metadata = resolve("/api/unknown/", urls).func
        assert unknown_metadata(factory.options("/api/unknown/")).status_code == 200

        edges = graph(tmp_path)["edges"]
        assert {
            edge["kind"] for edge in edges if edge["source"] == "route:/api/disabled/"
        } == {"handles_GET", "handles_HEAD"}
        for route in (
            "route:/api/disabled/",
            "route:/api/action/report/",
            "route:/api/unknown/",
        ):
            assert not any(
                edge["target"] == route and edge["kind"] == "defines_options"
                for edge in edges
            )
        augmented_edges = [
            edge for edge in edges if edge["source"].startswith("route:/api/augmented/")
        ]
        assert {
            edge["kind"]
            for edge in augmented_edges
            if edge["kind"].startswith("handles_")
        } == {
            "handles_GET",
            "handles_HEAD",
            "handles_POST",
            "handles_PUT",
            "handles_PATCH",
            "handles_DELETE",
        }
    finally:
        sys.modules.pop("binding_urls", None)
        sys.modules.pop("binding_views", None)
        sys.modules.pop("metadata_values", None)
