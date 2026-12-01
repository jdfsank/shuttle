from pathlib import Path
import unittest

from shuttle.analysis import graph


FIXTURE = Path(__file__).parent / "fixtures" / "graph"
WORKSPACE = Path(__file__).resolve().parents[2]


class AnalysisGraphTests(unittest.TestCase):
    def test_javascript_import_and_fetch_have_source_evidence(self):
        result = graph(FIXTURE)
        edges = result["edges"]
        app_import = next(
            edge
            for edge in edges
            if edge["path"] == "frontend/App.tsx" and edge["kind"] == "imports"
        )
        self.assertEqual(app_import["target"], "frontend/api.ts")
        self.assertEqual(app_import["confidence"], "high")
        self.assertEqual(app_import["line"], 1)
        self.assertTrue(
            any(
                edge["kind"] == "calls_api" and edge["target"] == "route:/api/users"
                for edge in edges
            )
        )
        uncertain = next(
            edge
            for edge in edges
            if edge["path"] == "frontend/App.tsx"
            and edge["target"] == "route:/tasks/{}"
        )
        self.assertEqual(uncertain["confidence"], "medium")

    def test_python_import_and_framework_routes_have_source_evidence(self):
        result = graph(FIXTURE)
        edges = result["edges"]
        local_import = next(
            edge
            for edge in edges
            if edge["path"] == "backend/main.py"
            and edge["target"] == "backend/service.py"
        )
        self.assertEqual(local_import["confidence"], "high")
        self.assertTrue(
            any(
                edge["target"] == "route:/v1/users" and edge["kind"] == "defines_get"
                for edge in edges
            )
        )
        self.assertTrue(
            any(
                edge["target"] == "route:/health/" and edge["kind"] == "defines_route"
                for edge in edges
            )
        )
        self.assertTrue(
            any(
                edge["target"] == "router:users/" and edge["kind"] == "registers_route"
                for edge in edges
            )
        )

    def test_cross_module_fastapi_and_nested_django_routes_link_to_handlers(self):
        result = graph(FIXTURE)
        edges = result["edges"]
        fastapi_route = next(
            edge
            for edge in edges
            if edge["source"] == "backend/app/api.py"
            and edge["target"] == "route:/api/v1/users/{}"
            and edge["kind"] == "defines_get"
        )
        self.assertEqual(fastapi_route["confidence"], "high")
        fastapi_handler = next(
            edge
            for edge in edges
            if edge["source"] == "route:/api/v1/users/{}"
            and edge["kind"] == "handles_GET"
        )
        self.assertEqual(
            fastapi_handler["target"], "handler:backend/app/api.py:get_user"
        )
        handler_node = next(
            node for node in result["nodes"] if node["id"] == fastapi_handler["target"]
        )
        self.assertEqual(
            (handler_node["path"], handler_node["line"]), ("backend/app/api.py", 7)
        )
        fastapi_source = (FIXTURE / handler_node["path"]).read_text().splitlines()
        self.assertIn("def get_user(", fastapi_source[handler_node["line"] - 1])

        drf_route = next(
            edge
            for edge in edges
            if edge["source"] == "route:/api/v2/users/"
            and edge["kind"] == "handles_GET"
        )
        self.assertEqual(
            drf_route["target"], "handler:backend/django_app/views.py:UserViewSet.list"
        )
        drf_handler = next(
            node for node in result["nodes"] if node["id"] == drf_route["target"]
        )
        self.assertEqual(drf_handler["path"], "backend/django_app/views.py")
        self.assertGreater(drf_handler["line"], 0)
        drf_source = (FIXTURE / drf_handler["path"]).read_text().splitlines()
        self.assertIn("def list(", drf_source[drf_handler["line"] - 1])
        drf_detail = next(
            edge
            for edge in edges
            if edge["source"] == "route:/api/v2/users/{}/"
            and edge["kind"] == "handles_GET"
        )
        self.assertEqual(
            drf_detail["target"],
            "handler:backend/django_app/views.py:UserViewSet.retrieve",
        )
        self.assertTrue(
            any(edge["target"] == "route:/api/health/{}/" for edge in edges)
        )
        frontend_route = next(
            edge
            for edge in edges
            if edge["source"] == "frontend/App.tsx"
            and edge["target"] == "route:/api/v2/users/"
            and edge["kind"] == "calls_api"
        )
        self.assertEqual(frontend_route["line"], 12)
        django_route = next(
            edge
            for edge in edges
            if edge["source"] == "backend/django_app/urls.py"
            and edge["target"] == frontend_route["target"]
            and edge["kind"] == "defines_get"
        )
        self.assertEqual(django_route["line"], 6)

    def test_live_frontend_api_calls_resolve_through_the_api_wrapper(self):
        result = graph(WORKSPACE)
        calls = [
            edge
            for edge in result["edges"]
            if edge["path"] == "web/src/App.tsx" and edge["kind"] == "calls_api"
        ]
        task_calls = [edge for edge in calls if edge["target"] == "route:/api/tasks"]
        self.assertTrue(
            any(
                edge["confidence"] == "high" and edge["line"] > 0 for edge in task_calls
            )
        )
        backend_route = next(
            edge
            for edge in result["edges"]
            if edge["source"] == "backend/shuttle/app.py"
            and edge["target"] == task_calls[0]["target"]
            and edge["kind"] == "defines_get"
        )
        self.assertEqual(backend_route["confidence"], "high")
        wrapper = next(
            edge
            for edge in result["edges"]
            if edge["path"] == "web/src/api.ts" and edge["kind"] == "calls_api"
        )
        self.assertEqual(wrapper["target"], "route:/api{}")
        self.assertEqual(wrapper["confidence"], "medium")

    def test_symlinked_source_is_not_traversed(self):
        with unittest.TestCase().subTest("fixture remains static"):
            result = graph(FIXTURE)
            self.assertTrue(
                all(
                    not Path(FIXTURE / node["path"]).is_symlink()
                    for node in result["nodes"]
                    if node["path"]
                )
            )


if __name__ == "__main__":
    unittest.main()
