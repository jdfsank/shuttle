import pytest


@pytest.fixture(scope="session")
def django_runtime():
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
