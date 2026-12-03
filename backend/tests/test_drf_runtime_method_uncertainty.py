import importlib
import sys

from shuttle.analysis import graph


def test_runtime_method_limits_keep_low_confidence_routes_and_handlers(
    tmp_path, monkeypatch, django_runtime
):
    (tmp_path / "method_views.py").write_text(
        "from rest_framework.decorators import action\n"
        "from rest_framework.response import Response\n"
        "from rest_framework.viewsets import ViewSet\n"
        "def configured_methods(): return ['get', 'head', 'options']\n"
        "class RuntimeNames(ViewSet):\n"
        "    http_method_names = configured_methods()\n"
        "    def list(self, request): return Response([], status=201)\n"
        "    def post(self, request): return Response([], status=202)\n"
        "class KnownDisabled(ViewSet):\n"
        "    http_method_names = ['head', 'options']\n"
        "    def list(self, request): return Response([], status=203)\n"
        "class RuntimeAction(ViewSet):\n"
        "    http_method_names = ['get']\n"
        "    @action(detail=False, http_method_names=configured_methods())\n"
        "    def report(self, request): return Response([], status=204)\n"
        "class KnownAction(ViewSet):\n"
        "    @action(detail=False, http_method_names=['get'])\n"
        "    def report(self, request): return Response([], status=205)\n"
        "class DynamicVerbs(ViewSet):\n"
        "    @action(methods=configured_methods(), detail=False)\n"
        "    def report(self, request): return Response([], status=206)\n"
    )
    (tmp_path / "method_urls.py").write_text(
        "from django.urls import include, path\n"
        "from rest_framework.routers import DefaultRouter\n"
        "from method_views import RuntimeNames, KnownDisabled, RuntimeAction, KnownAction, DynamicVerbs\n"
        "router = DefaultRouter()\n"
        "router.register('runtime', RuntimeNames, basename='runtime')\n"
        "router.register('disabled', KnownDisabled, basename='disabled')\n"
        "router.register('runtime-action', RuntimeAction, basename='runtime-action')\n"
        "router.register('known-action', KnownAction, basename='known-action')\n"
        "router.register('dynamic-verbs', DynamicVerbs, basename='dynamic-verbs')\n"
        "urlpatterns = [path('api/', include(router.urls))]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.test import RequestFactory
        from django.urls import resolve

        urls = importlib.import_module("method_urls")
        factory = RequestFactory()
        runtime = resolve("/api/runtime/", urls).func
        assert runtime(factory.get("/api/runtime/")).status_code == 201
        assert runtime(factory.head("/api/runtime/")).status_code == 201
        disabled = resolve("/api/disabled/", urls).func
        assert disabled(factory.get("/api/disabled/")).status_code == 405
        assert disabled(factory.head("/api/disabled/")).status_code == 203
        runtime_action = resolve("/api/runtime-action/report/", urls).func
        assert (
            runtime_action(factory.options("/api/runtime-action/report/")).status_code
            == 200
        )
        known_action = resolve("/api/known-action/report/", urls).func
        assert (
            known_action(factory.head("/api/known-action/report/")).status_code == 405
        )
        dynamic_verbs = resolve("/api/dynamic-verbs/report/", urls).func
        assert (
            dynamic_verbs(factory.get("/api/dynamic-verbs/report/")).status_code == 206
        )

        edges = graph(tmp_path)["edges"]
        runtime_edges = [
            edge for edge in edges if edge["source"] == "route:/api/runtime/"
        ]
        for relation, target in (
            ("possible_handles_GET", "handler:method_views.py:RuntimeNames.list"),
            ("possible_handles_HEAD", "handler:method_views.py:RuntimeNames.list"),
            ("possible_handles_POST", "handler:method_views.py:RuntimeNames.post"),
        ):
            edge = next(
                edge
                for edge in runtime_edges
                if edge["kind"] == relation and edge["target"] == target
            )
            assert edge["confidence"] == "low"
            assert edge["path"] == "method_views.py"
            assert edge["line"] > 0
        assert any(
            edge["kind"] == "possible_defines_get"
            and edge["target"] == "route:/api/runtime/"
            and edge["confidence"] == "low"
            for edge in edges
        )
        assert not any(
            edge["kind"] in {"handles_GET", "defines_get"}
            and edge["target"] == "route:/api/runtime/"
            for edge in edges
        )
        assert any(
            edge["kind"] == "possible_defines_options"
            and edge["target"] == "route:/api/runtime/"
            and edge["confidence"] == "low"
            for edge in edges
        )
        assert not any(
            edge["kind"] in {"handles_GET", "possible_handles_GET"}
            and edge["source"] == "route:/api/disabled/"
            for edge in edges
        )
        assert not any(
            edge["kind"] in {"defines_get", "possible_defines_get"}
            and edge["target"] == "route:/api/disabled/"
            for edge in edges
        )
        assert any(
            edge["kind"] == "handles_HEAD"
            and edge["source"] == "route:/api/disabled/"
            and edge["target"] == "handler:method_views.py:KnownDisabled.list"
            for edge in edges
        )
        runtime_action_edges = [
            edge
            for edge in edges
            if edge["source"] == "route:/api/runtime-action/report/"
        ]
        assert any(
            edge["kind"] == "possible_handles_GET" for edge in runtime_action_edges
        )
        assert any(
            edge["kind"] == "possible_handles_HEAD" for edge in runtime_action_edges
        )
        assert not any(
            edge["kind"] in {"handles_GET", "handles_HEAD"}
            for edge in runtime_action_edges
        )
        assert any(
            edge["kind"] == "possible_defines_options"
            for edge in edges
            if edge["target"] == "route:/api/runtime-action/report/"
        )
        known_action_edges = [
            edge
            for edge in edges
            if edge["source"] == "route:/api/known-action/report/"
        ]
        assert any(edge["kind"] == "handles_GET" for edge in known_action_edges)
        assert any(
            edge["kind"] == "defines_get"
            and edge["target"] == "route:/api/known-action/report/"
            for edge in edges
        )
        assert not any(
            edge["kind"]
            in {
                "handles_HEAD",
                "defines_options",
                "possible_handles_HEAD",
                "possible_defines_options",
            }
            for edge in known_action_edges
        )
        dynamic_verb_edges = [
            edge
            for edge in edges
            if edge["source"] == "route:/api/dynamic-verbs/report/"
            or edge["target"] == "route:/api/dynamic-verbs/report/"
        ]
        assert any(
            edge["kind"] == "possible_handles_GET" for edge in dynamic_verb_edges
        )
        assert not any(edge["kind"] == "handles_GET" for edge in dynamic_verb_edges)
    finally:
        sys.modules.pop("method_urls", None)
        sys.modules.pop("method_views", None)
