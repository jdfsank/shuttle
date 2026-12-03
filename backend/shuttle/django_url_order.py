"""Track the order in which Django tests urlpatterns, independently of HTTP verbs."""

from __future__ import annotations

import ast
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from .django_format_suffix import format_wrapper_names

UNKNOWN = object()


@dataclass(frozen=True)
class Site:
    file: Path
    line: int
    column: int

    @classmethod
    def at(cls, file, node):
        return cls(file, node.lineno, node.col_offset)


def _urlpatterns(file, module, sites):
    env = {}
    wrappers = format_wrapper_names(module)

    def value(expr):
        if expr is None:
            return UNKNOWN
        site = Site.at(file, expr)
        if site in sites:
            return (
                [site]
                if isinstance(expr, ast.Attribute) and expr.attr == "urls"
                else site
            )
        if isinstance(expr, ast.Call) and ast.unparse(expr.func) in wrappers:
            original = (
                expr.args[0]
                if expr.args
                else next(
                    (kw.value for kw in expr.keywords if kw.arg == "urlpatterns"), None
                )
            )
            return value(original)
        if isinstance(expr, ast.Name):
            return env.get(expr.id, UNKNOWN)
        if isinstance(expr, ast.Constant):
            return expr.value
        if isinstance(expr, (ast.List, ast.Tuple)):
            result = []
            for element in expr.elts:
                if isinstance(element, ast.Starred):
                    expanded = value(element.value)
                    result.extend(
                        expanded if isinstance(expanded, (list, tuple)) else [UNKNOWN]
                    )
                else:
                    result.append(value(element))
            return result if isinstance(expr, ast.List) else tuple(result)
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
            left, right = value(expr.left), value(expr.right)
            if isinstance(left, (list, tuple)) and isinstance(right, (list, tuple)):
                return [*left, *right]
        if (
            isinstance(expr, ast.Call)
            and isinstance(expr.func, ast.Name)
            and expr.func.id in {"list", "tuple"}
        ):
            arg = value(expr.args[0]) if len(expr.args) == 1 else []
            if isinstance(arg, (list, tuple)):
                return list(arg) if expr.func.id == "list" else tuple(arg)
        return UNKNOWN

    def invalidate(name):
        existing = env.get(name)
        if isinstance(existing, list):
            existing[:] = [UNKNOWN]
        env[name] = UNKNOWN

    def process(statements):
        for stmt in statements:
            if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                if stmt.value is None:
                    continue
                assigned = value(stmt.value)
                for target in (
                    stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
                ):
                    if isinstance(target, ast.Name):
                        env[target.id] = assigned
                    elif isinstance(target, ast.Subscript) and isinstance(
                        target.value, ast.Name
                    ):
                        invalidate(target.value.id)
            elif isinstance(stmt, ast.AugAssign) and isinstance(stmt.target, ast.Name):
                current, extra = env.get(stmt.target.id), value(stmt.value)
                if (
                    isinstance(stmt.op, ast.Add)
                    and isinstance(current, (tuple, list))
                    and isinstance(extra, (tuple, list))
                ):
                    if isinstance(current, list):
                        current.extend(extra)
                    else:
                        env[stmt.target.id] = current + tuple(extra)
                else:
                    invalidate(stmt.target.id)
            elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
                call = stmt.value
                if not isinstance(call.func, ast.Attribute) or not isinstance(
                    call.func.value, ast.Name
                ):
                    continue
                name, method = call.func.value.id, call.func.attr
                target = env.get(name)
                if not isinstance(target, list):
                    continue
                args = [value(arg) for arg in call.args]
                if method == "append" and len(args) == 1:
                    target.append(args[0])
                elif (
                    method == "extend"
                    and len(args) == 1
                    and isinstance(args[0], (tuple, list))
                ):
                    target.extend(args[0])
                elif method == "insert" and len(args) == 2 and isinstance(args[0], int):
                    target.insert(*args)
                elif method == "reverse" and not args:
                    target.reverse()
                elif method == "clear" and not args:
                    target.clear()
                else:
                    invalidate(name)
            elif isinstance(stmt, ast.If):
                condition = value(stmt.test)
                if condition is not UNKNOWN:
                    process(stmt.body if condition else stmt.orelse)
                else:
                    for node in ast.walk(stmt):
                        if isinstance(node, ast.Name) and isinstance(
                            node.ctx, (ast.Store, ast.Del)
                        ):
                            invalidate(node.id)
                        elif (
                            isinstance(node, ast.Call)
                            and isinstance(node.func, ast.Attribute)
                            and isinstance(node.func.value, ast.Name)
                        ):
                            invalidate(node.func.value.id)
            elif isinstance(
                stmt, (ast.Try, ast.TryStar, ast.For, ast.While, ast.With, ast.Match)
            ):
                for node in ast.walk(stmt):
                    if isinstance(node, ast.Name) and node.id == "urlpatterns":
                        invalidate(node.id)
                        break

    process(module.body)
    patterns = env.get("urlpatterns", UNKNOWN)
    if not isinstance(patterns, (tuple, list)):
        return [], False
    return [item for item in patterns if isinstance(item, Site)], all(
        isinstance(item, Site) for item in patterns
    )


def _edge_kind(edge):
    return edge["kind"].removeprefix("possible_")


def _matcher(pattern):
    # Parameter *names* don't distinguish matching requests. Backreferences
    # depend on names, so compare those regexes literally.

    if "(?P=" not in pattern and "(?(" not in pattern:
        pattern = re.sub(r"\(\?P<\w+>", "(?:", pattern)
    return re.sub(r"<(?:(\w+):)?\w+>", lambda m: "<" + (m[1] or "str") + ">", pattern)


def apply_url_order(trees, declarations, include_targets=None, *, project_root=None):
    if not declarations:
        return
    by_site = defaultdict(list)
    groups = {}
    parts = {}
    for i, declaration in enumerate(declarations):
        file, node = declaration["file"], declaration["node"]
        groups.setdefault(file, declaration["group"])
        grouped = defaultdict(list)
        for edge in declaration["edges"]:
            kind = _edge_kind(edge)
            if (
                kind.startswith(("defines_", "handles_"))
                or kind == "served_by_framework"
            ):
                pattern = edge.get("pattern")
                if isinstance(pattern, str):
                    grouped[pattern.lstrip("/")].append(edge)
        for pattern, edges in grouped.items():
            key = (i, pattern)
            parts[key] = edges
            by_site[Site.at(file, node)].append(key)

    def match_key(key):
        pattern = key[1]
        if "{dynamic}" in pattern or any(
            edge.get("pattern_uncertain") for edge in parts[key]
        ):
            return "unknown", key
        return "known", _matcher(pattern)

    includes = {
        Site.at(file, call): (child, call)
        for (file, call), child in (include_targets or {}).items()
    }
    all_sites = set(by_site) | set(includes)
    children = {child for child, _ in includes.values()}
    files = {site.file for site in all_sites}
    orders = {
        file: _urlpatterns(file, trees[file], all_sites)
        for file in files
        if file in trees
    }
    for entries in by_site.values():
        entries.sort(key=lambda entry: declarations[entry[0]].get("suborder", ()))

    def traversal(file, mount, active):
        if file in active or file not in orders:
            return [], False
        ordered, certain = orders[file]
        seq = []
        for site in ordered:
            seq.extend(
                part
                for part in by_site.get(site, ())
                if not mount or part[1].startswith(mount)
            )
            if site in includes:
                child, call = includes[site]
                route = (
                    call.args[0]
                    if call.args
                    else next(
                        (kw.value for kw in call.keywords if kw.arg == "route"), None
                    )
                )
                if not isinstance(route, ast.Constant) or not isinstance(
                    route.value, str
                ):
                    certain = False
                    continue
                nested, child_certain = traversal(
                    child, mount + route.value.lstrip("/"), active | {file}
                )
                seq.extend(nested)
                certain &= child_certain
        return seq, certain

    # A declaration can be mounted from more than one independent URLconf.
    # Only declare it unreachable when every known ordering agrees.
    decisions = defaultdict(list)
    for root in sorted(files - children or files):
        sequence, certain = traversal(root, "", set())
        label = groups.get(
            root,
            root.relative_to(project_root).as_posix()
            if project_root and root.is_relative_to(project_root)
            else root.name,
        )
        unique = list(dict.fromkeys(sequence))
        by_pattern = defaultdict(list)
        for rank, key in enumerate(unique, 1):
            by_pattern[match_key(key)].append((key, rank))
        for matches in by_pattern.values():
            first = matches[0][0]
            leader = declarations[first[0]]
            uncertain_match = bool(leader.get("suborder")) and all(
                edge["kind"].startswith("possible_") for edge in parts[first]
            )
            for key, rank in matches:
                winner = first if key != first else None
                ambiguous = len(matches) > 1 and (not certain or uncertain_match)
                decisions[key].append(
                    (
                        label,
                        rank if certain else None,
                        None if ambiguous else winner,
                        ambiguous,
                    )
                )

    collisions = defaultdict(list)
    for key in parts:
        definition = declarations[key[0]]
        collisions[definition["group"], match_key(key)].append(key)
    for colliding in collisions.values():
        missing = [key for key in colliding if not decisions[key]]
        for key in missing:
            if len(colliding) > 1:
                decisions[key].append((declarations[key[0]]["group"], None, None, True))
        # Same nominal group across independent files with no shared traversal.
        if len({declarations[key[0]]["file"] for key in colliding}) > 1:
            root_sets = [
                {d[0] for d in decisions[key] if d[1] is not None} for key in colliding
            ]
            if not (set.intersection(*root_sets) if root_sets else set()):
                for key in colliding:
                    decisions[key].append(
                        (declarations[key[0]]["group"], None, None, True)
                    )

    for key, edges in parts.items():
        outcomes = decisions[key]
        if not outcomes:
            continue
        winners = {item[2] for item in outcomes}
        ambiguous = any(item[3] for item in outcomes) or len(winners) > 1
        winner = next(iter(winners)) if len(winners) == 1 and not ambiguous else None
        ranks = {(item[0], item[1]) for item in outcomes}
        if winner is not None:
            prev = declarations[winner[0]]
            evidence = next(
                (e for e in parts[winner] if _edge_kind(e).startswith("defines_")), {}
            )
            relpath = evidence.get("path") or groups.get(
                prev["file"], prev["file"].name
            )
            line = evidence.get("line") or prev["node"].lineno
        for edge in edges:
            if len(ranks) == 1:
                group, rank = next(iter(ranks))
                if rank is not None:
                    edge.update(django_group=group, django_order=rank)
            original = edge["kind"]
            kind = _edge_kind(edge)
            if winner is not None:
                edge.update(
                    declared_kind=original,
                    reachable=False,
                    shadowed_by={"path": relpath, "line": line},
                )
                if kind.startswith("defines_"):
                    edge["kind"] = "shadowed_route"
                else:
                    edge["kind"] = "shadowed_" + kind
                if (
                    kind.startswith(("handles_", "defines_"))
                    and kind != "defines_route"
                ):
                    edge["http_method"] = kind.split("_", 1)[1].upper()
            elif ambiguous and kind.startswith(("defines_", "handles_")):
                edge.update(
                    kind="possible_" + kind, confidence="low", declared_kind=original
                )
