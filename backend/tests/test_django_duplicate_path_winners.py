import importlib
import sys

from shuttle.analysis import graph


def test_duplicate_paths_only_expose_the_runtime_winner(
    tmp_path, monkeypatch, django_runtime
):
    (tmp_path / "duplicate_views.py").write_text(
        "from rest_framework.response import Response\n"
        "from rest_framework.viewsets import ViewSet\n"
        "class Users(ViewSet):\n"
        "    def list(self, request): return Response([], status=201)\n"
        "    def create(self, request): return Response([], status=202)\n"
        "    def alternate_list(self, request): return Response([], status=203)\n"
        "post_first_declared = Users.as_view({'post': 'create'})\n"
        "get_first_declared = Users.as_view({'get': 'list'})\n"
        "get_wins = Users.as_view({'get': 'list'})\n"
        "post_second_declared = Users.as_view({'post': 'create'})\n"
        "losing_get = Users.as_view({'get': 'alternate_list'})\n"
        "winning_get = Users.as_view({'get': 'list'})\n"
        "combined = Users.as_view({'get': 'list', 'post': 'create'})\n"
        "other = Users.as_view({'get': 'alternate_list'})\n"
    )
    (tmp_path / "duplicate_urls.py").write_text(
        "from django.urls import path\n"
        "from duplicate_views import (\n"
        "    combined, get_first_declared, get_wins, losing_get, other,\n"
        "    post_first_declared, post_second_declared, winning_get,\n"
        ")\n"
        "urlpatterns = [\n"
        "    path('api/get-wins/', get_first_declared),\n"
        "    path('api/get-wins/', post_first_declared),\n"
        "    path('api/post-wins/', post_second_declared),\n"
        "    path('api/post-wins/', get_wins),\n"
        "    path('api/same-method/', winning_get),\n"
        "    path('api/same-method/', losing_get),\n"
        "    path('api/combined/', combined),\n"
        "    path('api/other/', other),\n"
        "]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.test import Client, override_settings

        importlib.import_module("duplicate_urls")
        with override_settings(ROOT_URLCONF="duplicate_urls"):
            client = Client()
            assert client.get("/api/get-wins/").status_code == 201
            assert client.post("/api/get-wins/").status_code == 405
            assert client.post("/api/post-wins/").status_code == 202
            assert client.get("/api/post-wins/").status_code == 405
            assert client.get("/api/same-method/").status_code == 201
            assert client.get("/api/combined/").status_code == 201
            assert client.post("/api/combined/").status_code == 202
            assert client.get("/api/other/").status_code == 203

        edges = graph(tmp_path)["edges"]

        def handlers(path, method):
            return {
                edge["target"]
                for edge in edges
                if edge["source"] == f"route:{path}"
                and edge["kind"] == f"handles_{method}"
            }

        assert handlers("/api/get-wins/", "GET") == {
            "handler:duplicate_views.py:Users.list"
        }
        assert not handlers("/api/get-wins/", "POST")
        assert handlers("/api/post-wins/", "POST") == {
            "handler:duplicate_views.py:Users.create"
        }
        assert not handlers("/api/post-wins/", "GET")
        assert handlers("/api/same-method/", "GET") == {
            "handler:duplicate_views.py:Users.list"
        }
        assert handlers("/api/combined/", "GET") == {
            "handler:duplicate_views.py:Users.list"
        }
        assert handlers("/api/combined/", "POST") == {
            "handler:duplicate_views.py:Users.create"
        }
        assert handlers("/api/other/", "GET") == {
            "handler:duplicate_views.py:Users.alternate_list"
        }
    finally:
        sys.modules.pop("duplicate_urls", None)
        sys.modules.pop("duplicate_views", None)
