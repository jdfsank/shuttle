import ast
from pathlib import Path

from shuttle.django_url_order import apply_url_order


def _declarations(file, source, patterns):
    module = ast.parse(source)
    calls = [
        n
        for n in ast.walk(module)
        if isinstance(n, ast.Call) and getattr(n, "lineno", 0) in patterns
    ]
    calls.sort(key=lambda n: n.lineno)
    result = []
    for call in calls:
        pattern = patterns[call.lineno]
        result.append(
            {
                "file": file,
                "node": call,
                "group": "root",
                "edges": [
                    {
                        "kind": "defines_get",
                        "source": f"route:{pattern}",
                        "target": f"route:{pattern}",
                        "pattern": pattern,
                        "line": call.lineno,
                    },
                    {
                        "kind": "handles_GET",
                        "source": f"route:{pattern}",
                        "target": "handler:x",
                        "pattern": pattern,
                        "line": call.lineno,
                    },
                ],
            }
        )
    return result


def test_static_alias_list_concat_and_append_order_shadow_duplicates():
    file = Path("urls.py")
    source = """
from django.urls import path
first = path('same/', view1)
second = path('same/', view2)
base = [first]
urlpatterns = base + (second,)
"""
    # only the declarations themselves are included, despite arbitrary call nodes in source
    decls = _declarations(file, source, {3: "same/", 4: "same/"})
    apply_url_order({file: ast.parse(source)}, decls)
    assert decls[0]["edges"][0]["django_order"] == 1
    assert decls[1]["edges"][0]["django_order"] == 2
    assert decls[1]["edges"][0]["kind"] == "shadowed_route"
    assert decls[1]["edges"][1]["kind"] == "shadowed_handles_GET"
    assert decls[1]["edges"][1]["http_method"] == "GET"
    assert decls[1]["edges"][1]["reachable"] is False


def test_augmented_assignment_and_append_are_ordered():
    file = Path("urls.py")
    source = """
from django.urls import path
first = path('same/', a)
second = path('same/', b)
urlpatterns = [first]
urlpatterns += [second]
"""
    decls = _declarations(file, source, {3: "same/", 4: "same/"})
    apply_url_order({file: ast.parse(source)}, decls)
    assert [d["edges"][0]["django_order"] for d in decls] == [1, 2]
    assert decls[1]["edges"][0]["kind"] == "shadowed_route"


def test_independent_files_are_not_assumed_comparable():
    a, b = Path("a_urls.py"), Path("b_urls.py")
    da = _declarations(
        a,
        "from django.urls import path\nr = path('same/', a)\nurlpatterns=[r]\n",
        {2: "same/"},
    )
    db = _declarations(
        b,
        "from django.urls import path\nr = path('same/', b)\nurlpatterns=[r]\n",
        {2: "same/"},
    )
    apply_url_order(
        {
            a: ast.parse(
                "from django.urls import path\nr=path('same/', a)\nurlpatterns=[r]"
            ),
            b: ast.parse(
                "from django.urls import path\nr=path('same/', b)\nurlpatterns=[r]"
            ),
        },
        da + db,
    )
    assert db[0]["edges"][0]["kind"] == "possible_defines_get"
    assert db[0]["edges"][0]["confidence"] == "low"


def test_extend_mutator_builds_order():
    file = Path("urls.py")
    source = """
from django.urls import path
one = path('same/', a)
two = path('same/', b)
urlpatterns = [one]
urlpatterns.extend([two])
"""
    decls = _declarations(file, source, {3: "same/", 4: "same/"})
    apply_url_order({file: ast.parse(source)}, decls)
    assert decls[1]["edges"][0]["django_order"] == 2
    assert decls[1]["edges"][0]["kind"] == "shadowed_route"


def test_same_include_node_entries_use_registration_suborder():
    file = Path("urls.py")
    module = ast.parse(
        "from django.urls import path\nurlpatterns = [path('api/', include('router.urls'))]"
    )
    node = next(
        n
        for n in ast.walk(module)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Name)
        and n.func.id == "path"
    )

    def decl(suborder, pattern):
        return {
            "file": file,
            "node": node,
            "group": "root",
            "suborder": suborder,
            "edges": [
                {
                    "kind": "defines_get",
                    "source": "route:x",
                    "target": "route:x",
                    "pattern": pattern,
                },
                {
                    "kind": "handles_GET",
                    "source": "route:x",
                    "target": "handler:x",
                    "pattern": pattern,
                },
            ],
        }

    later = decl((20, 0), "same/")
    first = decl((10, 0), "same/")
    apply_url_order({file: module}, [later, first])
    assert first["edges"][0]["django_order"] == 1
    assert later["edges"][0]["django_order"] == 2
    assert later["edges"][0]["kind"] == "shadowed_route"


def test_urlpatterns_reverse_source_order_and_starred_expansion_choose_runtime_winner(
    tmp_path,
):
    file = tmp_path / "urls.py"
    source = """
from django.urls import path
first = path('same/', read)
second = path('same/', write)
tail = [first]
urlpatterns = [second, *tail]
"""
    decls = _declarations(file, source, {3: "same/", 4: "same/"})
    apply_url_order({file: ast.parse(source)}, decls)
    assert decls[1]["edges"][0]["django_order"] == 1
    assert decls[0]["edges"][0]["django_order"] == 2
    assert decls[0]["edges"][0]["kind"] == "shadowed_route"
    assert decls[0]["edges"][0]["shadowed_by"]["line"] == 4
    assert decls[0]["edges"][0]["django_group"] == "root"
    assert not Path(decls[0]["edges"][0]["shadowed_by"]["path"]).is_absolute()


def test_static_include_expands_child_after_edge_free_parent_include(tmp_path):
    parent = tmp_path / "project" / "urls.py"
    child = tmp_path / "project" / "app" / "urls.py"
    parent_source = "from django.urls import path, include\nurlpatterns = [path('api/', include('app.urls'))]\n"
    child_source = "from django.urls import path\nfirst = path('same/', read)\nsecond = path('same/', write)\nurlpatterns = [first, second]\n"
    parent_module, child_module = ast.parse(parent_source), ast.parse(child_source)
    mount = next(
        n
        for n in ast.walk(parent_module)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Name)
        and n.func.id == "path"
    )
    child_decls = _declarations(child, child_source, {2: "api/same/", 3: "api/same/"})
    mount_decl = {"file": parent, "node": mount, "group": "project", "edges": []}
    apply_url_order(
        {parent: parent_module, child: child_module},
        [mount_decl, *child_decls],
        {(parent, mount): child},
    )
    assert (
        child_decls[0]["edges"][0]["django_order"]
        < child_decls[1]["edges"][0]["django_order"]
    )
    assert child_decls[1]["edges"][0]["kind"] == "shadowed_route"


def test_conditional_urlpatterns_do_not_mark_either_duplicate_as_certain(tmp_path):
    file = tmp_path / "urls.py"
    source = """
from django.urls import path
first = path('same/', read)
second = path('same/', write)
if ENABLED:
    urlpatterns = [first]
else:
    urlpatterns = [second]
"""
    decls = _declarations(file, source, {3: "same/", 4: "same/"})
    apply_url_order({file: ast.parse(source)}, decls)
    for decl in decls:
        edge = decl["edges"][0]
        assert edge["kind"] == "possible_defines_get"
        assert edge["confidence"] == "low"


def test_repeated_reference_to_same_path_object_keeps_first_declaration_reachable(
    tmp_path,
):
    file = tmp_path / "urls.py"
    source = """
from django.urls import path
route = path('same/', read)
urlpatterns = [route, route]
"""
    decls = _declarations(file, source, {3: "same/"})
    apply_url_order({file: ast.parse(source)}, decls)
    assert decls[0]["edges"][0]["kind"] == "defines_get"
    assert decls[0]["edges"][0]["django_order"] == 1
