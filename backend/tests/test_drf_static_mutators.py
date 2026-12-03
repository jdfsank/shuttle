import ast
from pathlib import Path

from shuttle.analysis import graph
from shuttle.drf import DRFResolver


def resolver_for(source: str, tmp_path: Path) -> tuple[DRFResolver, Path]:
    file = tmp_path / "views.py"
    file.write_text(source)
    tree = ast.parse(source)
    resolver = DRFResolver(
        tmp_path,
        {file: tree},
        {},
        {file: {"ViewSet": "rest_framework.viewsets.ViewSet"}},
        {},
    )
    return resolver, file


def methods_for(resolver: DRFResolver, file: Path, name: str) -> set[str] | None:
    mro = resolver._mro((file, name))
    return resolver._http_methods(mro) if mro else None


def test_remove_preserves_duplicate_semantics_and_applies_static_mutators(tmp_path):
    resolver, file = resolver_for(
        "from rest_framework.viewsets import ViewSet\n"
        "class Removed(ViewSet):\n"
        "    http_method_names = ['get', 'head', 'options']\n"
        "    http_method_names.remove('head')\n"
        "class Duplicate(ViewSet):\n"
        "    http_method_names = ['get', 'head', 'options', 'head']\n"
        "    http_method_names.remove('head')\n"
        "class Edited(ViewSet):\n"
        "    methods = ['get', 'head', 'options', 'head']\n"
        "    methods.remove('head')\n"
        "    methods.pop(1)\n"
        "    methods.insert(1, 'post')\n"
        "    methods.append('put')\n"
        "    methods.extend(('patch', 'delete'))\n"
        "    methods[0] = methods[0]\n"
        "    methods[1:2] = ['head']\n"
        "    del methods[-1]\n"
        "    http_method_names = methods[:]\n"
        "class Cleared(ViewSet):\n"
        "    http_method_names = ['get']\n"
        "    http_method_names.clear()\n",
        tmp_path,
    )

    assert methods_for(resolver, file, "Removed") == {"get", "options"}
    assert methods_for(resolver, file, "Duplicate") == {"get", "head", "options"}
    assert resolver._scope_constant(file, "Edited", "methods") == [
        "get",
        "head",
        "head",
        "put",
        "patch",
    ]
    assert methods_for(resolver, file, "Edited") == {
        "get",
        "head",
        "put",
        "patch",
    }
    assert methods_for(resolver, file, "Cleared") == set()


def test_shallow_copy_isolated_but_assignment_aliases_share_mutations(tmp_path):
    resolver, file = resolver_for(
        "from rest_framework.viewsets import ViewSet\n"
        "class Base(ViewSet):\n"
        "    http_method_names = ['get', 'head', 'options']\n"
        "    def list(self, request): pass\n"
        "class Copied(Base):\n"
        "    http_method_names = Base.http_method_names.copy()\n"
        "    http_method_names.remove('head')\n"
        "class Aliased(Base):\n"
        "    http_method_names = Base.http_method_names\n"
        "    http_method_names.remove('head')\n",
        tmp_path,
    )

    assert methods_for(resolver, file, "Base") == {"get", "head", "options"}
    assert methods_for(resolver, file, "Copied") == {"get", "options"}
    assert methods_for(resolver, file, "Base") == {"get", "head", "options"}
    assert methods_for(resolver, file, "Aliased") == {"get", "options"}
    assert methods_for(resolver, file, "Base") == {"get", "options"}


def test_unknown_mutation_and_conditional_side_effect_do_not_reuse_old_methods(
    tmp_path,
):
    resolver, file = resolver_for(
        "from rest_framework.viewsets import ViewSet\n"
        "class UnknownMutation(ViewSet):\n"
        "    http_method_names = ['get', 'head']\n"
        "    http_method_names.optimize()\n"
        "class ConditionalMutation(ViewSet):\n"
        "    http_method_names = ['get', 'head']\n"
        "    if choose_methods():\n"
        "        http_method_names.remove('head')\n",
        tmp_path,
    )

    assert methods_for(resolver, file, "UnknownMutation") is None
    assert methods_for(resolver, file, "ConditionalMutation") is None


def test_conditional_subscript_writes_invalidate_the_mutated_list_and_aliases(tmp_path):
    source = (
        "from rest_framework.viewsets import ViewSet\n"
        "class ConditionalSlice(ViewSet):\n"
        "    methods = ['get', 'head', 'options']\n"
        "    alias = methods\n"
        "    if runtime_flag():\n"
        "        alias[1:] = ['options']\n"
        "    http_method_names = methods\n"
        "    def list(self, request): pass\n"
        "    def create(self, request): pass\n"
        "class ConditionalDelete(ViewSet):\n"
        "    methods = ['get', 'head', 'options']\n"
        "    alias = methods\n"
        "    if runtime_flag():\n"
        "        del alias[1]\n"
        "    http_method_names = methods\n"
    )
    resolver, file = resolver_for(source, tmp_path)

    assert methods_for(resolver, file, "ConditionalSlice") is None
    assert methods_for(resolver, file, "ConditionalDelete") is None
    (tmp_path / "urls.py").write_text(
        "from django.urls import include, path\n"
        "from rest_framework.routers import DefaultRouter\n"
        "from views import ConditionalSlice\n"
        "router = DefaultRouter()\n"
        "router.register('conditional', ConditionalSlice)\n"
        "urlpatterns = [path('api/', include(router.urls))]\n"
    )
    edges = graph(tmp_path)["edges"]
    assert not any(
        edge["source"] == "route:/api/conditional/" and edge["kind"] == "handles_HEAD"
        for edge in edges
    )
    assert any(
        edge["source"] == "route:/api/conditional/"
        and edge["kind"] == "possible_handles_HEAD"
        and edge["confidence"] == "low"
        for edge in edges
    )


def test_post_class_assignments_and_mutations_update_cached_class_attributes(tmp_path):
    source = (
        "from rest_framework.viewsets import ViewSet\n"
        "class Base(ViewSet):\n"
        "    http_method_names = ['get', 'head', 'options']\n"
        "class Users(Base):\n"
        "    http_method_names = Base.http_method_names.copy()\n"
        "class Assigned(Base):\n"
        "    def create(self, request): pass\n"
        "Users.http_method_names.remove('head')\n"
        "Assigned.http_method_names = ['get', 'post', 'options']\n"
    )
    resolver, file = resolver_for(source, tmp_path)

    assert methods_for(resolver, file, "Base") == {"get", "head", "options"}
    assert methods_for(resolver, file, "Users") == {"get", "options"}
    assert methods_for(resolver, file, "Base") == {"get", "head", "options"}
    assert methods_for(resolver, file, "Assigned") == {"get", "post", "options"}

    (tmp_path / "urls.py").write_text(
        "from django.urls import include, path\n"
        "from rest_framework.routers import DefaultRouter\n"
        "from views import Users, Assigned\n"
        "router = DefaultRouter()\n"
        "router.register('users', Users)\n"
        "router.register('assigned', Assigned)\n"
        "urlpatterns = [path('api/', include(router.urls))]\n"
    )
    edges = graph(tmp_path)["edges"]
    assert not any(
        edge["source"] == "route:/api/users/" and edge["kind"] == "handles_HEAD"
        for edge in edges
    )
    assert any(
        edge["source"] == "route:/api/assigned/"
        and edge["kind"] == "handles_POST"
        and edge["target"] == "handler:views.py:Assigned.create"
        for edge in edges
    )
