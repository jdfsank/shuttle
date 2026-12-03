"""HTTP-method guards that Django applies around a class-based view."""

from __future__ import annotations

import ast

KNOWN_HTTP_GUARDS = {
    "django.views.decorators.http.require_GET": {"GET"},
    "django.views.decorators.http.require_POST": {"POST"},
    "django.views.decorators.http.require_safe": {"GET", "HEAD"},
}


def _argument(call, position, name):
    if position < len(call.args):
        return call.args[position]
    return next((kw.value for kw in call.keywords if kw.arg == name), None)


def _restriction(resolver, file, expr, scope, before, seen):
    """Yield a verb set for a known restriction, or None for its dynamic list."""
    if isinstance(expr, (ast.Tuple, ast.List)):
        for item in expr.elts:
            yield from _restriction(resolver, file, item, scope, before, seen)
        return
    subject = expr.func if isinstance(expr, ast.Call) else expr
    symbol = resolver._resolve_base(file, subject)
    if isinstance(symbol, str):
        if symbol in KNOWN_HTTP_GUARDS:
            yield KNOWN_HTTP_GUARDS[symbol]
            return
        if symbol == "django.views.decorators.http.require_http_methods" and isinstance(
            expr, ast.Call
        ):
            value = _argument(expr, 0, "request_method_list")
            verbs = (
                resolver._constant(value, file, scope, limit_line=before)
                if value
                else None
            )
            yield (
                set(verbs)
                if isinstance(verbs, (list, set, tuple))
                and all(isinstance(v, str) for v in verbs)
                else None
            )
            return
    if isinstance(expr, (ast.Name, ast.Attribute)) and isinstance(symbol, tuple):
        owner_file, name = symbol
        marker = (owner_file, name)
        if marker in seen:
            return
        binding = resolver._module_binding(
            owner_file, name, before=before if owner_file == file else None
        )
        if (
            isinstance(binding, (ast.Assign, ast.AnnAssign))
            and binding.value is not None
        ):
            yield from _restriction(
                resolver,
                owner_file,
                binding.value,
                None,
                binding.lineno,
                seen | {marker},
            )


def _guard_limits(resolver, file, scope, node, method, *, class_level, universe):
    certain, possible = universe, universe
    for d in node.decorator_list:
        if (
            not isinstance(d, ast.Call)
            or resolver._resolve_base(file, d.func)
            != "django.utils.decorators.method_decorator"
        ):
            continue
        conditional = False
        if class_level:
            name = _argument(d, 1, "name")
            if name is None:
                continue
            target = resolver._constant(name, file, limit_line=d.lineno)
            if isinstance(target, str) and target != method:
                continue
            conditional = not isinstance(target, str)
        decorator = _argument(d, 0, "decorator")
        if decorator is None:
            continue
        for guard in _restriction(resolver, file, decorator, scope, d.lineno, set()):
            if guard is None:
                certain = set()
            else:
                certain = certain & guard
                if not conditional:
                    possible = possible & guard
    return certain, possible


def _calls_parent_dispatch(node):
    return any(
        isinstance(item, ast.Call)
        and isinstance(item.func, ast.Attribute)
        and item.func.attr == "dispatch"
        and isinstance(item.func.value, ast.Call)
        and isinstance(item.func.value.func, ast.Name)
        and item.func.value.func.id == "super"
        for item in ast.walk(node)
    )


def apply_method_guards(resolver, mro, actions, methods):
    """Intersect dispatch and handler guards after resolving each URL's initkwargs."""
    universe = {v.upper() for v in methods}
    classes = [
        (ref, resolver._class_definition(ref)) for ref in mro if isinstance(ref, tuple)
    ]
    classes = [(ref, cls) for ref, cls in classes if cls is not None]
    if not any(
        any(
            isinstance(decorator, ast.Call)
            and resolver._resolve_base(file, decorator.func)
            == "django.utils.decorators.method_decorator"
            for decorator in item.decorator_list
        )
        for (file, _), cls in classes
        for item in ast.walk(cls)
        if isinstance(item, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
    ):
        return actions

    certain, possible = universe, universe
    for (file, name), cls in reversed(classes):
        records, may_inherit = resolver._binding_candidates((file, name)).get(
            "dispatch", ([], True)
        )
        options = [(certain, possible)] if may_inherit else []
        for node, _ in records:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                options.append((set(), universe))
                continue
            allow, maybe = _guard_limits(
                resolver,
                file,
                name,
                node,
                "dispatch",
                class_level=False,
                universe=universe,
            )
            if _calls_parent_dispatch(node):
                allow, maybe = allow & certain, maybe & possible
            options.append((allow, maybe))
        if options:
            certain = set.intersection(*(v[0] for v in options))
            possible = set.union(*(v[1] for v in options))
        allow, maybe = _guard_limits(
            resolver, file, None, cls, "dispatch", class_level=True, universe=universe
        )
        certain, possible = certain & allow, possible & maybe

    result = []
    for action in actions:
        allow, maybe = certain, possible
        name = action.attribute or action.name
        for (file, owner), cls in classes:
            yes, perhaps = _guard_limits(
                resolver, file, None, cls, name, class_level=True, universe=universe
            )
            allow, maybe = allow & yes, maybe & perhaps
            if file == action.file and owner == action.owner:
                node = next(
                    (
                        n
                        for n in ast.walk(cls)
                        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and n.lineno == action.line
                    ),
                    None,
                )
                if node is not None:
                    yes, perhaps = _guard_limits(
                        resolver,
                        file,
                        owner,
                        node,
                        name,
                        class_level=False,
                        universe=universe,
                    )
                    allow, maybe = allow & yes, maybe & perhaps
                break
        if action.method in maybe:
            result.append(
                action if action.method in allow else action._replace(confidence="low")
            )
    return result


def url_guard_policy(resolver, file, decorator, methods):
    """The outer URL wrapper runs before either class dispatch or a function."""
    guards = list(
        _restriction(resolver, file, decorator, None, decorator.lineno, set())
    )
    if not guards:
        return None
    certain, possible = set(methods), set(methods)
    for guard in guards:
        if guard is None:
            certain.clear()
        else:
            certain &= guard
            possible &= guard
    return certain, possible
