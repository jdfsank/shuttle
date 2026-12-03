import importlib
import sys
from uuid import uuid4

from django.test import Client, override_settings
from django.urls import clear_url_caches
from shuttle.analysis import graph


def project(tmp_path, router_expression, router_setting=""):
    package_name = f"drf_root_case_{uuid4().hex}"
    package = tmp_path / package_name
    package.mkdir()
    (package / "__init__.py").write_text("")
    urls = package / "urls.py"
    urls.write_text(
        "from django.urls import include, path\n"
        "from rest_framework import serializers, viewsets\n"
        "from rest_framework.routers import DefaultRouter, SimpleRouter\n"
        "from rest_framework.response import Response\n"
        "class ItemSerializer(serializers.Serializer): pass\n"
        "class ItemViewSet(viewsets.ModelViewSet):\n"
        "    queryset = []\n"
        "    serializer_class = ItemSerializer\n"
        "    def list(self, request): return Response([])\n"
        f"router = {router_expression}\n"
        f"{router_setting}"
        "router.register('items', ItemViewSet, basename='item')\n"
        "urlpatterns = [\n"
        "    path('api/', include(router.urls)),\n"
        "]\n"
    )
    return package_name, urls


def load_urlconf(package_name):
    importlib.invalidate_caches()
    return importlib.import_module(f"{package_name}.urls")


def test_default_router_api_root_uses_mount_evidence_and_framework_node(
    tmp_path, django_runtime, monkeypatch
):
    package_name, urls = project(tmp_path, "DefaultRouter()")
    monkeypatch.syspath_prepend(str(tmp_path))
    load_urlconf(package_name)
    clear_url_caches()

    with override_settings(ROOT_URLCONF=f"{package_name}.urls"):
        client = Client()
        assert client.get("/api/").status_code == 200
        assert client.head("/api/").status_code == 200
        assert client.options("/api/").status_code == 200

    result = graph(tmp_path / package_name)
    mount_line = next(
        number
        for number, line in enumerate(urls.read_text().splitlines(), 1)
        if "path('api/', include(router.urls))" in line
    )
    root_edges = [
        edge
        for edge in result["edges"]
        if edge["target"] == "route:/api/"
        and edge["kind"] in {"defines_get", "defines_head", "defines_options"}
    ]
    assert {edge["kind"] for edge in root_edges} == {
        "defines_get",
        "defines_head",
        "defines_options",
    }
    assert all(
        edge["path"] == "urls.py" and edge["line"] == mount_line for edge in root_edges
    )
    framework = next(
        node
        for node in result["nodes"]
        if node["id"] == "framework:rest_framework.routers.APIRootView"
    )
    assert framework == {
        "id": "framework:rest_framework.routers.APIRootView",
        "label": "DRF 默认 API 索引 (APIRootView)",
        "kind": "framework",
        "path": "",
        "line": 0,
    }
    served_edge = next(
        edge
        for edge in result["edges"]
        if edge["source"] == "route:/api/" and edge["target"] == framework["id"]
    )
    assert served_edge["kind"] == "served_by_framework"
    assert (served_edge["path"], served_edge["line"]) == ("urls.py", mount_line)


def test_simple_disabled_and_dynamic_routers_do_not_invent_api_roots(
    tmp_path, django_runtime, monkeypatch
):
    cases = [
        ("SimpleRouter()", "", False, 404),
        ("DefaultRouter()", "router.include_root_view = False\n", False, 404),
        (
            "DefaultRouter()",
            (
                "def runtime_root_setting(): return True\n"
                "router.include_root_view = runtime_root_setting()\n"
            ),
            True,
            200,
        ),
    ]
    for expression, router_setting, actual_root, expected_status in cases:
        package_name, _urls = project(tmp_path, expression, router_setting)
        monkeypatch.syspath_prepend(str(tmp_path))
        load_urlconf(package_name)
        clear_url_caches()
        with override_settings(ROOT_URLCONF=f"{package_name}.urls"):
            response = Client().get("/api/")
            assert response.status_code == expected_status
        result = graph(tmp_path / package_name)
        has_root = any(
            edge["target"] == "route:/api/" and edge["kind"] == "defines_get"
            for edge in result["edges"]
        )
        assert has_root is (actual_root and not router_setting)
        clear_url_caches()
        for module_name in (package_name, f"{package_name}.urls"):
            sys.modules.pop(module_name, None)
