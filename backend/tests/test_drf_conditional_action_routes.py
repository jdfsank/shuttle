import importlib
import inspect
import sys

from shuttle.analysis import graph


def test_same_action_in_runtime_branches_has_low_confidence_handler_evidence(
    tmp_path, monkeypatch, django_runtime
):
    (tmp_path / "conditional_action_views.py").write_text(
        "from django.conf import settings\n"
        "from rest_framework.decorators import action\n"
        "from rest_framework.response import Response\n"
        "from rest_framework.viewsets import ViewSet\n"
        "class SyncUsers(ViewSet):\n"
        "    if settings.DEBUG:\n"
        "        @action(detail=False, methods=['post'])\n"
        "        def sync(self, request): return Response([], status=201)\n"
        "    else:\n"
        "        @action(detail=False, methods=['get'])\n"
        "        def sync(self, request): return Response([], status=202)\n"
    )
    (tmp_path / "conditional_action_urls.py").write_text(
        "from django.urls import include, path\n"
        "from rest_framework.routers import DefaultRouter\n"
        "from conditional_action_views import SyncUsers\n"
        "router = DefaultRouter()\n"
        "router.register('users', SyncUsers, basename='users')\n"
        "urlpatterns = [path('api/', include(router.urls))]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.test import RequestFactory, override_settings
        from django.urls import resolve

        factory = RequestFactory()
        runtime_lines = {}
        for debug, verb, expected_status in (
            (True, "post", 201),
            (False, "get", 202),
        ):
            sys.modules.pop("conditional_action_urls", None)
            sys.modules.pop("conditional_action_views", None)
            with override_settings(DEBUG=debug):
                urls = importlib.import_module("conditional_action_urls")
                callback = resolve("/api/users/sync/", urls).func
                request = getattr(factory, verb)("/api/users/sync/")
                assert callback(request).status_code == expected_status
                source, first_line = inspect.getsourcelines(callback.cls.sync)
                implementation_offset = next(
                    index
                    for index, line in enumerate(source)
                    if line.lstrip().startswith("def sync(")
                )
                runtime_lines[verb] = first_line + implementation_offset
                other_verb = "get" if verb == "post" else "post"
                other_request = getattr(factory, other_verb)("/api/users/sync/")
                assert callback(other_request).status_code == 405

        edges = graph(tmp_path)["edges"]
        route = "route:/api/users/sync/"
        route_definitions = [edge for edge in edges if edge["target"] == route]
        assert {
            (edge["kind"], edge["confidence"])
            for edge in route_definitions
            if edge["kind"].startswith("possible_defines_")
        } >= {
            ("possible_defines_get", "low"),
            ("possible_defines_post", "low"),
            ("possible_defines_head", "low"),
        }

        route_handlers = [edge for edge in edges if edge["source"] == route]
        expected_handlers = {
            ("possible_handles_GET", runtime_lines["get"]),
            ("possible_handles_POST", runtime_lines["post"]),
            ("possible_handles_HEAD", runtime_lines["get"]),
        }
        actual_handlers = {
            (edge["kind"], edge["line"])
            for edge in route_handlers
            if edge["kind"].startswith(("handles_", "possible_handles_"))
        }
        assert actual_handlers == expected_handlers
        assert all(edge["confidence"] == "low" for edge in route_handlers)
        assert all(
            edge["path"] == "conditional_action_views.py" for edge in route_handlers
        )
    finally:
        sys.modules.pop("conditional_action_urls", None)
        sys.modules.pop("conditional_action_views", None)


def test_conditional_head_mapping_keeps_both_runtime_handlers_and_explicit_branches(
    tmp_path, monkeypatch, django_runtime
):
    (tmp_path / "conditional_head_views.py").write_text(
        "from django.conf import settings\n"
        "from rest_framework.decorators import action\n"
        "from rest_framework.response import Response\n"
        "from rest_framework.viewsets import ViewSet\n"
        "class OptionalHead(ViewSet):\n"
        "    @action(detail=False, methods=['get'])\n"
        "    def report(self, request): return Response([], status=200)\n"
        "    if settings.DEBUG:\n"
        "        @report.mapping.head\n"
        "        def report_head(self, request): return Response([], status=201)\n"
        "class BothHeads(ViewSet):\n"
        "    @action(detail=False, methods=['get'])\n"
        "    def report(self, request): return Response([], status=200)\n"
        "    if settings.DEBUG:\n"
        "        @report.mapping.head\n"
        "        def report_head_debug(self, request): return Response([], status=202)\n"
        "    else:\n"
        "        @report.mapping.head\n"
        "        def report_head_release(self, request): return Response([], status=203)\n"
    )
    (tmp_path / "conditional_head_urls.py").write_text(
        "from django.urls import include, path\n"
        "from rest_framework.routers import DefaultRouter\n"
        "from conditional_head_views import OptionalHead, BothHeads\n"
        "router = DefaultRouter()\n"
        "router.register('optional-head', OptionalHead, basename='optional-head')\n"
        "router.register('both-heads', BothHeads, basename='both-heads')\n"
        "urlpatterns = [path('api/', include(router.urls))]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.test import RequestFactory, override_settings
        from django.urls import resolve

        factory = RequestFactory()
        runtime_lines = {}
        for debug, expected_optional, expected_both, method_names in (
            (True, 201, 202, ("report_head", "report_head_debug")),
            (False, 200, 203, ("report", "report_head_release")),
        ):
            sys.modules.pop("conditional_head_urls", None)
            sys.modules.pop("conditional_head_views", None)
            with override_settings(DEBUG=debug):
                urls = importlib.import_module("conditional_head_urls")
                optional_view = resolve("/api/optional-head/report/", urls).func
                both_view = resolve("/api/both-heads/report/", urls).func
                assert (
                    optional_view(factory.get("/api/optional-head/report/")).status_code
                    == 200
                )
                assert (
                    optional_view(
                        factory.head("/api/optional-head/report/")
                    ).status_code
                    == expected_optional
                )
                assert (
                    both_view(factory.get("/api/both-heads/report/")).status_code == 200
                )
                assert (
                    both_view(factory.head("/api/both-heads/report/")).status_code
                    == expected_both
                )
                optional_source, optional_start = inspect.getsourcelines(
                    optional_view.cls
                )
                both_source, both_start = inspect.getsourcelines(both_view.cls)
                for view_name, source, first_line in (
                    ("optional", optional_source, optional_start),
                    ("both", both_source, both_start),
                ):
                    method_index = next(
                        index
                        for index, line in enumerate(source)
                        if line.lstrip().startswith("def report(")
                    )
                    runtime_lines[(view_name, "get")] = first_line + method_index
                for view_name, method_name, source, first_line in (
                    ("optional", method_names[0], optional_source, optional_start),
                    ("both", method_names[1], both_source, both_start),
                ):
                    method_index = next(
                        index
                        for index, line in enumerate(source)
                        if line.lstrip().startswith(f"def {method_name}(")
                    )
                    runtime_lines[(view_name, debug)] = first_line + method_index

        edges = graph(tmp_path)["edges"]
        optional_route = "route:/api/optional-head/report/"
        optional_edges = [edge for edge in edges if edge["source"] == optional_route]
        optional_get = next(
            edge for edge in optional_edges if edge["kind"] == "handles_GET"
        )
        assert optional_get["line"] == runtime_lines[("optional", "get")]
        optional_heads = [
            edge for edge in optional_edges if edge["kind"] == "possible_handles_HEAD"
        ]
        assert {edge["line"] for edge in optional_heads} == {
            runtime_lines[("optional", True)],
            runtime_lines[("optional", False)],
        }
        assert all(edge["confidence"] == "low" for edge in optional_heads)

        both_route = "route:/api/both-heads/report/"
        both_edges = [edge for edge in edges if edge["source"] == both_route]
        both_get = next(edge for edge in both_edges if edge["kind"] == "handles_GET")
        assert both_get["line"] == runtime_lines[("both", "get")]
        both_heads = [
            edge for edge in both_edges if edge["kind"] == "possible_handles_HEAD"
        ]
        assert {edge["line"] for edge in both_heads} == {
            runtime_lines[("both", True)],
            runtime_lines[("both", False)],
        }
        assert all(edge["confidence"] == "low" for edge in both_heads)
        assert all(edge["line"] != both_get["line"] for edge in both_heads)
    finally:
        sys.modules.pop("conditional_head_urls", None)
        sys.modules.pop("conditional_head_views", None)
