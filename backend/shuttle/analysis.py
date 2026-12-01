"""Static dependency and HTTP route graph extraction for common web projects."""

from __future__ import annotations

import ast
import os
import re
from pathlib import Path
from typing import Any


IGNORED_DIRS = {
    ".git",
    "node_modules",
    "vendor",
    ".venv",
    "venv",
    "dist",
    "build",
    "__pycache__",
}
SOURCE_SUFFIXES = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}
JS_IMPORT = re.compile(
    r"(?:\bimport\s+(?:[^'\"]*?\s+from\s+)?|\bexport\s+[^'\"]*?\s+from\s+|\brequire\s*\(|\bimport\s*\()\s*['\"]([^'\"]+)['\"]"
)
JS_FETCH = re.compile(
    r"\b(?:fetch|api(?:<[^>\n]+>)?|axios\.(?:get|post|put|patch|delete)|useSWR|useQuery)\s*\(\s*(['\"`])([^'\"`]+)\1"
)
JS_API_FUNCTION = re.compile(r"\bfunction\s+api(?:<[^>\n]+>)?\s*\(\s*path\b")
JS_ROUTE = re.compile(
    r"\b(?:app|router)\.(get|post|put|patch|delete|all)\s*\(\s*['\"]([^'\"]+)['\"]",
    re.I,
)
PY_ROUTE = re.compile(
    r"@(?:\w+\.)?(get|post|put|patch|delete|options|head)\s*\(\s*['\"]([^'\"]+)['\"]",
    re.I,
)
MAX_SOURCE_FILES = 8000
MAX_SOURCE_BYTES = 512 * 1024
MAX_TOTAL_SOURCE_BYTES = 24 * 1024 * 1024


def _files(root: Path) -> list[Path]:
    result = []
    for directory, names, filenames in os.walk(root, followlinks=False):
        names.sort()
        names[:] = [
            name
            for name in names
            if name not in IGNORED_DIRS and not (Path(directory) / name).is_symlink()
        ]
        for filename in filenames:
            path = Path(directory) / filename
            if path.suffix.lower() in SOURCE_SUFFIXES and not path.is_symlink():
                result.append(path)
    return sorted(result)[:MAX_SOURCE_FILES]


def _read(path: Path) -> str:
    try:
        if path.stat().st_size > MAX_SOURCE_BYTES:
            return ""
        return path.read_bytes().decode("utf-8")
    except (OSError, UnicodeError):
        return ""


def _node_id(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def _python_target(root: Path, source: Path, module: str, level: int = 0) -> str | None:
    if level:
        package = source.parent
        if source.name != "__init__.py":
            package = source.parent
        for _ in range(max(level - 1, 0)):
            package = package.parent
        parts = [part for part in module.split(".") if part]
        target_base = package.joinpath(*parts)
    else:
        target_base = root.joinpath(*module.split("."))
    candidates = [target_base.with_suffix(".py"), target_base / "__init__.py"]
    for candidate in candidates:
        try:
            candidate.resolve().relative_to(root.resolve())
        except (OSError, ValueError):
            continue
        if candidate.is_file() and not candidate.is_symlink():
            return _node_id(root, candidate)
    return None


def _literal_string(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _path_module(path: str) -> str:
    relative = Path(path).with_suffix("")
    parts = list(relative.parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _join_route(prefix: str, route: str) -> str:
    if not prefix:
        return route
    if not route:
        return prefix
    return f"{prefix.rstrip('/')}/{route.lstrip('/')}"


def graph(root: Path) -> dict[str, Any]:
    """Return nodes and evidence-linked edges for imports and web routes.

    Confidence is ``high`` when a local source target is resolved or a route
    literal is directly present. Package and non-literal targets use ``medium``.
    Every edge includes the source file and one-based line number as evidence.
    """
    root = Path(root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("root must be a directory")
    source_files = _files(root)
    by_suffix: dict[str, Path] = {}
    for path in source_files:
        by_suffix[_node_id(root, path)] = path
    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []
    contents: dict[Path, str] = {}
    total_source_bytes = 0
    for path in source_files:
        content = _read(path)
        byte_count = len(content.encode("utf-8"))
        if total_source_bytes + byte_count > MAX_TOTAL_SOURCE_BYTES:
            content = ""
        else:
            total_source_bytes += byte_count
        contents[path] = content
    python_trees: dict[Path, ast.Module] = {}
    module_paths = {
        _path_module(relative): relative
        for relative in by_suffix
        if relative.endswith(".py")
    }
    aliases: dict[Path, dict[str, tuple[str, str]]] = {}
    router_prefixes: dict[Path, dict[str, str]] = {}
    include_links: list[tuple[Path, Path, str, int, str]] = []
    django_router_prefixes: dict[Path, dict[str, list[str]]] = {}
    django_router_mount_lines: dict[Path, dict[str, list[tuple[str, int]]]] = {}
    api_prefixes: set[str] = set()

    for path in source_files:
        if path.suffix.lower() not in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}:
            continue
        content = contents[path]
        if not JS_API_FUNCTION.search(content):
            continue
        for match in JS_FETCH.finditer(content):
            if match.group(0).lstrip().startswith("fetch") and "${path}" in match.group(
                2
            ):
                api_prefixes.add(match.group(2).split("${path}", 1)[0])
    api_prefix = next(iter(api_prefixes)) if len(api_prefixes) == 1 else ""

    for path in source_files:
        if path.suffix != ".py" or not contents[path]:
            continue
        try:
            tree = ast.parse(contents[path])
        except SyntaxError:
            continue
        python_trees[path] = tree
        local_aliases: dict[str, tuple[str, str]] = {}
        routers: dict[str, str] = {}
        for item in ast.walk(tree):
            if isinstance(item, ast.ImportFrom):
                target = _python_target(root, path, item.module or "", item.level)
                if target:
                    for imported in item.names:
                        local_aliases[imported.asname or imported.name] = (
                            target,
                            imported.name,
                        )
            elif isinstance(item, ast.Import):
                for imported in item.names:
                    target = _python_target(root, path, imported.name)
                    if target:
                        local_aliases[
                            imported.asname or imported.name.split(".")[0]
                        ] = (target, "")
            elif isinstance(item, (ast.Assign, ast.AnnAssign)):
                value = item.value
                targets = (
                    item.targets if isinstance(item, ast.Assign) else [item.target]
                )
                if (
                    isinstance(value, ast.Call)
                    and isinstance(value.func, ast.Name)
                    and value.func.id == "APIRouter"
                ):
                    prefix = ""
                    for keyword in value.keywords:
                        if keyword.arg == "prefix":
                            prefix = _literal_string(keyword.value) or ""
                    for target_node in targets:
                        if isinstance(target_node, ast.Name):
                            routers[target_node.id] = prefix.rstrip("/")
                if isinstance(value, ast.Call) and (
                    value.func.id == "DefaultRouter"
                    if isinstance(value.func, ast.Name)
                    else isinstance(value.func, ast.Attribute)
                    and value.func.attr == "DefaultRouter"
                ):
                    for target_node in targets:
                        if isinstance(target_node, ast.Name):
                            django_router_prefixes.setdefault(path, {}).setdefault(
                                target_node.id, []
                            )
                            django_router_mount_lines.setdefault(path, {}).setdefault(
                                target_node.id, []
                            )
        aliases[path] = local_aliases
        router_prefixes[path] = routers

    # Map module includes to mount prefixes before emitting route nodes. This
    # handles routers imported into a central FastAPI or Django URLconf.
    for path, tree in python_trees.items():
        for item in ast.walk(tree):
            if not isinstance(item, ast.Call):
                continue
            function_name = (
                item.func.attr
                if isinstance(item.func, ast.Attribute)
                else item.func.id
                if isinstance(item.func, ast.Name)
                else ""
            )
            if function_name == "include_router" and item.args:
                router_expression = item.args[0]
                imported = (
                    aliases[path].get(router_expression.id)
                    if isinstance(router_expression, ast.Name)
                    else None
                )
                if isinstance(router_expression, ast.Attribute) and isinstance(
                    router_expression.value, ast.Name
                ):
                    module_alias = aliases[path].get(router_expression.value.id)
                    if module_alias:
                        imported = (module_alias[0], router_expression.attr)
                if imported:
                    prefix = (
                        next(
                            (
                                _literal_string(keyword.value)
                                for keyword in item.keywords
                                if keyword.arg == "prefix"
                            ),
                            "",
                        )
                        or ""
                    )
                    include_links.append(
                        (path, root / imported[0], prefix, item.lineno, "fastapi")
                    )
            if function_name in {"path", "re_path"} and len(item.args) >= 2:
                route_prefix = _literal_string(item.args[0]) or ""
                view = item.args[1]
                if isinstance(view, ast.Call):
                    include_call = (
                        view.func.attr
                        if isinstance(view.func, ast.Attribute)
                        else view.func.id
                        if isinstance(view.func, ast.Name)
                        else ""
                    )
                    if include_call == "include" and view.args:
                        module_name = _literal_string(view.args[0])
                        if module_name:
                            target = _python_target(root, path, module_name)
                            if target:
                                include_links.append(
                                    (
                                        path,
                                        root / target,
                                        route_prefix,
                                        item.lineno,
                                        "django",
                                    )
                                )
                        elif isinstance(view.args[0], ast.Attribute):
                            router_name = (
                                view.args[0].value.id
                                if isinstance(view.args[0].value, ast.Name)
                                else ""
                            )
                            if router_name in django_router_prefixes.get(path, {}):
                                django_router_prefixes[path][router_name].append(
                                    route_prefix
                                )
                                django_router_mount_lines[path][router_name].append(
                                    (route_prefix, item.lineno)
                                )

    mounted = {child for _parent, child, _prefix, _line, _kind in include_links}
    contexts: dict[Path, set[str]] = {
        path: ({""} if path not in mounted else set()) for path in python_trees
    }
    for _ in range(len(python_trees) + 1):
        changed = False
        for parent, child, prefix, _line, _kind in include_links:
            parent_contexts = contexts.get(parent, {""})
            for parent_prefix in parent_contexts:
                combined = _join_route(parent_prefix, prefix)
                child_contexts = contexts.setdefault(child, set())
                if combined not in child_contexts:
                    child_contexts.add(combined)
                    changed = True
        if not changed:
            break

    def source_node(path: Path) -> str:
        relative = _node_id(root, path)
        nodes.setdefault(
            relative,
            {
                "id": relative,
                "label": path.stem,
                "kind": "module",
                "path": relative,
                "line": 1,
            },
        )
        return relative

    def route_node(url: str) -> str:
        url = url.split("?", 1)[0]
        url = "/" + url.lstrip("/")
        canonical_url = re.sub(r"\$\{[^}]*\}|\{[^}]*\}|<[^>]*>", "{}", url)
        node_id = f"route:{canonical_url}"
        nodes.setdefault(
            node_id,
            {"id": node_id, "label": url, "kind": "endpoint", "path": "", "line": 0},
        )
        return node_id

    def add_edge(
        source: str, target: str, kind: str, confidence: str, path: Path, line: int
    ) -> None:
        edges.append(
            {
                "source": source,
                "target": target,
                "kind": kind,
                "confidence": confidence,
                "path": _node_id(root, path),
                "line": line,
            }
        )

    def resolve_handler_path(
        source: Path, expression: ast.AST
    ) -> tuple[Path, str] | None:
        if isinstance(expression, ast.Name):
            imported = aliases.get(source, {}).get(expression.id)
            if imported:
                return root / imported[0], imported[1]
            return source, expression.id
        if isinstance(expression, ast.Attribute) and isinstance(
            expression.value, ast.Name
        ):
            imported = aliases.get(source, {}).get(expression.value.id)
            if imported:
                return root / imported[0], expression.attr
            return source, expression.attr
        return None

    def handler_node(
        source: Path, symbol: str, method: str | None = None
    ) -> tuple[str, Path, int] | None:
        tree = python_trees.get(source)
        if not tree or not symbol:
            return None
        definition: ast.AST | None = None
        if method:
            for item in tree.body:
                if isinstance(item, ast.ClassDef) and item.name == symbol:
                    definition = next(
                        (
                            child
                            for child in item.body
                            if isinstance(
                                child, (ast.FunctionDef, ast.AsyncFunctionDef)
                            )
                            and child.name == method
                        ),
                        item,
                    )
                    break
        else:
            definition = next(
                (
                    item
                    for item in tree.body
                    if isinstance(
                        item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
                    )
                    and item.name == symbol
                ),
                None,
            )
        if not definition:
            return None
        line = definition.lineno
        suffix = (
            f".{method}"
            if method
            and isinstance(definition, (ast.FunctionDef, ast.AsyncFunctionDef))
            else ""
        )
        node_id = f"handler:{_node_id(root, source)}:{symbol}{suffix}"
        nodes.setdefault(
            node_id,
            {
                "id": node_id,
                "label": f"{symbol}{suffix}",
                "kind": "handler",
                "path": _node_id(root, source),
                "line": line,
            },
        )
        return node_id, source, line

    def connect_handler(
        route_id: str,
        source: Path,
        expression: ast.AST,
        method: str,
        evidence_path: Path,
        evidence_line: int,
    ) -> None:
        resolved = resolve_handler_path(source, expression)
        if not resolved:
            return
        target_file, symbol = resolved
        handler = handler_node(target_file, symbol)
        if not handler:
            node_id = f"handler:{_node_id(root, target_file)}:{symbol}"
            nodes.setdefault(
                node_id,
                {
                    "id": node_id,
                    "label": symbol,
                    "kind": "handler",
                    "path": _node_id(root, target_file),
                    "line": 0,
                },
            )
            add_edge(
                route_id,
                node_id,
                f"handles_{method}",
                "medium",
                evidence_path,
                evidence_line,
            )
            return
        add_edge(
            route_id,
            handler[0],
            f"handles_{method}",
            "high",
            evidence_path,
            evidence_line,
        )

    for path in source_files:
        content = contents[path]
        if not content:
            continue
        src_id = source_node(path)
        lines = content.splitlines()
        if path.suffix == ".py":
            tree = python_trees.get(path)
            if tree:
                for item in ast.walk(tree):
                    if isinstance(item, ast.Import):
                        for alias in item.names:
                            target = _python_target(root, path, alias.name)
                            module = alias.name
                            target_id = target or f"external:{module}"
                            if target is None:
                                nodes.setdefault(
                                    target_id,
                                    {
                                        "id": target_id,
                                        "label": module,
                                        "kind": "external",
                                        "path": "",
                                        "line": 0,
                                    },
                                )
                            add_edge(
                                src_id,
                                target_id,
                                "imports",
                                "high" if target else "medium",
                                path,
                                item.lineno,
                            )
                    elif isinstance(item, ast.ImportFrom):
                        module, level = item.module or "", item.level
                        target = _python_target(root, path, module, level)
                        label = ("." * level) + module
                        target_id = target or f"external:{label}"
                        if target is None:
                            nodes.setdefault(
                                target_id,
                                {
                                    "id": target_id,
                                    "label": label,
                                    "kind": "external",
                                    "path": "",
                                    "line": 0,
                                },
                            )
                        add_edge(
                            src_id,
                            target_id,
                            "imports",
                            "high" if target else "medium",
                            path,
                            item.lineno,
                        )

                route_contexts = sorted(contexts.get(path, {""})) or [""]
                local_routers = router_prefixes.get(path, {})
                for item in ast.walk(tree):
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        for decorator in item.decorator_list:
                            if not isinstance(decorator, ast.Call) or not isinstance(
                                decorator.func, ast.Attribute
                            ):
                                continue
                            method = decorator.func.attr.upper()
                            router_name = (
                                decorator.func.value.id
                                if isinstance(decorator.func.value, ast.Name)
                                else ""
                            )
                            if method.lower() not in {
                                "get",
                                "post",
                                "put",
                                "patch",
                                "delete",
                                "options",
                                "head",
                            }:
                                continue
                            route = (
                                _literal_string(decorator.args[0])
                                if decorator.args
                                else None
                            )
                            confidence = "high" if route is not None else "medium"
                            route = route or "/{dynamic}"
                            local_prefix = local_routers.get(router_name, "")
                            for context in route_contexts:
                                full_route = _join_route(
                                    _join_route(context, local_prefix), route
                                )
                                route_id = route_node(full_route)
                                add_edge(
                                    src_id,
                                    route_id,
                                    f"defines_{method.lower()}",
                                    confidence,
                                    path,
                                    decorator.lineno,
                                )
                                function_id = (
                                    f"handler:{_node_id(root, path)}:{item.name}"
                                )
                                nodes.setdefault(
                                    function_id,
                                    {
                                        "id": function_id,
                                        "label": item.name,
                                        "kind": "handler",
                                        "path": _node_id(root, path),
                                        "line": item.lineno,
                                    },
                                )
                                add_edge(
                                    route_id,
                                    function_id,
                                    f"handles_{method}",
                                    confidence,
                                    path,
                                    decorator.lineno,
                                )

                    if not isinstance(item, ast.Call):
                        continue
                    call_name = (
                        item.func.attr
                        if isinstance(item.func, ast.Attribute)
                        else item.func.id
                        if isinstance(item.func, ast.Name)
                        else ""
                    )
                    if call_name in {"path", "re_path"} and len(item.args) >= 2:
                        route = _literal_string(item.args[0])
                        view = item.args[1]
                        if isinstance(view, ast.Call):
                            continue
                        if route is None:
                            route = "{dynamic}/"
                        route = route.rstrip("/") + "/"
                        resolved = resolve_handler_path(path, view)
                        for context in route_contexts:
                            full_route = _join_route(context, route)
                            route_id = route_node(full_route)
                            add_edge(
                                src_id,
                                route_id,
                                "defines_route",
                                "high" if route != "{dynamic}/" else "medium",
                                path,
                                item.lineno,
                            )
                            if resolved:
                                connect_handler(
                                    route_id, path, view, "ANY", path, item.lineno
                                )

                    if (
                        call_name == "register"
                        and item.args
                        and isinstance(item.func, ast.Attribute)
                    ):
                        route = _literal_string(item.args[0])
                        viewset = item.args[1] if len(item.args) > 1 else None
                        router_name = (
                            item.func.value.id
                            if isinstance(item.func.value, ast.Name)
                            else ""
                        )
                        router_prefixes_for_name = django_router_prefixes.get(
                            path, {}
                        ).get(router_name, [""])
                        if not router_prefixes_for_name:
                            router_prefixes_for_name = [""]
                        router_mounts = django_router_mount_lines.get(path, {}).get(
                            router_name, [("", item.lineno)]
                        ) or [("", item.lineno)]
                        if route is None:
                            route = "{dynamic}/"
                        route = route.rstrip("/") + "/"
                        viewset_target = (
                            resolve_handler_path(path, viewset) if viewset else None
                        )
                        class_file, class_name = (
                            viewset_target if viewset_target else (path, "")
                        )
                        router_id = f"router:{route}"
                        nodes.setdefault(
                            router_id,
                            {
                                "id": router_id,
                                "label": route,
                                "kind": "router",
                                "path": _node_id(root, path),
                                "line": item.lineno,
                            },
                        )
                        add_edge(
                            src_id,
                            router_id,
                            "registers_route",
                            "high" if route != "{dynamic}/" else "medium",
                            path,
                            item.lineno,
                        )
                        action_methods = (
                            ("list", "GET", ""),
                            ("create", "POST", ""),
                            ("retrieve", "GET", "{lookup}/"),
                            ("update", "PUT", "{lookup}/"),
                            ("partial_update", "PATCH", "{lookup}/"),
                            ("destroy", "DELETE", "{lookup}/"),
                        )
                        for context in route_contexts:
                            for mount, mount_line in router_mounts:
                                for action, http_method, suffix in action_methods:
                                    full_route = _join_route(
                                        _join_route(_join_route(context, mount), route),
                                        suffix,
                                    )
                                    route_id = route_node(full_route)
                                    add_edge(
                                        src_id,
                                        route_id,
                                        f"defines_{http_method.lower()}",
                                        "high",
                                        path,
                                        item.lineno,
                                    )
                                    if mount:
                                        add_edge(
                                            src_id,
                                            route_id,
                                            "mounts_route_prefix",
                                            "high",
                                            path,
                                            mount_line,
                                        )
                                    action_id = None
                                    if class_file and class_name:
                                        found = handler_node(
                                            class_file, class_name, action
                                        )
                                        action_id = found[0] if found else None
                                    if action_id:
                                        add_edge(
                                            route_id,
                                            action_id,
                                            f"handles_{http_method}",
                                            "high",
                                            path,
                                            item.lineno,
                                        )

            # Include relationships are explicit graph edges with line evidence.
            for parent, child, prefix, line_num, include_kind in include_links:
                if parent != path:
                    continue
                child_id = source_node(child)
                add_edge(
                    src_id, child_id, f"includes_{include_kind}", "high", path, line_num
                )
                if prefix:
                    prefix_id = route_node(prefix)
                    add_edge(src_id, prefix_id, "mounts_prefix", "high", path, line_num)

        else:
            for match in JS_IMPORT.finditer(content):
                specifier = match.group(1)
                line_num = content.count("\n", 0, match.start()) + 1
                target_path = None
                if specifier.startswith("."):
                    base = path.parent / specifier
                    candidates = [
                        base,
                        *(
                            Path(str(base) + suffix)
                            for suffix in (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")
                        ),
                        *(
                            base / f"index{suffix}"
                            for suffix in (".js", ".jsx", ".ts", ".tsx")
                        ),
                    ]
                    for candidate in candidates:
                        try:
                            candidate.resolve().relative_to(root)
                        except (OSError, ValueError):
                            continue
                        if (
                            candidate.is_file()
                            and not candidate.is_symlink()
                            and _node_id(root, candidate) in by_suffix
                        ):
                            target_path = candidate
                            break
                if target_path:
                    target_id = source_node(target_path)
                    confidence = "high"
                else:
                    target_id = f"external:{specifier}"
                    nodes.setdefault(
                        target_id,
                        {
                            "id": target_id,
                            "label": specifier,
                            "kind": "external",
                            "path": "",
                            "line": 0,
                        },
                    )
                    confidence = "medium"
                add_edge(src_id, target_id, "imports", confidence, path, line_num)
            for match in JS_FETCH.finditer(content):
                line_num = content.count("\n", 0, match.start()) + 1
                route = match.group(2)
                if re.match(r"api(?:<[^>\n]+>)?\s*\(", match.group(0)) and api_prefix:
                    route = f"{api_prefix.rstrip('/')}/{route.lstrip('/')}"
                target_id = route_node(route)
                is_dynamic = "${" in route
                add_edge(
                    src_id,
                    target_id,
                    "calls_api",
                    "medium" if is_dynamic or "${path}" in route else "high",
                    path,
                    line_num,
                )
            for line_num, line in enumerate(lines, 1):
                for method, route in JS_ROUTE.findall(line):
                    target_id = route_node(route)
                    add_edge(
                        src_id,
                        target_id,
                        f"defines_{method.lower()}",
                        "high",
                        path,
                        line_num,
                    )

    return {
        "nodes": sorted(nodes.values(), key=lambda node: node["id"]),
        "edges": sorted(
            edges,
            key=lambda edge: (edge["path"], edge["line"], edge["kind"], edge["target"]),
        ),
    }
