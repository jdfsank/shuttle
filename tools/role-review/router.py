import sys
from pathlib import Path
import django
from django.conf import settings
from shuttle.analysis import graph

root = Path.cwd() / "backend/tests/fixtures/graph"
sys.path.insert(0, str(root))
settings.configure(
    SECRET_KEY="local-only",
    ROOT_URLCONF="backend.django_project.urls",
    ALLOWED_HOSTS=["testserver"],
    INSTALLED_APPS=[
        "django.contrib.auth",
        "django.contrib.contenttypes",
        "rest_framework",
    ],
    DATABASES={"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}},
    MIDDLEWARE=[],
)
django.setup()
from django.test import Client
from django.urls import resolve

g = graph(root)
cl = Client()
print("Graph", len(g["nodes"]), "nodes", len(g["edges"]), "edges")
for path, r in [
    ("/api/v2/users/", "/api/v2/users/"),
    ("/api/v2/users/7/", "/api/v2/users/{}/"),
]:
    edges = [
        (e["kind"].removeprefix("handles_"), e["confidence"], e["target"])
        for e in g["edges"]
        if e["source"] == "route:" + r and e["kind"].startswith("handles_")
    ]
    print(
        path,
        "graph",
        edges,
        "DRF",
        resolve(path).func.actions,
        "Allow",
        cl.options(path).get("Allow"),
    )
    mapped = set(k.upper() for k in resolve(path).func.actions)
    assert {e[0] for e in edges} == mapped
    assert cl.head(path).status_code == 200
    declared = {
        e["kind"][8:].upper()
        for e in g["edges"]
        if e["target"] == "route:" + r and e["kind"].startswith("defines_")
    }
    assert declared == set(cl.options(path).get("Allow").split(", "))
    print("Verified", sorted(declared), "HEAD HTTP 200")
assert (
    cl.get("/api/v2/users/").status_code == 200
    and cl.post("/api/v2/users/", data={}, content_type="application/json").status_code
    == 405
)
print("GET 200, POST 405")

from tempfile import TemporaryDirectory

with TemporaryDirectory() as directory:
    sample = Path(directory)
    sys.path.insert(0, directory)
    (sample / "role_views.py").write_text("""from rest_framework.viewsets import ViewSet
from rest_framework.response import Response
READ_METHODS = ['get', 'head', 'options']
class Root(ViewSet):
    http_method_names = READ_METHODS
    def list(self, request): return Response('root')
    def create(self, request): return Response('created')
class Left(Root): pass
class Right(Root):
    def list(self, request): return Response('right')
class Users(Left, Right): pass
""")
    (sample / "role_urls.py").write_text("""from django.urls import include,path
from rest_framework.routers import DefaultRouter
from role_views import Users
router=DefaultRouter()
router.register('people',Users,basename='person')
urlpatterns=[path('api/',include(router.urls))]
""")
    from django.test import override_settings

    with override_settings(ROOT_URLCONF="role_urls"):
        expected = Client().get("/api/people/")
        post = Client().post("/api/people/", data={}, content_type="application/json")
        assert expected.json() == "right" and post.status_code == 405
        got = [
            (e["kind"], e["target"])
            for e in graph(sample)["edges"]
            if e["source"] == "route:/api/people/" and e["kind"].startswith("handles_")
        ]
        print("DRF inheritance", expected.json(), post.status_code, "graph", got)
        assert set(got) == {
            (k, "handler:role_views.py:Right.list")
            for k in ["handles_GET", "handles_HEAD"]
        }
