from pathlib import Path
import unittest
from tempfile import TemporaryDirectory

from shuttle.analysis import graph


FIXTURE = Path(__file__).parent / "fixtures" / "graph"
WORKSPACE = Path(__file__).resolve().parents[2]


class AnalysisGraphTests(unittest.TestCase):
    def test_qualified_drf_base_resolves_despite_local_class_with_same_name(self):
        for imported, base in [
            ("from rest_framework import viewsets", "viewsets.ModelViewSet"),
            ("import rest_framework.viewsets", "rest_framework.viewsets.ModelViewSet"),
            ("import rest_framework.viewsets as vs", "vs.ModelViewSet"),
        ]:
            with self.subTest(base=base), TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "views.py").write_text(
                    f"{imported}\nclass ModelViewSet({base}):\n"
                    "    http_method_names = ['get']\n"
                    "    def list(self, request): pass\n"
                    "class Users(ModelViewSet): pass\n"
                )
                (root / "urls.py").write_text(
                    "from django.urls import path, include\n"
                    "from rest_framework.routers import DefaultRouter\n"
                    "from views import Users\nrouter = DefaultRouter()\n"
                    "router.register('users', Users, basename='user')\n"
                    "urlpatterns = [path('api/', include(router.urls))]\n"
                )
                edges = graph(root)["edges"]
                methods = [
                    (edge["kind"], edge["target"], edge["line"])
                    for edge in edges
                    if edge["source"] == "route:/api/users/"
                ]
                self.assertEqual(methods, [
                    ("handles_GET", "handler:views.py:ModelViewSet.list", 4)
                ])

    def test_drf_router_emits_actions_from_viewset_methods_and_restrictions(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "views.py").write_text(
                "from rest_framework.viewsets import ViewSet, ModelViewSet\n"
                "class ReadOnlyUsers(ViewSet):\n"
                "    http_method_names = ['get', 'head', 'options']\n"
                "    def list(self, request): pass\n"
                "    def retrieve(self, request, pk=None): pass\n"
                "class InheritedUsers(ReadOnlyUsers):\n"
                "    pass\n"
                "class FullUsers(ModelViewSet):\n"
                "    pass\n"
            )
            (root / "urls.py").write_text(
                "from django.urls import include, path\n"
                "from rest_framework.routers import DefaultRouter\n"
                "from .views import ReadOnlyUsers, InheritedUsers, FullUsers\n"
                "router = DefaultRouter()\n"
                "router.register('read-only', ReadOnlyUsers)\n"
                "router.register('inherited', InheritedUsers)\n"
                "router.register('full', FullUsers)\n"
                "urlpatterns = [path('api/', include(router.urls))]\n"
            )

            result = graph(root)
            edges = result["edges"]
            read_only_methods = {
                edge["kind"]
                for edge in edges
                if edge["source"] == "route:/api/read-only/"
            }
            self.assertIn("handles_GET", read_only_methods)
            self.assertNotIn("handles_POST", read_only_methods)
            self.assertNotIn("handles_PUT", read_only_methods)

            inherited_handler = next(
                edge
                for edge in edges
                if edge["source"] == "route:/api/inherited/"
                and edge["kind"] == "handles_GET"
            )
            self.assertEqual(
                inherited_handler["target"], "handler:views.py:ReadOnlyUsers.list"
            )
            self.assertEqual(inherited_handler["confidence"], "high")
            self.assertEqual((inherited_handler["path"], inherited_handler["line"]), ("views.py", 4))

            full_methods = {
                edge["kind"]
                for edge in edges
                if edge["target"] == "route:/api/full/"
                and edge["kind"].startswith("defines_")
            }
            self.assertEqual(
                full_methods,
                {"defines_get", "defines_post", "defines_head", "defines_options"},
            )

    def test_drf_aliases_mixins_and_action_decorators_resolve_without_false_crud(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "constants.py").write_text(
                "READ_METHODS = ['get', 'head', 'options', 'trace']\n"
                "ACTION_METHODS = ['post']\n"
                "ACTION_DETAIL = True\n"
                "ACTION_PATH = 'publish'\n"
            )
            (root / "views.py").write_text(
                "from rest_framework.viewsets import GenericViewSet, ModelViewSet as BaseModelViewSet\n"
                "from rest_framework.viewsets import ViewSet\n"
                "from rest_framework.mixins import ListModelMixin, CreateModelMixin\n"
                "from rest_framework.decorators import action as drf_action\n"
                "from imaginary.views import ModelViewSet as FakeModelViewSet\n"
                "from .constants import READ_METHODS, ACTION_METHODS, ACTION_DETAIL, ACTION_PATH\n"
                "class ModelViewSet(ViewSet):\n"
                "    def list(self, request): pass\n"
                "class LocalUsers(ModelViewSet):\n"
                "    def create(self, request): pass\n"
                "class AliasedFullUsers(BaseModelViewSet):\n"
                "    pass\n"
                "class ListOnly(ListModelMixin, GenericViewSet):\n"
                "    pass\n"
                "class OnlyGet(GenericViewSet):\n"
                "    http_method_names = ['get']\n"
                "    def list(self, request): pass\n"
                "class CreateRestricted(CreateModelMixin, OnlyGet):\n"
                "    pass\n"
                "class ConstantRestricted(ViewSet):\n"
                "    http_method_names = READ_METHODS\n"
                "    def list(self, request): pass\n"
                "    def create(self, request): pass\n"
                "class DynamicRestricted(ViewSet):\n"
                "    http_method_names = choose_methods()\n"
                "    def list(self, request): pass\n"
                "    def create(self, request): pass\n"
                "class RootUsers(ViewSet):\n"
                "    def list(self, request): pass\n"
                "class LeftUsers(RootUsers):\n"
                "    pass\n"
                "class RightUsers(RootUsers):\n"
                "    def list(self, request): pass\n"
                "class MergedUsers(LeftUsers, RightUsers):\n"
                "    pass\n"
                "class MaskedUsers(RootUsers):\n"
                "    list = None\n"
                "class LocalWithList(ViewSet):\n"
                "    def list(self, request): pass\n"
                "class MixinFirstUsers(ListModelMixin, LocalWithList, GenericViewSet):\n"
                "    pass\n"
                "class UnknownUsers(FakeModelViewSet):\n"
                "    pass\n"
                "class CustomActions(GenericViewSet):\n"
                "    @drf_action(methods=ACTION_METHODS, detail=ACTION_DETAIL, url_path=ACTION_PATH)\n"
                "    def publish(self, request, pk=None): pass\n"
                "    @drf_action(detail=False)\n"
                "    def recent_items(self, request): pass\n"
                "    @action(methods=['delete'], detail=False)\n"
                "    def suspicious(self, request): pass\n"
            )
            (root / "urls.py").write_text(
                "from django.urls import include, path\n"
                "from rest_framework.routers import DefaultRouter\n"
                "from .views import LocalUsers, AliasedFullUsers, ListOnly, CreateRestricted, ConstantRestricted, DynamicRestricted, MergedUsers, MaskedUsers, MixinFirstUsers, UnknownUsers, CustomActions\n"
                "router = DefaultRouter()\n"
                "router.register('local', LocalUsers)\n"
                "router.register('aliased', AliasedFullUsers)\n"
                "router.register('list-only', ListOnly)\n"
                "router.register('restricted', CreateRestricted)\n"
                "router.register('constant', ConstantRestricted)\n"
                "router.register('dynamic', DynamicRestricted)\n"
                "router.register('merged', MergedUsers)\n"
                "router.register('masked', MaskedUsers)\n"
                "router.register('mixin-first', MixinFirstUsers)\n"
                "router.register('unknown', UnknownUsers)\n"
                "router.register('custom', CustomActions)\n"
                "urlpatterns = [path('api/', include(router.urls))]\n"
            )

            edges = graph(root)["edges"]
            local_methods = {
                edge["kind"]
                for edge in edges
                if edge["target"] == "route:/api/local/"
                and edge["kind"].startswith("defines_")
            }
            self.assertEqual(
                local_methods,
                {"defines_get", "defines_post", "defines_head", "defines_options"},
            )

            aliased_methods = {
                edge["kind"]
                for edge in edges
                if edge["target"] == "route:/api/aliased/"
                and edge["kind"].startswith("defines_")
            }
            self.assertEqual(
                aliased_methods,
                {"defines_get", "defines_post", "defines_head", "defines_options"},
            )

            self.assertTrue(
                any(
                    edge["target"] == "route:/api/list-only/"
                    and edge["kind"] == "defines_get"
                    for edge in edges
                )
            )
            self.assertFalse(
                any(
                    edge["target"] == "route:/api/list-only/"
                    and edge["kind"] == "defines_post"
                    for edge in edges
                )
            )
            self.assertFalse(
                any(
                    edge["target"] == "route:/api/restricted/"
                    and edge["kind"] == "defines_post"
                    for edge in edges
                )
            )
            constant_methods = {
                edge["kind"]
                for edge in edges
                if edge["target"] == "route:/api/constant/"
                and edge["kind"].startswith("defines_")
            }
            self.assertEqual(
                constant_methods,
                {"defines_get", "defines_head", "defines_options"},
            )
            self.assertFalse(
                any(
                    edge["target"] == "route:/api/dynamic/"
                    and edge["kind"].startswith("defines_")
                    for edge in edges
                )
            )
            merged_handler = next(
                edge
                for edge in edges
                if edge["source"] == "route:/api/merged/"
                and edge["kind"] == "handles_GET"
            )
            self.assertEqual(
                merged_handler["target"],
                "handler:views.py:RightUsers.list",
            )
            self.assertFalse(
                any(
                    edge["source"] == "route:/api/masked/"
                    and edge["kind"] == "handles_GET"
                    for edge in edges
                )
            )
            self.assertTrue(
                any(
                    edge["target"] == "route:/api/mixin-first/"
                    and edge["kind"] == "defines_get"
                    for edge in edges
                )
            )
            self.assertFalse(
                any(
                    edge["target"] == "handler:views.py:LocalWithList.list"
                    for edge in edges
                )
            )
            self.assertFalse(
                any(
                    edge["target"] == "route:/api/unknown/"
                    and edge["kind"].startswith("defines_")
                    for edge in edges
                )
            )
            self.assertTrue(
                any(
                    edge["target"] == "route:/api/custom/{}/publish/"
                    and edge["kind"] == "defines_post"
                    for edge in edges
                )
            )
            self.assertFalse(
                any(
                    edge["target"] == "route:/api/custom/{}/publish/"
                    and edge["kind"] == "defines_get"
                    for edge in edges
                )
            )
            self.assertTrue(
                any(
                    edge["target"] == "route:/api/custom/recent_items/"
                    and edge["kind"] == "defines_get"
                    for edge in edges
                )
            )
            self.assertFalse(any("suspicious" in edge["target"] for edge in edges))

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
