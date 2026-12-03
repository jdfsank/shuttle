"""DRF format suffixes on a declaration and its own handler evidence."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass

UNKNOWN = object()


@dataclass(frozen=True)
class SuffixRule:
    allowed: tuple[str, ...] | None
    required: bool | None
    line: int
    dynamic: bool = False


def format_wrapper_names(tree):
    symbols = set()
    for statement in tree.body:
        if (
            isinstance(statement, ast.ImportFrom)
            and statement.module == "rest_framework.urlpatterns"
        ):
            symbols.update(
                a.asname or a.name
                for a in statement.names
                if a.name == "format_suffix_patterns"
            )
        elif (
            isinstance(statement, ast.ImportFrom)
            and statement.module == "rest_framework"
        ):
            symbols.update(
                (a.asname or a.name) + ".format_suffix_patterns"
                for a in statement.names
                if a.name == "urlpatterns"
            )
        elif isinstance(statement, ast.Import):
            symbols.update(
                (a.asname or a.name) + ".format_suffix_patterns"
                for a in statement.names
                if a.name == "rest_framework.urlpatterns"
            )
    return symbols


def _explicit_rules(tree):
    names = format_wrapper_names(tree)
    env = {}
    result = {}

    def literal(node):
        if isinstance(node, ast.Name):
            return env.get(node.id, UNKNOWN)
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, (ast.List, ast.Tuple)):
            return [literal(e) for e in node.elts]
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = literal(node.left), literal(node.right)
            return (
                left + right
                if isinstance(left, list) and isinstance(right, list)
                else UNKNOWN
            )
        if isinstance(node, ast.Call):
            return node
        return UNKNOWN

    def collect(value, rule):
        if isinstance(value, ast.Call):
            result[value] = rule
        elif isinstance(value, list):
            for item in value:
                collect(item, rule)

    for statement in tree.body:
        for call in (n for n in ast.walk(statement) if isinstance(n, ast.Call)):
            name = ast.unparse(call.func)
            if name not in names:
                continue
            args = dict(zip(("urlpatterns", "suffix_required", "allowed"), call.args))
            args.update((k.arg, k.value) for k in call.keywords)
            required = (
                literal(args["suffix_required"]) if "suffix_required" in args else False
            )
            allowed = literal(args["allowed"]) if "allowed" in args else None
            dynamic = allowed is UNKNOWN or (
                allowed is not None
                and (
                    not isinstance(allowed, list)
                    or not all(isinstance(s, str) for s in allowed)
                )
            )
            values = (
                tuple(allowed)
                if isinstance(allowed, list) and not dynamic and allowed
                else None
            )
            rule = SuffixRule(
                values,
                required if isinstance(required, bool) else None,
                call.lineno,
                dynamic,
            )
            if "urlpatterns" in args:
                collect(literal(args["urlpatterns"]), rule)
        if (
            isinstance(statement, (ast.Assign, ast.AnnAssign))
            and statement.value is not None
        ):
            value = literal(statement.value)
            for target in (
                statement.targets
                if isinstance(statement, ast.Assign)
                else [statement.target]
            ):
                if isinstance(target, ast.Name):
                    env[target.id] = value
    return result


def apply_format_suffixes(trees, edges, declarations, route_node, project_root):
    """Generate both accepted trailing-slash forms without borrowing other callbacks."""
    explicit = {file: _explicit_rules(tree) for file, tree in trees.items()}
    client_paths = {
        e["target"].removeprefix("route:") for e in edges if e["kind"] == "calls_api"
    }
    removed = set()
    additions = []
    for decl in declarations:
        file, node = decl["file"], decl["node"]
        rule = explicit[file].get(node)
        if rule is None:
            if decl.get("router_suffixes", False) is False:
                continue
            rule = SuffixRule(
                None, False, node.lineno, decl.get("router_suffixes") is None
            )
        new_batch = []
        for edge in decl["edges"]:
            kind = edge["kind"].removeprefix("possible_")
            is_def = kind.startswith("defines_")
            if not (
                is_def
                or kind.startswith("handles_")
                or kind in {"uses_view_class", "served_by_framework"}
            ):
                new_batch.append(edge)
                continue
            key = "target" if is_def else "source"
            if not edge[key].startswith("route:") or not edge.get("pattern"):
                new_batch.append(edge)
                continue
            base_id = edge[key][len("route:") :]
            pattern = "/" + edge["pattern"].lstrip("^/")
            pattern = pattern.removesuffix("$")
            if not decl.get("empty_local_route"):
                base_id, pattern = base_id.rstrip("/"), pattern.rstrip("/")
            if rule.required is True:
                removed.add(id(edge))
            else:
                if rule.required is None and kind.startswith(("defines_", "handles_")):
                    edge["kind"] = "possible_" + kind
                    edge["confidence"] = "low"
                new_batch.append(edge)
            finite = rule.allowed is not None and all(
                re.fullmatch(r"[A-Za-z0-9_-]+", ext) for ext in rule.allowed
            )
            if finite:
                variants = [(ext, ext) for ext in dict.fromkeys(rule.allowed)]
            else:
                constraint = (
                    "(?:" + "|".join(rule.allowed) + ")"
                    if rule.allowed
                    else "[a-z0-9]+"
                )
                variants = [("{format}", f"(?P<format>{constraint})")]
                # Preserve exact client literal evidence as well as the parameterised route.
                if rule.allowed is None and not rule.dynamic:
                    variants.extend(
                        (ext, ext)
                        for ext in sorted(
                            {
                                path[len(base_id) + 1 :].rstrip("/")
                                for path in client_paths
                                if path.startswith(base_id + ".")
                                and re.fullmatch(
                                    r"[a-z0-9]+/?", path[len(base_id) + 1 :]
                                )
                            }
                        )
                    )
            for ext, suffix_pattern in variants:
                for slash in ("", "/"):
                    clone = dict(edge)
                    clone[key] = route_node(f"{base_id}.{ext}{slash}")
                    clone["pattern"] = f"{pattern}.{suffix_pattern}{slash}"
                    clone["format_suffix"] = ext
                    clone["format_suffix_source"] = {
                        "path": file.relative_to(project_root).as_posix(),
                        "line": rule.line,
                        "required": rule.required,
                        "allowed": list(rule.allowed)
                        if rule.allowed is not None
                        else None,
                    }
                    if rule.dynamic:
                        if kind.startswith(("defines_", "handles_")):
                            clone["kind"] = "possible_" + kind
                        clone["confidence"] = "low"
                    new_batch.append(clone)
                    additions.append(clone)
        decl["edges"] = new_batch
    return [e for e in edges if id(e) not in removed] + additions
