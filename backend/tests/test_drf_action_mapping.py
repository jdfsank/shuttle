import importlib
import sys

from shuttle.analysis import graph


def test_inherited_action_maps_additional_verbs_to_the_effective_handler(
    tmp_path, monkeypatch, django_runtime
):
    (tmp_path / "mapping_views.py").write_text(
        "from http import HTTPMethod\n"
        "from rest_framework.decorators import action as drf_action\n"
        "action = drf_action\n"
        "from rest_framework.viewsets import GenericViewSet\n"
        "class Base(GenericViewSet):\n"
        "    @action([HTTPMethod.PUT], detail=True)\n"
        "    def password(self, request, pk=None): pass\n"
        "    @password.mapping.delete\n"
        "    def delete_password(self, request, pk=None): pass\n"
        "class Users(Base):\n"
        "    def delete_password(self, request, pk=None): pass\n"
        "    @action(methods=['head'], detail=False)\n"
        "    def report(self, request): pass\n"
        "    @report.mapping.get\n"
        "    def get_report(self, request): pass\n"
        "    @action(methods=[], detail=False)\n"
        "    def hidden(self, request): pass\n"
        "    READ_ACTION = {'detail': False, 'methods': ['get']}\n"
        "    @action(**{**READ_ACTION, 'url_path': 'activity'})\n"
        "    def activity_list(self, request): pass\n"
    )
    (tmp_path / "mapping_urls.py").write_text(
        "from django.urls import include, path\n"
        "from rest_framework.routers import DefaultRouter\n"
        "from mapping_views import Users\n"
        "r = DefaultRouter()\nr.register('users', Users, basename='user')\n"
        "urlpatterns = [path('api/', include(r.urls))]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        from django.urls import resolve

        urls = importlib.import_module("mapping_urls")
        real = resolve("/api/users/7/password/", urls).func
        edges = graph(tmp_path)["edges"]
        handlers = {
            edge["kind"].removeprefix("handles_").lower(): (
                edge["target"],
                edge["line"],
            )
            for edge in edges
            if edge["source"] == "route:/api/users/{}/password/"
            and edge["kind"].startswith("handles_")
        }
        assert real.actions == {"put": "password", "delete": "delete_password"}
        assert handlers == {
            "put": ("handler:mapping_views.py:Base.password", 7),
            "delete": ("handler:mapping_views.py:Users.delete_password", 11),
        }
        assert real.cls.delete_password.__qualname__ == "Users.delete_password"
        report = resolve("/api/users/report/", urls).func
        assert report.actions == {"head": "report", "get": "get_report"}
        assert {
            e["kind"]: e["target"]
            for e in edges
            if e["source"] == "route:/api/users/report/"
            and e["kind"].startswith("handles_")
        } == {
            "handles_GET": "handler:mapping_views.py:Users.get_report",
            "handles_HEAD": "handler:mapping_views.py:Users.report",
        }
        assert all(e["target"] != "route:/api/users/hidden/" for e in edges)
        activity = resolve("/api/users/activity/", urls).func
        assert activity.actions == {"get": "activity_list"}
        assert {
            e["kind"]
            for e in edges
            if e["source"] == "route:/api/users/activity/"
            and e["target"] == "handler:mapping_views.py:Users.activity_list"
        } == {"handles_GET", "handles_HEAD"}
    finally:
        sys.modules.pop("mapping_urls", None)
        sys.modules.pop("mapping_views", None)
