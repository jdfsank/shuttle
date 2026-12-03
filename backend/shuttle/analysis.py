"""Static dependency and HTTP route graph extraction for common web projects."""

from __future__ import annotations

import ast
import os
import re
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .django_guards import url_guard_policy
from .django_format_suffix import apply_format_suffixes
from .django_url_order import apply_url_order
from .drf import Action, DRFResolver, HTTP_METHODS, resolve_manual_view_actions, resolve_viewset_actions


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
JS_API_SIGNATURE = re.compile(
    r"\bfunction\s+api(?:<[^>\n]+>)?\s*\(\s*path\b(?P<parameters>[^)]*)\)"
    r"(?:\s*:\s*[^{}]+)?\s*\{"
)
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


def _js_call_arguments(content: str, opening: int) -> list[str]:
    """Split a JavaScript call's arguments without evaluating source text."""
    if opening < 0 or opening >= len(content) or content[opening] != "(":
        return []
    arguments = []
    start = opening + 1
    stack: list[str] = []
    quote = ""
    escaped = False
    index = start
    closing = {"(": ")", "[": "]", "{": "}"}
    while index < len(content):
        char = content[index]
        next_char = content[index + 1] if index + 1 < len(content) else ""
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = ""
            index += 1
            continue
        if char in "'\"`":
            quote = char
        elif char == "/" and next_char == "/":
            newline = content.find("\n", index + 2)
            index = len(content) if newline < 0 else newline
            continue
        elif char == "/" and next_char == "*":
            end = content.find("*/", index + 2)
            index = len(content) if end < 0 else end + 2
            continue
        elif char in closing:
            stack.append(closing[char])
        elif stack and char == stack[-1]:
            stack.pop()
        elif not stack and char == ",":
            arguments.append(content[start:index].strip())
            start = index + 1
        elif not stack and char == ")":
            tail = content[start:index].strip()
            if tail or arguments:
                arguments.append(tail)
            return arguments
        index += 1
    return []


def _matching_js_brace(content: str, opening: int) -> int | None:
    if opening < 0 or opening >= len(content) or content[opening] != "{":
        return None
    depth = 0
    quote = ""
    escaped = False
    index = opening
    while index < len(content):
        char = content[index]
        next_char = content[index + 1] if index + 1 < len(content) else ""
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = ""
            index += 1
            continue
        if char in "'\"`":
            quote = char
        elif char == "/" and next_char == "/":
            newline = content.find("\n", index + 2)
            index = len(content) if newline < 0 else newline
            continue
        elif char == "/" and next_char == "*":
            end = content.find("*/", index + 2)
            index = len(content) if end < 0 else end + 2
            continue
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return None


def _api_wrapper_forwards_method(content: str) -> bool:
    """Recognize the transparent path/options forwarding used by api wrappers."""
    signature = JS_API_SIGNATURE.search(content)
    if not signature:
        return False
    parameters = signature.group("parameters").split(",", 1)
    if len(parameters) < 2:
        return False
    option_match = re.match(r"\s*([A-Za-z_$][\w$]*)\s*\??\s*:", parameters[1])
    if not option_match:
        return False
    option_name = option_match.group(1)
    opening = signature.end() - 1
    closing = _matching_js_brace(content, opening)
    if closing is None:
        return False
    body = content[opening + 1 : closing]
    for fetch in re.finditer(r"\bfetch\s*\(", body):
        args = _js_call_arguments(body, body.find("(", fetch.start()))
        if len(args) < 2:
            continue
        forwards_path = bool(re.fullmatch(r"`[^`]*\$\{\s*path\s*\}[^`]*`", args[0]))
        supplied_options = args[1].strip()
        forwards_options = supplied_options == option_name
        if supplied_options.startswith("{") and supplied_options.endswith("}"):
            properties = _js_call_arguments(
                f"({supplied_options[1:-1]})", 0
            )
            forwarded = False
            safe_properties = True
            for property_text in properties:
                property_text = property_text.strip()
                if property_text.startswith("..."):
                    if property_text != f"...{option_name}" or forwarded:
                        safe_properties = False
                        break
                    forwarded = True
                    continue
                if re.match(
                    r"(?:method\b|get\s+method\b|set\s+method\b|\[)",
                    property_text,
                ):
                    safe_properties = False
                    break
            forwards_options = safe_properties and forwarded
        if forwards_path and forwards_options:
            return True
    return False


def _static_request_method(options: str | None) -> str | None:
    if options is None or not options.startswith("{"):
        return None
    properties = _js_call_arguments(f"({options[1:-1]})", 0)
    request_method = None
    method_seen = False
    for property_text in properties:
        property_text = property_text.strip()
        if property_text.startswith("..."):
            return None
        method = re.match(
            r"(?:method|'method'|\"method\")\s*:\s*(.+)$",
            property_text,
        )
        if method:
            method_seen = True
            value = re.fullmatch(
                r"(['\"])([A-Za-z]+)\1\s*(?:as\s+const)?", method.group(1)
            )
            request_method = value.group(2).upper() if value else None
            continue
        if re.match(
            r"(?:method\b|get\s+method\b|set\s+method\b|\[)", property_text
        ):
            method_seen = True
            request_method = None
    if method_seen:
        return request_method
    return "GET"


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


def _canonical_route(url: str, source: str) -> str:
    if source == "client":
        url = re.sub(r"\$\{[^}]*\}", "{}", url).partition("?")[0]
    else:
        url = url.removeprefix("^").removesuffix("$")
        # A named regex capture can contain nested groups, escaped
        # parentheses and character classes. It is one URL parameter.
        tokens = re.finditer(r"\\.|\[(?:\\.|[^]\\])*\]|\(\?P<\w+>|[()]", url)
        parts = []
        last = depth = 0
        for token in tokens:
            value = token.group()
            if depth == 0:
                if value.startswith("(?P<"):
                    parts.extend((url[last : token.start()], "{}"))
                    depth = 1
            elif value.startswith("("):
                depth += 1
            elif value == ")":
                depth -= 1
                if depth == 0:
                    last = token.end()
        if parts and depth == 0:
            url = "".join(parts) + url[last:]
    return "/" + re.sub(r"\{[^}]*\}|<[^>]*>", "{}", url).lstrip("/")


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
    declarations = {}
    include_targets = {}
    router_mount_nodes = {}
    router_url_refs = {}

    @contextmanager
    def record_declaration(file, nodes_for_order, suborder=(), *, router_suffixes=False, empty_local_route=False):
        """All verbs from one mounted view compete as one Django declaration."""
        start = len(edges)
        try:
            yield
        finally:
            if len(edges) > start:
                for target in nodes_for_order:
                    key = (file, target, suborder)
                    entry = declarations.setdefault(key, {
                        "file": file, "group": _node_id(root, file), "node": target,
                        "edges": [], "suborder": suborder,
                        "router_suffixes": router_suffixes, "empty_local_route": empty_local_route,
                    })
                    entry["edges"].extend(edges[start:])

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
    external_aliases: dict[Path, dict[str, str]] = {}
    external_module_aliases: dict[Path, dict[str, str]] = {}
    router_prefixes: dict[Path, dict[str, str]] = {}
    include_links: list[tuple[Path, Path, str, int, str]] = []
    include_evidence: list[tuple[Path, Path, str, int, str]] = []
    django_router_regex: dict[Path, dict[str, bool | None]] = {}
    django_router_trailing_slash: dict[Path, dict[str, bool | None]] = {}
    django_router_root_view: dict[Path, dict[str, bool | None]] = {}
    django_router_suffixes: dict[Path, dict[str, bool | None]] = {}
    django_router_mount_lines: dict[Path, dict[str, list[tuple[str, int]]]] = {}
    router_assignments: list[tuple[Path, str, ast.Call]] = []
    api_prefixes: set[str] = set()
    transparent_api_wrapper = False

    def dotted_name(expression: ast.AST) -> str:
        if isinstance(expression, ast.Name):
            return expression.id
        if isinstance(expression, ast.Attribute):
            prefix = dotted_name(expression.value)
            return f"{prefix}.{expression.attr}" if prefix else expression.attr
        return ""

    def imported_name(path: Path, expression: ast.AST) -> str:
        dotted = dotted_name(expression)
        head, _, tail = dotted.partition(".")
        module = external_aliases.get(path, {}).get(head) or (
            external_module_aliases.get(path, {}).get(head)
        )
        return ".".join(part for part in (module or head, tail) if part)

    def django_url_helper(file: Path, expression: ast.AST, *names: str) -> bool:
        qualified = imported_name(file, expression)
        return any(qualified in {name, f"django.urls.{name}", f"django.urls.conf.{name}"} for name in names)

    def call_argument(call: ast.Call, position: int, keyword: str) -> ast.AST | None:
        if len(call.args) > position:
            return call.args[position]
        return next(
            (item.value for item in call.keywords if item.arg == keyword),
            None,
        )

    # A URL-level decorator may wrap an as_view call or a plain function.
    # Resolve aliases at the assignment that captured them, keeping restrictions
    # outside the wrapped view so they also apply to implicit HEAD and OPTIONS.
    def url_view(source, expression, before, active=None):
        identity = (source, dotted_name(expression), before)
        methods = {m.upper() for m in HTTP_METHODS}
        if active and identity in active:
            return source, expression, set(), methods
        if isinstance(expression, ast.Call):
            if isinstance(expression.func, ast.Attribute) and expression.func.attr == "as_view":
                return source, expression, methods, methods
            if django_url_helper(source, expression.func, "include"):
                return source, expression, methods, methods
            arg = call_argument(expression, 0, "view_func")
            if arg is None or not isinstance(arg, (ast.Name, ast.Attribute, ast.Call)):
                return source, expression, set(), methods
            spec = url_guard_policy(url_resolver, source, expression.func, methods)
            if spec is None:
                underlying = expression.func.func if isinstance(expression.func, ast.Call) else expression.func
                wrapper = url_resolver._resolve_base(source, underlying)
                # These affect access/caching, not the declared HTTP method.
                transparent = wrapper in {
                    "django.views.decorators.csrf.csrf_exempt",
                    "django.views.decorators.csrf.csrf_protect",
                    "django.contrib.auth.decorators.login_required",
                    "django.contrib.auth.decorators.permission_required",
                    "django.views.decorators.cache.cache_page",
                    "django.views.decorators.cache.never_cache",
                }
                spec = (methods if transparent else set(), methods)
            file, target, certain, possible = url_view(source, arg, before, active)
            return file, target, certain & spec[0], possible & spec[1]
        if not isinstance(expression, (ast.Name, ast.Attribute)):
            return source, expression, set(), methods
        name = dotted_name(expression)
        active = {*(active or ()), identity}
        tree = python_trees.get(source)
        if not tree:
            return source, expression, methods, methods
        for statement in reversed(tree.body):
            if statement.lineno >= before:
                continue
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and statement.name == name:
                return source, expression, methods, methods
            if not isinstance(statement, (ast.Assign, ast.AnnAssign)) or statement.value is None:
                continue
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
            if any(isinstance(target, ast.Name) and target.id == name for target in targets):
                return url_view(source, statement.value, statement.lineno, active)
        head, _, tail = name.partition(".")
        imported = aliases.get(source, {}).get(head)
        if imported:
            module, member = imported
            target = tail or member
            if target:
                clean = ast.copy_location(ast.Name(id=target, ctx=ast.Load()), expression)
                return url_view(root / module, clean, 2**31, active)
        return source, expression, methods, methods

    def static_bool(
        path: Path, expression: ast.AST, active: set[tuple[Path, str]] | None = None
    ) -> bool | None:
        if isinstance(expression, ast.Constant) and isinstance(expression.value, bool):
            return expression.value
        if not isinstance(expression, ast.Name):
            return None
        active = active or set()
        imported = aliases.get(path, {}).get(expression.id)
        if imported and imported[1]:
            path = root / imported[0]
            name = imported[1]
        else:
            name = expression.id
        key = (path, name)
        if key in active:
            return None
        tree = python_trees.get(path)
        if not tree:
            return None
        assignment = next(
            (
                statement
                for statement in reversed(tree.body)
                if isinstance(statement, (ast.Assign, ast.AnnAssign))
                and any(
                    isinstance(target, ast.Name) and target.id == name
                    for target in (
                        statement.targets
                        if isinstance(statement, ast.Assign)
                        else [statement.target]
                    )
                )
            ),
            None,
        )
        if not assignment:
            return None
        value = assignment.value
        return static_bool(path, value, {*active, key}) if value else None

    for path in source_files:
        if path.suffix.lower() not in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}:
            continue
        content = contents[path]
        transparent_api_wrapper = (
            transparent_api_wrapper or _api_wrapper_forwards_method(content)
        )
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
        imported_external: dict[str, str] = {}
        imported_modules: dict[str, str] = {}
        routers: dict[str, str] = {}
        for item in ast.walk(tree):
            if isinstance(item, ast.ImportFrom):
                target = _python_target(root, path, item.module or "", item.level)
                if target:
                    for imported in item.names:
                        imported_target = target
                        if target.endswith("/__init__.py") and imported.name != "*":
                            child_target = Path(target).parent / f"{imported.name}.py"
                            if child_target in python_trees or (root / child_target).is_file():
                                imported_target = child_target.relative_to(root).as_posix()
                        local_aliases[imported.asname or imported.name] = (
                            imported_target,
                            imported.name,
                        )
                else:
                    for imported in item.names:
                        imported_external[imported.asname or imported.name] = (
                            f"{item.module or ''}.{imported.name}".strip(".")
                        )
            elif isinstance(item, ast.Import):
                for imported in item.names:
                    target = _python_target(root, path, imported.name)
                    if target:
                        local_aliases[
                            imported.asname or imported.name.split(".")[0]
                        ] = (target, "")
                    else:
                        head = imported.name.split(".")[0]
                        imported_modules[imported.asname or head] = (
                            imported.name if imported.asname else head
                        )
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
                if isinstance(value, ast.Call):
                    for target_node in targets:
                        if isinstance(target_node, ast.Name):
                            router_assignments.append((path, target_node.id, value))
        aliases[path] = local_aliases
        external_aliases[path] = imported_external
        external_module_aliases[path] = imported_modules
        router_prefixes[path] = routers

    for path, router_name, call in router_assignments:
        router_type = imported_name(path, call.func)
        if router_type not in {
            "rest_framework.routers.DefaultRouter",
            "rest_framework.routers.SimpleRouter",
        }:
            continue
        regex_arg = call_argument(call, 1, "use_regex_path")
        regex_mode = static_bool(path, regex_arg) if regex_arg is not None else True
        django_router_regex.setdefault(path, {})[router_name] = regex_mode
        slash_arg = call_argument(call, 0, "trailing_slash")
        trailing_slash = static_bool(path, slash_arg) if slash_arg is not None else True
        django_router_trailing_slash.setdefault(path, {})[
            router_name
        ] = trailing_slash
        root_view: bool | None = router_type == "rest_framework.routers.DefaultRouter"
        if root_view:
            for keyword in call.keywords:
                if keyword.arg == "include_root_view":
                    root_view = static_bool(path, keyword.value)
                    break
        django_router_root_view.setdefault(path, {})[router_name] = root_view
        django_router_suffixes.setdefault(path, {})[router_name] = router_type == "rest_framework.routers.DefaultRouter"
        django_router_mount_lines.setdefault(path, {}).setdefault(router_name, [])

    for path, tree in python_trees.items():
        for item in ast.walk(tree):
            if not isinstance(item, (ast.Assign, ast.AnnAssign)):
                continue
            value = item.value
            if value is None:
                continue
            targets = item.targets if isinstance(item, ast.Assign) else [item.target]
            for target in targets:
                if (
                    isinstance(target, ast.Attribute)
                    and target.attr == "include_root_view"
                    and isinstance(target.value, ast.Name)
                    and target.value.id in django_router_root_view.get(path, {})
                ):
                    django_router_root_view[path][target.value.id] = static_bool(
                        path, value
                    )

    url_resolver = DRFResolver(root, python_trees, aliases, external_aliases, external_module_aliases)

    for file, tree in python_trees.items():
        for statement in tree.body:
            if not isinstance(statement, (ast.Assign, ast.AnnAssign)) or statement.value is None:
                continue
            for target in statement.targets if isinstance(statement, ast.Assign) else [statement.target]:
                if isinstance(target, ast.Attribute) and target.attr == "include_format_suffixes" and isinstance(target.value, ast.Name):
                    name = target.value.id
                    if name in django_router_suffixes.get(file, {}):
                        django_router_suffixes[file][name] = static_bool(file, statement.value)

    # Map module includes to mount prefixes before emitting route nodes. This
    # handles routers imported into a central FastAPI or Django URLconf.
    def assigned_value(path: Path, name: str, before: int, active=None):
        active = active or set()
        key = (path, name)
        if key in active:
            return None
        tree = python_trees.get(path)
        if tree:
            for statement in reversed(tree.body):
                if statement.lineno >= before:
                    continue
                if isinstance(statement, (ast.Assign, ast.AnnAssign)):
                    targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
                    if any(isinstance(target, ast.Name) and target.id == name for target in targets):
                        return (path, statement.value, before, {*active, key})
        imported = aliases.get(path, {}).get(name)
        if imported and imported[1]:
            name = imported[1] or "urlpatterns"
            return root / imported[0], ast.Name(id=name, ctx=ast.Load()), 2**31, {*active, key}
        return None

    def router_urls_owner(path: Path, expression: ast.AST, before: int, active=None):
        active = active or set()
        if isinstance(expression, ast.Attribute) and expression.attr == "urls":
            owner = expression.value
            if isinstance(owner, ast.Name) and owner.id in django_router_trailing_slash.get(path, {}):
                return path, owner.id
            if isinstance(owner, ast.Name):
                imported = aliases.get(path, {}).get(owner.id)
                if imported:
                    target = root / imported[0]
                    if imported[1] in django_router_trailing_slash.get(target, {}):
                        return target, imported[1]
        if isinstance(expression, ast.Name):
            found = assigned_value(path, expression.id, before, active)
            if found:
                return router_urls_owner(*found)
        return None

    def included_urlconf(path: Path, expression: ast.AST, before: int, active=None):
        active = active or set()
        if isinstance(expression, ast.Tuple) and expression.elts:
            expression = expression.elts[0]
        owner = router_urls_owner(path, expression, before, active)
        if owner:
            return "router", owner
        if isinstance(expression, ast.Constant) and isinstance(expression.value, str):
            target = _python_target(root, path, expression.value)
            return ("module", root / target) if target else None
        if isinstance(expression, ast.Name):
            found = assigned_value(path, expression.id, before, active)
            if found:
                return included_urlconf(*found)
            imported = aliases.get(path, {}).get(expression.id)
            if imported:
                target = root / imported[0]
                if imported[1] == "urlpatterns":
                    return "module", target
                if imported[1] == "" or imported[1] == target.stem:
                    return "module", target
        if isinstance(expression, ast.Attribute):
            dotted = dotted_name(expression)
            head, _, tail = dotted.partition(".")
            imported = aliases.get(path, {}).get(head)
            if imported:
                target = root / imported[0]
                if tail in {"", "urlpatterns"}:
                    return "module", target
        return None

    for path, tree in python_trees.items():
        for item in ast.walk(tree):
            if isinstance(item, ast.Attribute) and item.attr == "urls" and isinstance(item.value, ast.Name):
                if item.value.id in django_router_trailing_slash.get(path, {}):
                    router_url_refs.setdefault((path, item.value.id), []).append(item)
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
            if django_url_helper(path, item.func, "path", "re_path"):
                route_prefix = _literal_string(call_argument(item, 0, "route")) or ""
                view = call_argument(item, 1, "view")
                if isinstance(view, ast.Call) and django_url_helper(path, view.func, "include"):
                    included = call_argument(view, 0, "arg")
                    if included is not None:
                        resolved = included_urlconf(path, included, item.lineno)
                        if resolved and resolved[0] == "module":
                            target = resolved[1]
                            include_targets[path, item] = target
                            include_links.append((path, target, route_prefix, item.lineno, "django"))
                        elif resolved and resolved[0] == "router":
                            router_path, router_name = resolved[1]
                            # Keep the include site as the authoritative mount evidence.
                            router_mount_nodes[router_path, router_name, route_prefix, item.lineno] = item
                            django_router_mount_lines.setdefault(router_path, {}).setdefault(router_name, []).append((route_prefix, item.lineno))
                            if router_path != path:
                                include_evidence.append((path, router_path, route_prefix, item.lineno, "django"))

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

    def route_node(url: str, *, source: str = "server") -> str:
        canonical_url = _canonical_route(url, source)
        node_id = f"route:{canonical_url}"
        nodes.setdefault(
            node_id,
            {
                "id": node_id,
                "label": canonical_url,
                "kind": "endpoint",
                "path": "",
                "line": 0,
            },
        )
        return node_id

    def add_edge(
        source: str,
        target: str,
        kind: str,
        confidence: str,
        path: Path,
        line: int,
        pattern: str | None = None,
        *, pattern_uncertain: bool = False,
        request_method: str | None = None,
    ) -> None:
        edge = {
            "source": source,
            "target": target,
            "kind": kind,
            "confidence": confidence,
            "path": _node_id(root, path),
            "line": line,
        }
        if pattern:
            edge["pattern"] = "/" + pattern.lstrip("/")
        if pattern_uncertain:
            edge["pattern_uncertain"] = True
        if request_method:
            edge["request_method"] = request_method.upper()
        edges.append(edge)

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
            for item in reversed(tree.body):
                if isinstance(item, ast.ClassDef) and item.name == symbol:
                    definition = next(
                        (
                            child
                            for child in reversed(item.body)
                            if isinstance(
                                child, (ast.FunctionDef, ast.AsyncFunctionDef)
                            )
                            and child.name == method
                        ),
                        None,
                    )
                    break
        else:
            definition = next(
                (
                    item
                    for item in reversed(tree.body)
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
        return handler_at(source, symbol, method, line)

    def handler_at(source: Path, symbol: str, method: str | None, line: int):
        suffix = f".{method}" if method else ""
        node_id = f"handler:{_node_id(root, source)}:{symbol}{suffix}"
        if node_id in nodes and nodes[node_id]["line"] != line:
            node_id = f"{node_id}@{line}"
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

    def viewset_actions(source: Path, expression: ast.AST, use_regex_path: bool | None) -> list[Action]:
        return resolve_viewset_actions(
            root,
            source,
            expression,
            use_regex_path,
            python_trees,
            aliases,
            external_aliases,
            external_module_aliases,
        )

    def connect_handler(
        route_id: str,
        source: Path,
        expression: ast.AST,
        method: str,
        evidence_path: Path,
        evidence_line: int,
        pattern: str | None = None,
        *,
        possible: bool = False,
        confidence_override: str | None = None,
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
                f"{'possible_' if possible else ''}handles_{method}",
                confidence_override or "medium",
                evidence_path,
                evidence_line,
                pattern,
            )
            return
        add_edge(
            route_id,
            handler[0],
            f"{'possible_' if possible else ''}handles_{method}",
            confidence_override or "high",
            evidence_path,
            evidence_line,
            pattern,
        )

    def function_http_policy(source: Path, symbol: str):
        tree = python_trees.get(source)
        if not tree:
            return None
        function = next((
            item for item in reversed(tree.body)
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == symbol
        ), None)
        if not function:
            return None

        universe = {m.upper() for m in HTTP_METHODS}
        certain = possible = universe
        outside_certain = outside_possible = universe
        is_api_view = recognized = False
        declared = None
        for decorator in function.decorator_list:
            target = decorator.func if isinstance(decorator, ast.Call) else decorator
            if url_resolver._resolve_base(source, target) == "rest_framework.decorators.api_view":
                is_api_view = recognized = True
                value = call_argument(decorator, 0, "http_method_names") if isinstance(decorator, ast.Call) else None
                supplied = url_resolver._constant(value, source, limit_line=decorator.lineno) if value is not None else None
                if supplied is None:
                    declared = {"GET"}
                elif isinstance(supplied, (list, tuple)) and all(isinstance(m, str) for m in supplied):
                    declared = {m.upper() for m in supplied}
                else:
                    declared = None
                continue
            guard = url_guard_policy(url_resolver, source, decorator, universe)
            if guard is None:
                continue
            recognized = True
            certain = certain & guard[0]
            possible = possible & guard[1]
            if not is_api_view:
                outside_certain, outside_possible = certain, possible
        if not recognized:
            return None
        if is_api_view:
            if declared is None:
                certain = set()
            else:
                possible, certain = possible & declared, certain & declared

        # DRF's default OPTIONS is answered by the generated APIView. An
        # inner function guard runs only if OPTIONS is itself mapped to it.
        options_allowed = False
        if is_api_view and (declared is None or "OPTIONS" not in declared):
            if "OPTIONS" in outside_possible:
                options_allowed = True if "OPTIONS" in outside_certain and declared is not None else None
        return {
            "methods": possible, "certain_methods": certain, "api_view": is_api_view,
            "options_allowed": options_allowed,
        }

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
                for router_name, enabled in django_router_root_view.get(path, {}).items():
                    if enabled is not True:
                        continue
                    framework_id = "framework:rest_framework.routers.APIRootView"
                    nodes.setdefault(
                        framework_id,
                        {
                            "id": framework_id,
                            "label": "DRF 默认 API 索引 (APIRootView)",
                            "kind": "framework",
                            "path": "",
                            "line": 0,
                        },
                    )
                    mounts = django_router_mount_lines.get(path, {}).get(
                        router_name, []
                    )
                    for context in route_contexts:
                        for mount, mount_line in mounts:
                            mount_node = router_mount_nodes.get((path, router_name, mount, mount_line))
                            with record_declaration(path, (mount_node,) if mount_node is not None else (), (2**31,), router_suffixes=django_router_suffixes[path][router_name], empty_local_route=True):
                                root_pattern = _join_route(context, mount) or "/"
                                route_id = route_node(root_pattern)
                                for method in ("get", "head", "options"):
                                    add_edge(
                                        src_id,
                                        route_id,
                                        f"defines_{method}",
                                        "high",
                                        path,
                                        mount_line,
                                        root_pattern,
                                    )
                                add_edge(
                                    route_id,
                                    framework_id,
                                    "served_by_framework",
                                    "high",
                                    path,
                                    mount_line,
                                    root_pattern,
                                )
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
                                    full_route,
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
                                    full_route,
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
                    if django_url_helper(path, item.func, "path", "re_path"):
                        with record_declaration(path, (item,), empty_local_route=_literal_string(call_argument(item, 0, "route")) == ""):
                            route = _literal_string(call_argument(item, 0, "route"))
                            view = call_argument(item, 1, "view")
                            if view is None:
                                continue
                            view_source, view, certain, allowed_by_wrapper = url_view(path, view, item.lineno)
                            if isinstance(view, ast.Call) and isinstance(view.func, ast.Attribute) and view.func.attr == "as_view":
                                factory = view
                                action_methods = resolve_manual_view_actions(
                                    root, view_source, factory, python_trees, aliases,
                                    external_aliases, external_module_aliases,
                                )
                                route_pattern = route if route is not None else "{dynamic}/"
                                route_confidence = "high" if route is not None else "medium"
                                for context in route_contexts:
                                    full_route = _join_route(
                                        context, route_pattern
                                    )
                                    route_id = route_node(full_route)
                                    if not action_methods:
                                        add_edge(src_id, route_id, "defines_route", route_confidence, path, item.lineno, full_route)
                                        origin = resolve_handler_path(view_source, factory.func.value)
                                        cls_node = handler_node(*origin) if origin else None
                                        if cls_node:
                                            add_edge(route_id, cls_node[0], "uses_view_class", "medium", cls_node[1], cls_node[2], full_route)
                                        continue
                                    for action in action_methods:
                                        if action.method not in allowed_by_wrapper:
                                            continue
                                        possible = action.confidence == "low" or action.method not in certain
                                        confidence = (
                                            "low"
                                            if possible
                                            else action.confidence
                                            if route_confidence == "high"
                                            else "medium"
                                        )
                                        add_edge(
                                            src_id,
                                            route_id,
                                            f"{'possible_' if possible else ''}defines_{action.method.lower()}",
                                            confidence,
                                            path,
                                            item.lineno,
                                            full_route,
                                        )
                                        if action.file and action.line:
                                            handler_id, _, _ = handler_at(
                                                action.file,
                                                action.owner or action.name,
                                                action.name
                                                if action.owner
                                                else None,
                                                action.line,
                                            )
                                            add_edge(
                                                route_id,
                                                handler_id,
                                                f"{'possible_' if possible else ''}handles_{action.method}",
                                                confidence,
                                                action.file,
                                                action.line,
                                                full_route,
                                            )
                                continue
                            if isinstance(view, ast.Call):
                                if not django_url_helper(view_source, view.func, "include"):
                                    # The URL declaration is known even when a project
                                    # factory determines the handler only at runtime.
                                    for context in route_contexts:
                                        full_route = _join_route(context, route if route is not None else "{dynamic}/")
                                        route_id = route_node(full_route)
                                        add_edge(src_id, route_id, "defines_route", "medium", path, item.lineno, full_route)
                                continue
                            if route is None:
                                route = "{dynamic}/"
                            resolved = resolve_handler_path(view_source, view)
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
                                    full_route,
                                )
                                if resolved:
                                    policy = function_http_policy(*resolved)
                                    if policy is None and certain != {m.upper() for m in HTTP_METHODS}:
                                        policy = {"methods": allowed_by_wrapper, "certain_methods": certain, "api_view": False, "options_allowed": False}
                                    if policy is None:
                                        connect_handler(
                                            route_id,
                                            view_source,
                                            view,
                                            "ANY",
                                            path,
                                            item.lineno,
                                            full_route,
                                        )
                                        continue

                                    methods = policy["methods"] & allowed_by_wrapper
                                    for method in sorted(methods):
                                        possible = method not in policy["certain_methods"] or method not in certain
                                        add_edge(
                                            src_id,
                                            route_id,
                                            f"{'possible_' if possible else ''}defines_{method.lower()}",
                                            "low" if possible else "high",
                                            path,
                                            item.lineno,
                                            full_route,
                                        )
                                        connect_handler(
                                            route_id,
                                            view_source,
                                            view,
                                            method,
                                            path,
                                            item.lineno,
                                            full_route,
                                            possible=possible,
                                            confidence_override="low" if possible else None,
                                        )

                                    options_allowed = policy["options_allowed"]
                                    if policy["api_view"] and options_allowed is not False and "OPTIONS" in allowed_by_wrapper:
                                        if options_allowed is True and "OPTIONS" in certain:
                                            add_edge(
                                                src_id,
                                                route_id,
                                                "defines_options",
                                                "medium",
                                                path,
                                                item.lineno,
                                                full_route,
                                            )
                                        else:
                                            add_edge(
                                                src_id,
                                                route_id,
                                                "possible_defines_options",
                                                "low",
                                                path,
                                                item.lineno,
                                                full_route,
                                            )

                    if (
                        call_name == "register"
                        and isinstance(item.func, ast.Attribute)
                    ):
                        router_name = (
                            item.func.value.id
                            if isinstance(item.func.value, ast.Name)
                            else ""
                        )
                        if router_name not in django_router_trailing_slash.get(path, {}):
                            continue
                        prefix_expression = call_argument(item, 0, "prefix")
                        viewset = call_argument(item, 1, "viewset")
                        route = _literal_string(prefix_expression)
                        router_mounts = django_router_mount_lines.get(path, {}).get(
                            router_name, [("", item.lineno)]
                        ) or [("", item.lineno)]
                        if route is None:
                            route = "{dynamic}"
                        trailing_slash = django_router_trailing_slash[path][router_name]
                        route = route.rstrip("/")
                        if trailing_slash is True:
                            route += "/"
                        route_confidence = (
                            "high"
                            if prefix_expression is not None
                            and _literal_string(prefix_expression) is not None
                            and trailing_slash is not None
                            else "medium"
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
                            route_confidence,
                            path,
                            item.lineno,
                        )
                        action_methods = []
                        if viewset is not None and trailing_slash is not None:
                            action_methods = viewset_actions(path, viewset, django_router_regex[path][router_name])
                            if trailing_slash is False:
                                action_methods = [
                                    item._replace(suffix=item.suffix.rstrip("/"))
                                    for item in action_methods
                                ]
                        for context in route_contexts:
                            for mount, mount_line in router_mounts:
                                mount_node = router_mount_nodes.get((path, router_name, mount, mount_line))
                                mounted_at = (mount_node,) if mount_node is not None else router_url_refs.get((path, router_name), ())
                                for route_action in action_methods:
                                    slot = getattr(route_action, "callback_order", None) or (0, "")
                                    with record_declaration(path, mounted_at, (item.lineno, item.col_offset, *slot), router_suffixes=django_router_suffixes[path][router_name]):
                                        action = route_action.name
                                        http_method = route_action.method
                                        suffix = route_action.suffix
                                        action_file = route_action.file
                                        action_class = route_action.owner
                                        action_confidence = route_action.confidence
                                        handler_line = route_action.line
                                        possible = action_confidence == "low"
                                        confidence = (
                                            "low"
                                            if possible
                                            else action_confidence
                                            if route_confidence == "high"
                                            else "medium"
                                        )
                                        full_route = _join_route(
                                            _join_route(_join_route(context, mount), route),
                                            suffix,
                                        )
                                        route_id = route_node(full_route)
                                        add_edge(
                                            src_id,
                                            route_id,
                                            f"{'possible_' if possible else ''}defines_{http_method.lower()}",
                                            confidence,
                                            path,
                                            item.lineno,
                                            full_route,
                                            pattern_uncertain="{lookup}" in suffix,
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
                                        if action_file and handler_line:
                                            handler_id, _, _ = handler_at(
                                                action_file,
                                                action_class or action,
                                                action if action_class else None,
                                                handler_line,
                                            )
                                            add_edge(
                                                route_id,
                                                handler_id,
                                                f"{'possible_' if possible else ''}handles_{http_method}",
                                                confidence,
                                                action_file,
                                                handler_line,
                                                full_route,
                                                pattern_uncertain="{lookup}" in suffix,
                                            )

            # Include relationships are explicit graph edges with line evidence.
            for parent, child, prefix, line_num, include_kind in (*include_links, *include_evidence):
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
                target_id = route_node(route, source="client")
                is_dynamic = "${" in route
                call_name = re.match(
                    r"\s*(fetch|api|axios\.(?:get|post|put|patch|delete)|useSWR|useQuery)",
                    match.group(0),
                )
                request_method = None
                if call_name:
                    name = call_name.group(1)
                    arguments = _js_call_arguments(
                        content, content.find("(", match.start())
                    )
                    options = arguments[1] if len(arguments) > 1 else None
                    if name.startswith("axios."):
                        request_method = name.split(".", 1)[1].upper()
                    elif name == "fetch":
                        request_method = (
                            "GET" if options is None else _static_request_method(options)
                        )
                    elif name == "api" and transparent_api_wrapper:
                        request_method = (
                            "GET" if options is None else _static_request_method(options)
                        )
                add_edge(
                    src_id,
                    target_id,
                    "calls_api",
                    "medium" if is_dynamic or "${path}" in route else "high",
                    path,
                    line_num,
                    route.split("?", 1)[0],
                    request_method=request_method,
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
                        route,
                    )

    edges = apply_format_suffixes(python_trees, edges, list(declarations.values()), route_node, root)
    attached = {edge[key] for edge in edges for key in ("source","target")}
    nodes = {key: node for key, node in nodes.items() if node["kind"] != "endpoint" or key in attached}
    apply_url_order(python_trees, list(declarations.values()), include_targets, project_root=root)
    return {
        "nodes": sorted(nodes.values(), key=lambda node: node["id"]),
        "edges": sorted(
            edges,
            key=lambda edge: (edge["path"], edge["line"], edge["kind"], edge["target"]),
        ),
    }
