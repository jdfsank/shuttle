"""Run actual route fixtures when their optional framework dependencies exist."""

import sys
from pathlib import Path

import pytest


FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "graph"


def test_fastapi_cross_module_route_invocation():
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    sys.path.insert(0, str(FIXTURE_ROOT))
    try:
        from backend.app.main import app

        response = TestClient(app).get("/api/v1/users/7")
        assert response.status_code == 200
        assert response.json() == {"id": 7}
    finally:
        sys.path.remove(str(FIXTURE_ROOT))


def test_django_nested_include_and_drf_routes_invocation():
    django = pytest.importorskip("django")
    pytest.importorskip("rest_framework")
    from django.conf import settings

    if not settings.configured:
        settings.configure(
            SECRET_KEY="test-only",
            DEBUG=True,
            ROOT_URLCONF="backend.django_project.urls",
            ALLOWED_HOSTS=["testserver"],
            INSTALLED_APPS=[
                "django.contrib.auth",
                "django.contrib.contenttypes",
                "rest_framework",
            ],
            DATABASES={
                "default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}
            },
            MIDDLEWARE=[],
        )
    django.setup()
    from django.test import Client

    sys.path.insert(0, str(FIXTURE_ROOT))
    try:
        client = Client()
        listing = client.get("/api/v2/users/")
        detail = client.get("/api/v2/users/7/")
        health = client.get("/api/health/9/")
        assert listing.status_code == 200 and listing.json() == []
        assert detail.status_code == 200 and detail.json() == {"id": "7"}
        assert health.status_code == 200 and health.json() == {"check_id": 9}
    finally:
        sys.path.remove(str(FIXTURE_ROOT))
