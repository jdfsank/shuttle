"""Conservative static inference for Django REST Framework router actions."""

from __future__ import annotations

import ast
import operator
from pathlib import Path
from typing import NamedTuple, TypeAlias

from .django_guards import apply_method_guards

ClassRef: TypeAlias = tuple[Path, str] | str


class Action(NamedTuple):
    name: str
    method: str
    suffix: str
    file: Path | None
    owner: str | None
    confidence: str
    line: int | None = None
    attribute: str | None = None
    callback_order: tuple[int, str] | None = None


HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}
DEFAULT_HTTP_METHOD_NAMES = [
    "get",
    "post",
    "put",
    "patch",
    "delete",
    "head",
    "options",
    "trace",
]
STATIC_UNKNOWN = object()
STATIC_NON_NULL = object()
INHERIT_METADATA = object()
ACTION_METHODS = {
    "list": ("GET", ""),
    "create": ("POST", ""),
    "retrieve": ("GET", "{lookup}/"),
    "update": ("PUT", "{lookup}/"),
    "partial_update": ("PATCH", "{lookup}/"),
    "destroy": ("DELETE", "{lookup}/"),
}
VIEWSET_ACTIONS = {
    "ModelViewSet": set(ACTION_METHODS),
    "ReadOnlyModelViewSet": {"list", "retrieve"},
}
VIEWSET_BASES = {"ViewSet", "GenericViewSet"}
MIXIN_ACTIONS = {
    "ListModelMixin": {"list"},
    "CreateModelMixin": {"create"},
    "RetrieveModelMixin": {"retrieve"},
    "UpdateModelMixin": {"update", "partial_update"},
    "DestroyModelMixin": {"destroy"},
}
EXTERNAL_BASES = {
    "django.views.View": ("django.views.generic.base.View",),
    "django.views.generic.View": ("django.views.generic.base.View",),
    "rest_framework.viewsets.ModelViewSet": (
        "rest_framework.mixins.CreateModelMixin",
        "rest_framework.mixins.RetrieveModelMixin",
        "rest_framework.mixins.UpdateModelMixin",
        "rest_framework.mixins.DestroyModelMixin",
        "rest_framework.mixins.ListModelMixin",
        "rest_framework.viewsets.GenericViewSet",
    ),
    "rest_framework.viewsets.ReadOnlyModelViewSet": (
        "rest_framework.mixins.RetrieveModelMixin",
        "rest_framework.mixins.ListModelMixin",
        "rest_framework.viewsets.GenericViewSet",
    ),
    "rest_framework.viewsets.GenericViewSet": (
        "rest_framework.viewsets.ViewSetMixin",
        "rest_framework.generics.GenericAPIView",
    ),
    "rest_framework.viewsets.ViewSet": (
        "rest_framework.viewsets.ViewSetMixin",
        "rest_framework.views.APIView",
    ),
    "rest_framework.generics.GenericAPIView": ("rest_framework.views.APIView",),
    "rest_framework.views.APIView": ("django.views.generic.base.View",),
    "django.views.generic.base.View": ("builtins.object",),
    "rest_framework.viewsets.ViewSetMixin": ("builtins.object",),
    **{f"rest_framework.mixins.{name}": ("builtins.object",) for name in MIXIN_ACTIONS},
}


class DRFResolver:
    def __init__(
        self,
        root: Path,
        trees: dict[Path, ast.Module],
        aliases: dict[Path, dict[str, tuple[str, str]]],
        external_aliases: dict[Path, dict[str, str]],
        external_module_aliases: dict[Path, dict[str, str]],
    ) -> None:
        self.root = root
        self.trees = trees
        self.aliases = aliases
        self.external_aliases = external_aliases
        self.external_module_aliases = external_module_aliases
        self._scope_cache: dict[
            tuple[Path, str | None, int | None], dict[str, object]
        ] = {}
        self._module_class_writes_done: set[tuple[Path, str]] = set()
        self._resolving_subscripts: set[ClassRef] = set()

    def _dotted_name(self, expression: ast.AST) -> str:
        if isinstance(expression, ast.Name):
            return expression.id
        if isinstance(expression, ast.Attribute):
            prefix = self._dotted_name(expression.value)
            return f"{prefix}.{expression.attr}" if prefix else expression.attr
        return ""

    def _class_definition(self, reference: ClassRef) -> ast.ClassDef | None:
        if isinstance(reference, str):
            return None
        file, name = reference
        tree = self.trees.get(file)
        if not tree:
            return None
        return next(
            (
                item
                for item in tree.body
                if isinstance(item, ast.ClassDef) and item.name == name
            ),
            None,
        )

    def _resolve_base(self, file: Path, expression: ast.AST) -> ClassRef:
        if isinstance(expression, ast.Subscript):
            return self._parameterized_origin(file, expression, set())
        return self._resolve_symbol(
            file, self._dotted_name(expression), expression.lineno, set()
        )

    def _parameterized_origin(
        self, file: Path, subscript: ast.Subscript, active: set
    ) -> ClassRef:
        """Standard generic aliases preserve the origin in a subclass's MRO."""
        origin = self._resolve_symbol(
            file, self._dotted_name(subscript.value), subscript.lineno, active
        )
        if not origin or origin in self._resolving_subscripts:
            return ""
        self._resolving_subscripts.add(origin)
        try:
            for ref in self._mro(origin) or ():
                if ref in {
                    "typing.Generic",
                    "typing.Protocol",
                    "typing_extensions.Protocol",
                    "rest_framework.generics.GenericAPIView",
                }:
                    return origin
                if isinstance(ref, str):
                    continue
                cls = self._class_definition(ref)
                if not cls:
                    continue
                if any(
                    k.arg == "metaclass"
                    and self._external_name(ref[0], self._dotted_name(k.value))
                    not in {"type", "abc.ABCMeta"}
                    for k in cls.keywords
                ):
                    return ""
                override = self._bindings(ref).get("__class_getitem__")
                if override is not None:
                    if isinstance(override, ast.FunctionDef):
                        body = [
                            stmt
                            for stmt in override.body
                            if not (
                                isinstance(stmt, ast.Expr)
                                and isinstance(stmt.value, ast.Constant)
                                and isinstance(stmt.value.value, str)
                            )
                        ]
                        params = [*override.args.posonlyargs, *override.args.args]
                        if (
                            len(body) == 1
                            and isinstance(body[0], ast.Return)
                            and isinstance(body[0].value, ast.Name)
                            and params
                            and body[0].value.id == params[0].arg
                        ):
                            return origin
                    return ""
                if getattr(cls, "type_params", ()):
                    return origin
            return ""
        finally:
            self._resolving_subscripts.remove(origin)

    def _resolve_symbol(
        self, file: Path, dotted: str, before: int | None, active: set
    ) -> ClassRef:
        """Follow actual class aliases at their assignment, not the final value of the name."""
        marker = (file, dotted, before)
        if not dotted or marker in active:
            return ""
        active = {*active, marker}
        head, _, tail = dotted.partition(".")
        binding = self._module_binding(file, head, before=before)
        if (
            isinstance(binding, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and not tail
        ):
            return file, head
        if isinstance(binding, (ast.Assign, ast.AnnAssign)):
            target = self._assignment_value(binding)
            if isinstance(target, ast.Subscript) and not tail:
                return self._parameterized_origin(file, target, active)
            if isinstance(target, (ast.Name, ast.Attribute)):
                original = ".".join(filter(None, (self._dotted_name(target), tail)))
                return self._resolve_symbol(file, original, binding.lineno, active)
            return file, dotted

        local_import = self.aliases.get(file, {}).get(head)
        if local_import:
            module, imported_name = local_import
            target = self.root / module
            if not tail:
                if imported_name:
                    return self._resolve_symbol(target, imported_name, None, active)
                return target, ""
            if imported_name and target.name == "__init__.py":
                submodule = target.parent / imported_name
                for candidate in (
                    submodule.with_suffix(".py"),
                    submodule / "__init__.py",
                ):
                    if candidate in self.trees:
                        return self._resolve_symbol(candidate, tail, None, active)
            if not imported_name:
                return self._resolve_symbol(
                    target, tail.rsplit(".", 1)[-1], None, active
                )
        if head in self.external_aliases.get(
            file, {}
        ) or head in self.external_module_aliases.get(file, {}):
            return self._external_name(file, dotted)
        return (file, dotted) if not tail and binding is not None else dotted

    def _external_name(self, file: Path, dotted: str) -> str:
        head, _, tail = dotted.partition(".")
        module = self.external_aliases.get(file, {}).get(head) or (
            self.external_module_aliases.get(file, {}).get(head)
        )
        return ".".join(filter(None, (module or head, tail)))

    def _external_kind(self, reference: ClassRef) -> tuple[str, set[str]] | None:
        if not isinstance(reference, str):
            return None
        module, _, name = reference.rpartition(".")
        if module == "rest_framework.viewsets":
            if name in VIEWSET_ACTIONS:
                return "viewset", set(VIEWSET_ACTIONS[name])
            if name in VIEWSET_BASES:
                return "viewset", set()
        if module == "rest_framework.mixins" and name in MIXIN_ACTIONS:
            return "mixin", set(MIXIN_ACTIONS[name])
        return None

    def _mro(
        self, reference: ClassRef, active: set[ClassRef] | None = None
    ) -> list[ClassRef] | None:
        active = active or set()
        if reference in active:
            return None
        if isinstance(reference, str):
            external_bases = EXTERNAL_BASES.get(reference)
            if external_bases is None:
                return [reference]
            bases = list(external_bases)
        else:
            cls = self._class_definition(reference)
            if not cls:
                return None
            bases = [self._resolve_base(reference[0], base) for base in cls.bases]
        active = {*active, reference}
        base_mros: list[list[ClassRef]] = []
        for base in bases:
            linearized = self._mro(base, active)
            if linearized is None:
                return None
            base_mros.append(linearized)

        sequences = [list(items) for items in base_mros] + [list(bases)]
        result = [reference]
        while any(sequences):
            sequences = [sequence for sequence in sequences if sequence]
            candidate = next(
                (
                    sequence[0]
                    for sequence in sequences
                    if all(sequence[0] not in other[1:] for other in sequences)
                ),
                None,
            )
            if candidate is None:
                return None
            result.append(candidate)
            for sequence in sequences:
                if sequence[0] == candidate:
                    sequence.pop(0)
        return result

    def _bindings(
        self, reference: ClassRef, *, before: int | None = None
    ) -> dict[str, ast.AST]:
        candidates = self._binding_candidates(reference, before=before)
        return {
            name: options[0][0]
            for name, (options, _may_be_absent) in candidates.items()
            if options
        }

    def _binding_candidates(
        self, reference: ClassRef, *, before: int | None = None
    ) -> dict[str, tuple[list[tuple[ast.AST, bool]], bool]]:
        cls = self._class_definition(reference)
        if not cls:
            return {}
        file, scope = reference
        result: dict[str, tuple[list[tuple[ast.AST, bool]], bool]] = {}

        def copy_bindings(bindings):
            return {
                name: (list(options), may_be_absent)
                for name, (options, may_be_absent) in bindings.items()
            }

        def bind(statement: ast.stmt, bindings) -> None:
            if isinstance(
                statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
            ):
                bindings[statement.name] = ([(statement, False)], False)
            elif isinstance(statement, (ast.Assign, ast.AnnAssign)):
                if isinstance(statement, ast.AnnAssign) and statement.value is None:
                    return
                targets = (
                    statement.targets
                    if isinstance(statement, ast.Assign)
                    else [statement.target]
                )
                for target in targets:
                    if isinstance(target, ast.Name):
                        bindings[target.id] = ([(statement, False)], False)

        def merge_branches(left, right):
            merged = {}
            for name in left.keys() | right.keys():
                left_record = left.get(name)
                right_record = right.get(name)
                left_options = left_record[0] if left_record else []
                right_options = right_record[0] if right_record else []
                identical = (
                    bool(left_options)
                    and len(left_options) == len(right_options)
                    and all(
                        left_node is right_node and left_uncertain == right_uncertain
                        for (left_node, left_uncertain), (
                            right_node,
                            right_uncertain,
                        ) in zip(left_options, right_options)
                    )
                    and bool(left_record and left_record[1])
                    == bool(right_record and right_record[1])
                )
                if identical:
                    merged[name] = (list(left_options), bool(left_record[1]))
                    continue

                options: list[tuple[ast.AST, bool]] = []
                for node, _uncertain in left_options + right_options:
                    if not any(existing is node for existing, _ in options):
                        options.append((node, True))
                may_be_absent = (
                    left_record is None
                    or right_record is None
                    or bool(left_record and left_record[1])
                    or bool(right_record and right_record[1])
                )
                merged[name] = (options, may_be_absent)
            return merged

        def execute(statements: list[ast.stmt], bindings):
            for statement in statements:
                if before is not None and statement.lineno >= before:
                    break
                if isinstance(statement, ast.If):
                    condition = self._constant(
                        statement.test,
                        file,
                        scope,
                        limit_line=statement.lineno,
                    )
                    if condition is STATIC_UNKNOWN:
                        left = execute(statement.body, copy_bindings(bindings))
                        right = execute(statement.orelse, copy_bindings(bindings))
                        bindings = merge_branches(left, right)
                    else:
                        branch = statement.body if bool(condition) else statement.orelse
                        bindings = execute(branch, bindings)
                    continue
                bind(statement, bindings)
            return bindings

        return execute(cls.body, result)

    def _lookup(
        self,
        mro: list[ClassRef],
        name: str,
        active: set[tuple[ClassRef, str]] | None = None,
    ) -> tuple[ClassRef, ast.AST | None] | None:
        active = active or set()
        for reference in mro:
            external = self._external_kind(reference)
            if external and external[0] == "mixin" and name in external[1]:
                return reference, None
            binding = self._bindings(reference).get(name)
            if binding is not None:
                if isinstance(binding, (ast.Assign, ast.AnnAssign)):
                    marker = (reference, name)
                    if marker not in active:
                        resolved = self._resolve_callable_alias(
                            reference, binding, {*active, marker}
                        )
                        if resolved is not None:
                            return resolved
                return reference, binding
        return None

    def _lookup_all(
        self,
        mro: list[ClassRef],
        name: str,
        active: set[tuple[ClassRef, str]] | None = None,
    ) -> list[tuple[ClassRef, ast.AST | None, bool]]:
        active = active or set()
        found: list[tuple[ClassRef, ast.AST | None, bool]] = []
        fallthrough_uncertain = False
        for reference in mro:
            external = self._external_kind(reference)
            if external and external[0] == "mixin" and name in external[1]:
                found.append((reference, None, fallthrough_uncertain))
                return found

            binding_state = self._binding_candidates(reference).get(name)
            if not binding_state:
                continue
            options, may_be_absent = binding_state
            for node, branch_uncertain in options:
                resolved = None
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    resolved = (reference, node)
                elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                    marker = (reference, name)
                    if marker not in active:
                        resolved = self._resolve_callable_alias(
                            reference, node, {*active, marker}
                        )
                if resolved is not None:
                    found.append(
                        (
                            resolved[0],
                            resolved[1],
                            fallthrough_uncertain or branch_uncertain,
                        )
                    )
            if not may_be_absent:
                return found
            fallthrough_uncertain = True
        return found

    def _module_binding(
        self, file: Path, name: str, *, before: int | None = None
    ) -> ast.AST | None:
        tree = self.trees.get(file)
        if not tree:
            return None
        for item in reversed(tree.body):
            if before is not None and item.lineno >= before:
                continue
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if item.name == name:
                    return item
            elif isinstance(item, (ast.Assign, ast.AnnAssign)):
                if isinstance(item, ast.AnnAssign) and item.value is None:
                    continue
                targets = (
                    item.targets if isinstance(item, ast.Assign) else [item.target]
                )
                if any(
                    isinstance(target, ast.Name) and target.id == name
                    for target in targets
                ):
                    return item
        return None

    def _module_callable(
        self, file: Path, name: str, active: set[tuple[ClassRef, str]]
    ) -> tuple[ClassRef, ast.AST | None] | None:
        reference: ClassRef = (file, "")
        marker = (reference, name)
        if marker in active:
            return None
        active = {*active, marker}
        imported = self.aliases.get(file, {}).get(name)
        if imported and imported[1]:
            target = self.root / imported[0]
            return self._module_callable(target, imported[1], active)
        if name in self.external_aliases.get(file, {}):
            return None

        binding = self._module_binding(file, name)
        if isinstance(binding, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return reference, binding
        if isinstance(binding, (ast.Assign, ast.AnnAssign)):
            resolved = self._resolve_callable_alias(reference, binding, active)
            if resolved is not None:
                return resolved
        return None

    def _resolve_callable_alias(
        self,
        owner: ClassRef,
        binding: ast.AST,
        active: set[tuple[ClassRef, str]],
    ) -> tuple[ClassRef, ast.AST | None] | None:
        expression = self._assignment_value(binding)
        if isinstance(expression, ast.Name):
            if isinstance(owner, tuple) and owner[1]:
                # A class-body alias captures the value already bound at its
                # assignment, before any later definition with the same name.
                local = self._bindings(owner, before=binding.lineno).get(expression.id)
                if isinstance(local, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    return owner, local
                if isinstance(local, (ast.Assign, ast.AnnAssign)):
                    return self._resolve_callable_alias(owner, local, active)
                if local is not None:
                    return None
                return self._module_callable(owner[0], expression.id, active)
            if isinstance(owner, tuple):
                return self._module_callable(owner[0], expression.id, active)
            return None

        if isinstance(expression, ast.Attribute):
            if not isinstance(owner, tuple):
                return None
            target_owner = self._resolve_base(owner[0], expression.value)
            if isinstance(target_owner, tuple):
                if target_owner[1]:
                    mro = self._mro(target_owner)
                    found = self._lookup(mro, expression.attr, active) if mro else None
                    if found:
                        reference, target = found
                        if target is None:
                            return found
                        if isinstance(target, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            return found
                        if isinstance(target, (ast.Assign, ast.AnnAssign)):
                            if (reference, expression.attr) in active:
                                return None
                            return self._resolve_callable_alias(
                                reference, target, active
                            )
                    return None
                return self._module_callable(target_owner[0], expression.attr, active)
            if isinstance(target_owner, str):
                mro = self._mro(target_owner)
                found = self._lookup(mro, expression.attr, active) if mro else None
                if found and found[1] is None:
                    return found
            return None
        return None

    def _assignment_value(self, node: ast.AST) -> ast.AST | None:
        if isinstance(node, ast.Assign):
            return node.value
        if isinstance(node, ast.AnnAssign):
            return node.value
        return None

    def _scope_constant(
        self,
        file: Path,
        scope: str | None,
        name: str,
        active: set[tuple[Path, str | None, str]] | None = None,
        limit_line: int | None = None,
    ) -> object:
        key = (file, scope, name)
        cache_key = (file, scope, limit_line)
        cached = self._scope_cache.get(cache_key)
        if cached is not None:
            return cached.get(name, STATIC_UNKNOWN)
        active = active or set()
        if key in active:
            return STATIC_UNKNOWN
        active = {*active, key}
        tree = self.trees.get(file)
        statements: list[ast.stmt] = tree.body if tree else []
        if scope:
            cls = self._class_definition((file, scope))
            if not cls:
                return STATIC_UNKNOWN
            statements = cls.body

        environment: dict[str, object] = {}
        pending = list(reversed(statements))
        while pending:
            statement = pending.pop()
            if limit_line is not None and statement.lineno >= limit_line:
                break
            if isinstance(statement, ast.If):
                condition = self._constant(
                    statement.test, file, scope, active, environment, statement.lineno
                )
                if condition is not STATIC_UNKNOWN and condition is not STATIC_NON_NULL:
                    pending.extend(
                        reversed(statement.body if condition else statement.orelse)
                    )
                    continue
            if isinstance(statement, ast.ClassDef):
                environment[statement.name] = STATIC_NON_NULL
            elif isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                environment[statement.name] = STATIC_UNKNOWN
            elif isinstance(statement, (ast.Assign, ast.AnnAssign)):
                expression = self._assignment_value(statement)
                if expression is None:
                    continue
                value = self._constant(
                    expression,
                    file,
                    scope,
                    active,
                    environment,
                    statement.lineno,
                )
                targets = (
                    statement.targets
                    if isinstance(statement, ast.Assign)
                    else [statement.target]
                )
                for target in targets:
                    self._assign_static_target(
                        target,
                        value,
                        file,
                        scope,
                        active,
                        environment,
                        statement.lineno,
                    )
            elif isinstance(statement, ast.AugAssign):
                self._augment_static_target(
                    statement.target,
                    statement.op,
                    statement.value,
                    file,
                    scope,
                    active,
                    environment,
                    statement.lineno,
                )
            elif isinstance(statement, ast.Delete):
                for target in statement.targets:
                    self._delete_static_target(
                        target,
                        file,
                        scope,
                        active,
                        environment,
                        statement.lineno,
                    )
            elif isinstance(statement, ast.Expr) and isinstance(
                statement.value, ast.Call
            ):
                self._mutate_static_target(
                    statement.value, file, scope, active, environment, statement.lineno
                )
            elif isinstance(
                statement,
                (
                    ast.If,
                    ast.For,
                    ast.AsyncFor,
                    ast.While,
                    ast.Try,
                    ast.TryStar,
                    ast.With,
                    ast.AsyncWith,
                    ast.Match,
                ),
            ):
                for target_name in self._nested_mutations(statement):
                    self._invalidate_aliases(environment, target_name)

        self._scope_cache[cache_key] = environment
        if scope and limit_line is None:
            self._apply_module_class_writes(file, scope, environment)
        return environment.get(name, STATIC_UNKNOWN)

    def _class_attribute_name(
        self, expression: ast.expr, class_name: str
    ) -> str | None:
        while isinstance(expression, ast.Subscript):
            expression = expression.value
        if (
            isinstance(expression, ast.Attribute)
            and isinstance(expression.value, ast.Name)
            and expression.value.id == class_name
        ):
            return expression.attr
        return None

    def _conditional_class_writes(
        self, statement: ast.stmt, class_name: str
    ) -> set[str]:
        attributes: set[str] = set()

        def note_target(target: ast.expr) -> None:
            name = self._class_attribute_name(target, class_name)
            if name:
                attributes.add(name)

        class WriteVisitor(ast.NodeVisitor):
            def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
                return

            def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
                return

            def visit_ClassDef(self, node: ast.ClassDef) -> None:
                return

            def visit_Lambda(self, node: ast.Lambda) -> None:
                return

            def visit_Assign(self, node: ast.Assign) -> None:
                for target in node.targets:
                    note_target(target)
                self.generic_visit(node.value)

            def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
                note_target(node.target)
                if node.value:
                    self.generic_visit(node.value)

            def visit_AugAssign(self, node: ast.AugAssign) -> None:
                note_target(node.target)
                self.generic_visit(node.value)

            def visit_Delete(self, node: ast.Delete) -> None:
                for target in node.targets:
                    note_target(target)

            def visit_Call(self, node: ast.Call) -> None:
                if isinstance(node.func, ast.Attribute) and node.func.attr not in {
                    "copy",
                    "count",
                    "index",
                }:
                    note_target(node.func.value)
                self.generic_visit(node)

        WriteVisitor().visit(statement)
        return attributes

    def _apply_module_class_writes(
        self, file: Path, class_name: str, environment: dict[str, object]
    ) -> None:
        identity = (file, class_name)
        if identity in self._module_class_writes_done:
            return
        self._module_class_writes_done.add(identity)
        tree = self.trees.get(file)
        cls = self._class_definition(identity)
        if not tree or not cls:
            return

        def apply_target(target: ast.expr, value: object, line: int) -> None:
            attribute = self._class_attribute_name(target, class_name)
            if attribute is None:
                return
            if isinstance(target, ast.Attribute):
                environment[attribute] = value
            elif isinstance(target, ast.Subscript):
                synthetic = ast.Subscript(
                    value=ast.Name(id=attribute, ctx=ast.Load()),
                    slice=target.slice,
                    ctx=ast.Store(),
                )
                self._assign_static_target(
                    synthetic,
                    value,
                    file,
                    class_name,
                    set(),
                    environment,
                    line,
                )

        for statement in tree.body:
            if statement.lineno <= cls.lineno:
                continue
            if isinstance(statement, (ast.Assign, ast.AnnAssign)):
                expression = self._assignment_value(statement)
                if expression is None:
                    continue
                value = self._constant(expression, file, None)
                targets = (
                    statement.targets
                    if isinstance(statement, ast.Assign)
                    else [statement.target]
                )
                for target in targets:
                    apply_target(target, value, statement.lineno)
                continue
            if isinstance(statement, ast.AugAssign):
                attribute = self._class_attribute_name(statement.target, class_name)
                if attribute:
                    surrogate = ast.Name(id=attribute, ctx=ast.Store())
                    self._augment_static_target(
                        surrogate,
                        statement.op,
                        statement.value,
                        file,
                        class_name,
                        set(),
                        environment,
                        statement.lineno,
                    )
                continue
            if isinstance(statement, ast.Expr) and isinstance(
                statement.value, ast.Call
            ):
                call = statement.value
                if isinstance(call.func, ast.Attribute) and (
                    attribute := self._class_attribute_name(call.func.value, class_name)
                ):
                    synthetic = ast.Call(
                        func=ast.Attribute(
                            value=ast.Name(id=attribute, ctx=ast.Load()),
                            attr=call.func.attr,
                            ctx=ast.Load(),
                        ),
                        args=call.args,
                        keywords=call.keywords,
                    )
                    self._mutate_static_target(
                        synthetic,
                        file,
                        class_name,
                        set(),
                        environment,
                        statement.lineno,
                    )
                continue
            if isinstance(statement, ast.Delete):
                for target in statement.targets:
                    attribute = self._class_attribute_name(target, class_name)
                    if attribute:
                        if isinstance(target, ast.Subscript):
                            synthetic = ast.Subscript(
                                value=ast.Name(id=attribute, ctx=ast.Load()),
                                slice=target.slice,
                                ctx=ast.Del(),
                            )
                        else:
                            synthetic = ast.Name(id=attribute, ctx=ast.Del())
                        self._delete_static_target(
                            synthetic,
                            file,
                            class_name,
                            set(),
                            environment,
                            statement.lineno,
                        )
                continue
            if isinstance(
                statement,
                (
                    ast.If,
                    ast.For,
                    ast.AsyncFor,
                    ast.While,
                    ast.Try,
                    ast.TryStar,
                    ast.With,
                    ast.AsyncWith,
                    ast.Match,
                ),
            ):
                for attribute in self._conditional_class_writes(statement, class_name):
                    self._invalidate_aliases(environment, attribute)

    def _invalidate_aliases(self, environment: dict[str, object], name: str) -> None:
        value = environment.get(name, STATIC_UNKNOWN)
        environments = [environment, *self._scope_cache.values()]
        if isinstance(value, (list, set, dict)):
            for scope_values in environments:
                for alias, alias_value in list(scope_values.items()):
                    if alias_value is value:
                        scope_values[alias] = STATIC_UNKNOWN
        else:
            environment[name] = STATIC_UNKNOWN

    def _static_index(
        self,
        expression: ast.expr | None,
        file: Path,
        scope: str | None,
        active: set[tuple[Path, str | None, str]],
        environment: dict[str, object],
        limit_line: int | None,
    ) -> int | slice | object:
        if expression is None:
            return None
        if isinstance(expression, ast.Slice):
            bounds = []
            for bound in (expression.lower, expression.upper, expression.step):
                value = (
                    self._constant(bound, file, scope, active, environment, limit_line)
                    if bound
                    else None
                )
                if value is not None and not isinstance(value, int):
                    return STATIC_UNKNOWN
                bounds.append(value)
            return slice(*bounds)
        value = self._constant(expression, file, scope, active, environment, limit_line)
        return value if isinstance(value, int) else STATIC_UNKNOWN

    def _assign_static_target(
        self,
        target: ast.expr,
        value: object,
        file: Path,
        scope: str | None,
        active: set[tuple[Path, str | None, str]],
        environment: dict[str, object],
        limit_line: int,
    ) -> None:
        if isinstance(target, ast.Name):
            environment[target.id] = value
            return
        if isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name):
            name = target.value.id
            current = environment.get(
                name,
                self._constant(
                    ast.Name(id=name), file, scope, active, environment, limit_line
                ),
            )
            index = self._static_index(
                target.slice, file, scope, active, environment, limit_line
            )
            if not isinstance(current, list) or index is STATIC_UNKNOWN:
                self._invalidate_aliases(environment, name)
                return
            try:
                current[index] = value
            except (IndexError, TypeError, ValueError):
                self._invalidate_aliases(environment, name)
            return
        for child in ast.walk(target):
            if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store):
                environment[child.id] = STATIC_UNKNOWN

    def _augment_static_target(
        self,
        target: ast.expr,
        operator: ast.operator,
        expression: ast.expr,
        file: Path,
        scope: str | None,
        active: set[tuple[Path, str | None, str]],
        environment: dict[str, object],
        limit_line: int,
    ) -> None:
        if not isinstance(target, ast.Name):
            self._assign_static_target(
                target, STATIC_UNKNOWN, file, scope, active, environment, limit_line
            )
            return
        current = environment.get(
            target.id,
            self._constant(
                ast.Name(id=target.id), file, scope, active, environment, limit_line
            ),
        )
        addition = self._constant(
            expression, file, scope, active, environment, limit_line
        )
        if (
            isinstance(operator, ast.Add)
            and isinstance(current, list)
            and isinstance(addition, (list, tuple))
        ):
            current.extend(addition)
            environment[target.id] = current
        else:
            result = self._combine_static(current, addition, operator)
            if result is STATIC_UNKNOWN and isinstance(current, (list, set, dict)):
                self._invalidate_aliases(environment, target.id)
            else:
                environment[target.id] = result

    def _delete_static_target(
        self,
        target: ast.expr,
        file: Path,
        scope: str | None,
        active: set[tuple[Path, str | None, str]],
        environment: dict[str, object],
        limit_line: int,
    ) -> None:
        if isinstance(target, ast.Name):
            environment[target.id] = STATIC_UNKNOWN
            return
        if isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name):
            name = target.value.id
            current = environment.get(
                name,
                self._constant(
                    ast.Name(id=name), file, scope, active, environment, limit_line
                ),
            )
            if not isinstance(current, list):
                self._invalidate_aliases(environment, name)
                return
            index = self._static_index(
                target.slice, file, scope, active, environment, limit_line
            )
            if index is STATIC_UNKNOWN:
                self._invalidate_aliases(environment, name)
                return
            try:
                del current[index]
            except (IndexError, TypeError, ValueError):
                self._invalidate_aliases(environment, name)
            return
        for child in ast.walk(target):
            if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Del):
                environment[child.id] = STATIC_UNKNOWN

    def _mutate_static_target(
        self,
        call: ast.Call,
        file: Path,
        scope: str | None,
        active: set[tuple[Path, str | None, str]],
        environment: dict[str, object],
        limit_line: int,
    ) -> None:
        if not isinstance(call.func, ast.Attribute) or not isinstance(
            call.func.value, ast.Name
        ):
            return
        name = call.func.value.id
        method = call.func.attr
        if method == "copy":
            return
        current = environment.get(
            name,
            self._constant(
                ast.Name(id=name), file, scope, active, environment, limit_line
            ),
        )
        args = [
            self._constant(arg, file, scope, active, environment, limit_line)
            for arg in call.args
        ]
        if call.keywords or any(arg is STATIC_UNKNOWN for arg in args):
            self._invalidate_aliases(environment, name)
            return
        try:
            if method == "append" and len(args) == 1 and isinstance(current, list):
                current.append(args[0])
            elif (
                method == "extend"
                and len(args) == 1
                and isinstance(current, list)
                and isinstance(args[0], (list, tuple, set, str))
            ):
                current.extend(args[0])
            elif (
                method == "remove"
                and len(args) == 1
                and isinstance(current, list)
                or method == "remove"
                and len(args) == 1
                and isinstance(current, set)
            ):
                current.remove(args[0])
            elif method == "pop" and isinstance(current, list) and len(args) <= 1:
                current.pop(args[0] if args else -1)
            elif method == "pop" and isinstance(current, set) and not args:
                self._invalidate_aliases(environment, name)
                return
            elif method == "clear" and not args and isinstance(current, (list, set)):
                current.clear()
            elif (
                method == "insert"
                and len(args) == 2
                and isinstance(current, list)
                and isinstance(args[0], int)
            ):
                current.insert(args[0], args[1])
            elif method == "copy":
                return
            else:
                self._invalidate_aliases(environment, name)
                return
        except (IndexError, TypeError, ValueError, KeyError):
            self._invalidate_aliases(environment, name)
            return
        environment[name] = current

    def _nested_mutations(self, statement: ast.stmt) -> set[str]:
        names: set[str] = set()

        class MutationVisitor(ast.NodeVisitor):
            def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
                return

            def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
                return

            def visit_ClassDef(self, node: ast.ClassDef) -> None:
                return

            def visit_Lambda(self, node: ast.Lambda) -> None:
                return

            def visit_Name(self, node: ast.Name) -> None:
                if isinstance(node.ctx, (ast.Store, ast.Del)):
                    names.add(node.id)

            def visit_Subscript(self, node: ast.Subscript) -> None:
                if isinstance(node.ctx, (ast.Store, ast.Del)):
                    target: ast.expr = node.value
                    while isinstance(target, (ast.Attribute, ast.Subscript)):
                        target = target.value
                    if isinstance(target, ast.Name):
                        names.add(target.id)
                self.generic_visit(node)

            def visit_Call(self, node: ast.Call) -> None:
                if (
                    isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.attr not in {"copy", "count", "index"}
                ):
                    names.add(node.func.value.id)
                self.generic_visit(node)

        MutationVisitor().visit(statement)
        return names

    def _combine_static(
        self, left: object, right: object, operator: ast.operator
    ) -> object:
        if left is STATIC_UNKNOWN or right is STATIC_UNKNOWN:
            return STATIC_UNKNOWN
        if isinstance(operator, ast.Add):
            if isinstance(left, list) and isinstance(right, list):
                return left + right
            if isinstance(left, tuple) and isinstance(right, tuple):
                return left + right
            if isinstance(left, str) and isinstance(right, str):
                return left + right
        return STATIC_UNKNOWN

    def _constant(
        self,
        expression: ast.AST,
        file: Path,
        scope: str | None = None,
        active: set[tuple[Path, str | None, str]] | None = None,
        environment: dict[str, object] | None = None,
        limit_line: int | None = None,
    ) -> object:
        active = active or set()
        if isinstance(expression, ast.Constant):
            if expression.value is None:
                return None
            if isinstance(expression.value, (str, bool, int, float, bytes)):
                return expression.value
            return STATIC_UNKNOWN

        def read_operand(node: ast.AST) -> object:
            return self._constant(node, file, scope, active, environment, limit_line)

        if isinstance(expression, ast.BoolOp):
            value = read_operand(expression.values[0])
            for part in expression.values[1:]:
                if value is STATIC_UNKNOWN:
                    return STATIC_UNKNOWN
                if isinstance(expression.op, ast.And) and not value:
                    break
                if isinstance(expression.op, ast.Or) and value:
                    break
                value = read_operand(part)
            return value
        if isinstance(expression, ast.Compare):
            left = read_operand(expression.left)
            for comparison, part in zip(expression.ops, expression.comparators):
                right = read_operand(part)
                if (
                    left is STATIC_UNKNOWN
                    or right is STATIC_UNKNOWN
                    or left is STATIC_NON_NULL
                    or right is STATIC_NON_NULL
                ):
                    return STATIC_UNKNOWN
                try:
                    if isinstance(comparison, (ast.Is, ast.IsNot)):
                        if right is not None and not isinstance(right, bool):
                            return STATIC_UNKNOWN
                        matches = (left is right) == isinstance(comparison, ast.Is)
                    elif isinstance(comparison, (ast.In, ast.NotIn)):
                        matches = (left in right) == isinstance(comparison, ast.In)
                    else:
                        compare = {
                            ast.Eq: operator.eq,
                            ast.NotEq: operator.ne,
                            ast.Lt: operator.lt,
                            ast.LtE: operator.le,
                            ast.Gt: operator.gt,
                            ast.GtE: operator.ge,
                        }.get(type(comparison))
                        if compare is None:
                            return STATIC_UNKNOWN
                        matches = compare(left, right)
                except (TypeError, ValueError):
                    return STATIC_UNKNOWN
                if not matches:
                    return False
                left = right
            return True
        if isinstance(expression, ast.UnaryOp):
            operand = self._constant(
                expression.operand, file, scope, active, environment, limit_line
            )
            if isinstance(expression.op, ast.UAdd) and isinstance(
                operand, (int, float)
            ):
                return +operand
            if isinstance(expression.op, ast.USub) and isinstance(
                operand, (int, float)
            ):
                return -operand
            if isinstance(expression.op, ast.Not) and operand is not STATIC_UNKNOWN:
                return not bool(operand)
            return STATIC_UNKNOWN
        if isinstance(expression, ast.IfExp):
            test = self._constant(
                expression.test, file, scope, active, environment, limit_line
            )
            if test is not STATIC_UNKNOWN and test is not STATIC_NON_NULL:
                return self._constant(
                    expression.body if test else expression.orelse,
                    file,
                    scope,
                    active,
                    environment,
                    limit_line,
                )
            return STATIC_UNKNOWN
        if isinstance(expression, ast.Name):
            symbol = expression.id
            if environment is None:
                value = self._scope_constant(file, scope, symbol, active, limit_line)
                if symbol in self._scope_cache.get((file, scope, limit_line), {}):
                    return value
            elif symbol in environment:
                return environment[symbol]
            imported = self.aliases.get(file, {}).get(symbol)
            if imported and imported[1]:
                target_file = self.root / imported[0]
                return self._scope_constant(target_file, None, imported[1], active)
            external = self.external_aliases.get(file, {}).get(symbol)
            if external in {"typing.TYPE_CHECKING", "typing_extensions.TYPE_CHECKING"}:
                return False
            if external == "rest_framework.metadata.SimpleMetadata":
                return STATIC_NON_NULL
            if external:
                return STATIC_UNKNOWN
            # Class bodies use the module namespace for names not bound in
            # the class. An explicitly unknown local still shadows the module.
            if scope:
                cls = self._class_definition((file, scope))
                if cls:
                    return self._scope_constant(file, None, symbol, active, cls.lineno)
            return STATIC_UNKNOWN
        if isinstance(expression, (ast.List, ast.Tuple, ast.Set)):
            values: list[object] = []
            for item in expression.elts:
                starred = isinstance(item, ast.Starred)
                value = self._constant(
                    item.value if starred else item,
                    file,
                    scope,
                    active,
                    environment,
                    limit_line,
                )
                if value is STATIC_UNKNOWN:
                    return STATIC_UNKNOWN
                if starred:
                    if isinstance(value, (list, tuple, set, str)):
                        values.extend(value)
                    else:
                        return STATIC_UNKNOWN
                else:
                    values.append(value)
            if isinstance(expression, ast.List):
                return values
            if isinstance(expression, ast.Tuple):
                return tuple(values)
            try:
                return set(values)
            except TypeError:
                return STATIC_UNKNOWN
        if isinstance(expression, ast.Dict):
            mapping: dict[str, object] = {}
            for key, item in zip(expression.keys, expression.values):
                value = self._constant(
                    item, file, scope, active, environment, limit_line
                )
                if key is None:
                    if not isinstance(value, dict):
                        return STATIC_UNKNOWN
                    mapping.update(value)
                    continue
                name = self._constant(key, file, scope, active, environment, limit_line)
                if not isinstance(name, str):
                    return STATIC_UNKNOWN
                mapping[name] = value
            return mapping
        if isinstance(expression, ast.BinOp) and isinstance(expression.op, ast.BitOr):
            left = self._constant(
                expression.left, file, scope, active, environment, limit_line
            )
            right = self._constant(
                expression.right, file, scope, active, environment, limit_line
            )
            if isinstance(left, dict) and isinstance(right, dict):
                return left | right
            if isinstance(left, set) and isinstance(right, set):
                return left | right
            return STATIC_UNKNOWN
        if isinstance(expression, ast.BinOp) and isinstance(expression.op, ast.Add):
            left = self._constant(
                expression.left, file, scope, active, environment, limit_line
            )
            right = self._constant(
                expression.right, file, scope, active, environment, limit_line
            )
            return self._combine_static(left, right, expression.op)
        if isinstance(expression, ast.Subscript):
            container = self._constant(
                expression.value, file, scope, active, environment, limit_line
            )
            if isinstance(container, dict):
                key = self._constant(
                    expression.slice, file, scope, active, environment, limit_line
                )
                return (
                    container.get(key, STATIC_UNKNOWN)
                    if isinstance(key, str)
                    else STATIC_UNKNOWN
                )
            index = self._static_index(
                expression.slice, file, scope, active, environment or {}, limit_line
            )
            if (
                isinstance(container, (list, tuple, str))
                and index is not STATIC_UNKNOWN
            ):
                try:
                    return container[index]
                except (IndexError, TypeError, ValueError):
                    return STATIC_UNKNOWN
            return STATIC_UNKNOWN
        if isinstance(expression, ast.Call):
            if isinstance(expression.func, ast.Name) and expression.func.id == "dict":
                if (
                    len(expression.args) > 1
                    or self._module_binding(file, "dict")
                    or "dict" in self.aliases.get(file, {})
                ):
                    return STATIC_UNKNOWN
                initial = (
                    self._constant(
                        expression.args[0], file, scope, active, environment, limit_line
                    )
                    if expression.args
                    else {}
                )
                if not isinstance(initial, dict):
                    return STATIC_UNKNOWN
                mapping = dict(initial)
                for kw in expression.keywords:
                    value = self._constant(
                        kw.value, file, scope, active, environment, limit_line
                    )
                    if kw.arg is not None:
                        mapping[kw.arg] = value
                    elif isinstance(value, dict):
                        mapping.update(value)
                    else:
                        return STATIC_UNKNOWN
                return mapping
            function = self._dotted_name(expression.func)
            if (
                function.endswith(".copy")
                and not expression.args
                and not expression.keywords
            ):
                container = self._constant(
                    expression.func.value, file, scope, active, environment, limit_line
                )
                if isinstance(container, (list, set, dict)):
                    return container.copy()
                return STATIC_UNKNOWN
            if (
                self._external_name(file, function) == "copy.copy"
                and len(expression.args) == 1
                and not expression.keywords
            ):
                container = self._constant(
                    expression.args[0], file, scope, active, environment, limit_line
                )
                if isinstance(container, (list, set, dict)):
                    return container.copy()
                return STATIC_UNKNOWN
            if (
                isinstance(expression.func, ast.Name)
                and expression.func.id in {"list", "tuple", "set"}
                and len(expression.args) == 1
                and not expression.keywords
            ):
                if self._module_binding(
                    file, expression.func.id
                ) or expression.func.id in self.aliases.get(file, {}):
                    return STATIC_UNKNOWN
                value = self._constant(
                    expression.args[0], file, scope, active, environment, limit_line
                )
                if isinstance(value, (list, tuple, set, str)):
                    return {"list": list, "tuple": tuple, "set": set}[
                        expression.func.id
                    ](value)
            return STATIC_UNKNOWN
        if isinstance(expression, ast.Attribute):
            module_name = self._dotted_name(expression.value)
            symbol = expression.attr
            if self._external_name(file, self._dotted_name(expression)) in {
                "typing.TYPE_CHECKING",
                "typing_extensions.TYPE_CHECKING",
            }:
                return False
            owner = self._resolve_base(file, expression.value)
            if (
                self._external_name(file, f"{module_name}.{symbol}")
                == f"http.HTTPMethod.{symbol}"
            ):
                return symbol.upper()
            if (
                self._external_name(file, f"{module_name}.{symbol}")
                == "rest_framework.metadata.SimpleMetadata"
            ):
                return STATIC_NON_NULL
            if isinstance(owner, tuple):
                owner_file, owner_name = owner
                if owner_name:
                    mro = self._mro(owner)
                    return self._class_attribute(mro or [], symbol, active)
                return self._scope_constant(owner_file, None, symbol, active)
            if isinstance(owner, str) and symbol == "http_method_names":
                mro = self._mro(owner)
                if mro and "rest_framework.views.APIView" in mro:
                    return list(DEFAULT_HTTP_METHOD_NAMES)
            return STATIC_UNKNOWN
        return STATIC_UNKNOWN

    def _class_attribute(
        self,
        mro: list[ClassRef],
        name: str,
        active: set[tuple[Path, str | None, str]] | None = None,
        *,
        default: object = STATIC_UNKNOWN,
    ) -> object:
        for reference in mro:
            if (
                reference == "django.views.generic.base.View"
                and name == "http_method_names"
            ):
                return list(DEFAULT_HTTP_METHOD_NAMES)
            if reference == "rest_framework.generics.GenericAPIView":
                if name == "lookup_field":
                    return "pk"
                if name == "lookup_url_kwarg":
                    return None
            if reference == "rest_framework.views.APIView" and name == "metadata_class":
                return STATIC_NON_NULL
            if isinstance(reference, tuple):
                file, cls = reference
                if active and (file, cls, name) in active:
                    return STATIC_UNKNOWN
                value = self._scope_constant(file, cls, name, active)
                # A possibly assigned name shadows the inherited default.
                # Absence, including a known deletion, allows lookup to continue.
                if name in self._scope_cache.get((file, cls, None), {}):
                    return value
        return default

    def _lookup_segment(
        self, mro: list[ClassRef], use_regex: bool | None
    ) -> str | None:
        if use_regex is None:
            return None
        key = self._class_attribute(mro, "lookup_url_kwarg", default=None)
        if key is None or key == "":
            key = self._class_attribute(mro, "lookup_field", default="pk")
        if not isinstance(key, str) or not key.isidentifier():
            return None
        matcher = (
            None
            if use_regex
            else self._class_attribute(mro, "lookup_value_converter", default=None)
        )
        if matcher is None:
            matcher = self._class_attribute(
                mro, "lookup_value_regex", default="[^/.]+" if use_regex else "str"
            )
        if not isinstance(matcher, str):
            return None
        return f"(?P<{key}>{matcher})" if use_regex else f"<{matcher}:{key}>"

    def _http_methods(self, mro: list[ClassRef]) -> set[str] | None:
        value = self._class_attribute(mro, "http_method_names")
        if value is STATIC_UNKNOWN:
            return None
        if isinstance(value, (list, tuple, set)) and all(
            isinstance(v, str) for v in value
        ):
            return set(value)
        return set()

    def _metadata_enabled(self, mro: list[ClassRef]) -> bool | None:
        value = self._class_attribute(mro, "metadata_class")
        return None if value is STATIC_UNKNOWN else value is not None

    def _is_drf_action(self, file: Path, decorator: ast.AST) -> bool:
        expression = decorator.func if isinstance(decorator, ast.Call) else decorator
        return (
            self._resolve_base(file, expression) == "rest_framework.decorators.action"
        )

    def _action_route(
        self,
        file: Path,
        cls: str,
        method: ast.FunctionDef | ast.AsyncFunctionDef,
        allowed: set[str] | None,
    ) -> tuple[set[str] | None, str, set[str] | None, object] | None:
        decorator = next(
            (d for d in method.decorator_list if self._is_drf_action(file, d)),
            None,
        )
        if not isinstance(decorator, ast.Call):
            return None

        def value_of(expression: ast.AST) -> object:
            return self._constant(expression, file, cls, limit_line=method.lineno)

        positional = ("methods", "detail", "url_path", "url_name")
        arguments = []
        for arg in decorator.args:
            if isinstance(arg, ast.Starred):
                expanded = value_of(arg.value)
                if not isinstance(expanded, (list, tuple)):
                    return None
                arguments.extend(expanded)
            else:
                arguments.append(value_of(arg))
        if len(arguments) > len(positional):
            return None
        keywords = dict(zip(positional, arguments))
        for kw in decorator.keywords:
            value = value_of(kw.value)
            supplied = value if kw.arg is None else {kw.arg: value}
            if not isinstance(supplied, dict) or keywords.keys() & supplied.keys():
                return None
            keywords.update(supplied)
        detail = keywords.get("detail")
        if not isinstance(detail, bool):
            return None
        verbs = keywords.get("methods")
        segment = keywords.get("url_path")
        # DRF accepts None as the explicit spelling of either default.
        if verbs is None:
            verbs = {"get"}
        if segment is None:
            segment = method.name
        if verbs is STATIC_UNKNOWN:
            verbs = None
        if not isinstance(segment, str) or (
            verbs is not None
            and (
                not isinstance(verbs, (list, tuple, set))
                or not all(isinstance(verb, str) for verb in verbs)
            )
        ):
            return None
        if verbs is not None:
            verbs = set(verbs)
        if "http_method_names" in keywords:
            override = keywords["http_method_names"]
            if override is STATIC_UNKNOWN:
                allowed = None
            elif override is None:
                allowed = set()
            elif isinstance(override, (list, tuple, set)) and all(
                isinstance(method_name, str) for method_name in override
            ):
                allowed = set(override)
            else:
                allowed = set()
        metadata_enabled: object = INHERIT_METADATA
        if "metadata_class" in keywords:
            metadata_class = keywords["metadata_class"]
            metadata_enabled = (
                STATIC_UNKNOWN
                if metadata_class is STATIC_UNKNOWN
                else metadata_class is not None
            )
        suffix = ("{lookup}/" if detail else "") + (segment or method.name) + "/"
        normalized_verbs = (
            {verb.lower() for verb in verbs} if verbs is not None else None
        )
        return normalized_verbs, suffix, allowed, metadata_enabled

    def _declared_methods(self, owner):
        """Record feasible declarations, including decorators with class-body side effects."""
        declarations = {}
        cls = self._class_definition(owner)
        if cls is None:
            return declarations

        def visit(statements, guards):
            for statement in statements:
                if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    declarations[statement] = guards
                elif isinstance(statement, ast.If):
                    condition = self._constant(
                        statement.test, *owner, limit_line=statement.lineno
                    )
                    if condition is STATIC_UNKNOWN:
                        visit(statement.body, {**guards, statement.lineno: True})
                        visit(statement.orelse, {**guards, statement.lineno: False})
                    else:
                        visit(statement.body if condition else statement.orelse, guards)

        visit(cls.body, {})
        return declarations

    @staticmethod
    def _mapping_may_be_absent(
        paths: list[dict[int, bool]], when: dict[int, bool]
    ) -> bool:
        """Can this request occur without any of the guarded registrations?"""
        terms = [
            frozenset((test, arm) for test, arm in path.items() if test not in when)
            for path in paths
            if all(when.get(test, arm) == arm for test, arm in path.items())
        ]
        # Each term describes one lexical path to a decorator. An empty term
        # covers every remaining case. Bound the proof for very large classes;
        # unresolved cases keep the fallback as a low-confidence candidate.
        pending = [terms]
        for _ in range(256):
            if not pending:
                return False
            branch = pending.pop()
            if not branch:
                return True
            if any(not term for term in branch):
                continue
            test, _arm = next(iter(min(branch, key=len)))
            for arm in (True, False):
                pending.append(
                    [
                        term - {(test, arm)}
                        for term in branch
                        if (test, not arm) not in term
                    ]
                )
        return True

    def _custom_routes(self, mro: list[ClassRef], allowed: set[str] | None):
        """Keep each possible decorated function and its own options together."""
        members = {
            ref: self._binding_candidates(ref) for ref in mro if isinstance(ref, tuple)
        }
        declarations = {owner: self._declared_methods(owner) for owner in members}
        names = dict.fromkeys(
            name for bindings in members.values() for name in bindings
        )
        for name in names:
            for owner, node, conditional in self._lookup_all(mro, name):
                if not isinstance(owner, tuple) or not isinstance(
                    node, (ast.FunctionDef, ast.AsyncFunctionDef)
                ):
                    continue
                route = self._action_route(*owner, node, allowed)
                if route is None:
                    continue
                verbs, suffix, route_methods, metadata = route
                mapping: dict[str, list[Action]] = {}
                for verb in HTTP_METHODS if verbs is None else verbs & HTTP_METHODS:
                    mapping[verb] = [
                        Action(
                            node.name,
                            verb.upper(),
                            suffix,
                            *owner,
                            "low" if conditional or verbs is None else "high",
                            node.lineno,
                            name,
                        )
                    ]
                # DRF's MethodMapper belongs to the declaring function; a
                # subclass may override the handler bound to the additional verb.
                extra_paths: dict[str, list[dict[int, bool]]] = {}
                get_fallbacks = [
                    (a, declarations.get(owner, {}).get(node, {}))
                    for a in mapping.get("get", ())
                ]
                extra: dict[str, list[Action]] = {}
                primary_guards = declarations.get(owner, {}).get(node, {})
                for declared, guards in declarations.get(owner, {}).items():
                    if declared.lineno <= node.lineno or any(
                        guards.get(test, arm) != arm
                        for test, arm in primary_guards.items()
                    ):
                        continue
                    for decorator in declared.decorator_list:
                        parts = self._dotted_name(decorator).split(".")
                        if (
                            len(parts) != 3
                            or parts[:2] != [name, "mapping"]
                            or parts[2] not in HTTP_METHODS
                        ):
                            continue
                        active, _ = self._binding_candidates(
                            owner, before=declared.lineno
                        ).get(name, ([], True))
                        if not any(bound is node for bound, _ in active):
                            continue
                        verb = parts[2]
                        for target_owner, target, target_maybe in self._lookup_all(
                            mro, declared.name
                        ):
                            if not isinstance(target_owner, tuple) or not isinstance(
                                target, (ast.FunctionDef, ast.AsyncFunctionDef)
                            ):
                                continue
                            target_guards = (
                                declarations[owner].get(target, {})
                                if owner == target_owner
                                else {}
                            )
                            if any(
                                target_guards.get(test, arm) != arm
                                for test, arm in (primary_guards | guards).items()
                            ):
                                continue
                            maybe = (
                                conditional
                                or target_maybe
                                or bool(guards.keys() - primary_guards.keys())
                            )
                            guard = primary_guards | guards | target_guards
                            extra_paths.setdefault(verb, []).append(guard)
                            extra.setdefault(verb, []).append(
                                Action(
                                    target.name,
                                    verb.upper(),
                                    suffix,
                                    *target_owner,
                                    "low" if maybe else "high",
                                    target.lineno,
                                    declared.name,
                                )
                            )
                            if verb == "get":
                                get_fallbacks.append((extra[verb][-1], guard))
                mapping.update(extra)
                explicit = verbs or set()
                may_miss = {
                    verb
                    for verb in mapping
                    if verb not in explicit
                    and self._mapping_may_be_absent(
                        extra_paths.get(verb, []), primary_guards
                    )
                }
                if "head" in mapping and "head" in may_miss:
                    for action, guard in get_fallbacks:
                        if self._mapping_may_be_absent(
                            extra_paths.get("head", []), guard
                        ):
                            fallback = action._replace(method="HEAD", confidence="low")
                            if fallback not in mapping["head"]:
                                mapping["head"].append(fallback)
                if "get" in mapping:
                    head_or_get = extra_paths.get("head", []) + extra_paths.get(
                        "get", []
                    )
                    if "get" in explicit or not self._mapping_may_be_absent(
                        head_or_get, primary_guards
                    ):
                        may_miss.discard("head")
                    elif "head" not in explicit:
                        may_miss.add("head")
                if mapping:
                    yield (
                        suffix,
                        mapping,
                        route_methods,
                        metadata,
                        conditional,
                        may_miss,
                        (3 if suffix.startswith("{lookup}/") else 1, name),
                    )

    def _dispatch(self, mro: list[ClassRef], routes) -> list[Action]:
        class_metadata_enabled = self._metadata_enabled(mro)
        result: list[Action] = []
        for (
            route,
            mapping,
            allowed,
            action_metadata_enabled,
            conditional_route,
            may_miss,
            callback_order,
        ) in routes:
            batch_start = len(result)
            if "get" in mapping and "head" not in mapping:
                mapping["head"] = [a._replace(method="HEAD") for a in mapping["get"]]
            metadata_enabled = (
                class_metadata_enabled
                if action_metadata_enabled is INHERIT_METADATA
                else action_metadata_enabled
            )
            possible_methods = allowed is None
            candidates = HTTP_METHODS if possible_methods else allowed & HTTP_METHODS
            for verb in sorted(candidates):
                uncertain = possible_methods or conditional_route
                actions = mapping.get(verb, [])
                if actions:
                    result.extend(
                        action._replace(confidence="low")
                        if uncertain or action.confidence == "low"
                        else action
                        for action in actions
                    )
                    if verb not in may_miss:
                        continue
                    uncertain = True
                bindings = self._lookup_all(mro, verb)
                if bindings:
                    for owner, definition, binding_uncertain in bindings:
                        if not isinstance(owner, tuple) or not isinstance(
                            definition, (ast.FunctionDef, ast.AsyncFunctionDef)
                        ):
                            continue
                        result.append(
                            Action(
                                definition.name,
                                verb.upper(),
                                route,
                                owner[0],
                                owner[1],
                                "low" if uncertain or binding_uncertain else "high",
                                definition.lineno,
                                verb,
                            )
                        )
                    continue
                metadata_unknown = (
                    metadata_enabled is None or metadata_enabled is STATIC_UNKNOWN
                )
                if (
                    verb == "options"
                    and metadata_enabled is not False
                    and "django.views.generic.base.View" in mro
                ):
                    result.append(
                        Action(
                            "OPTIONS (framework response)",
                            "OPTIONS",
                            route,
                            None,
                            None,
                            "low" if uncertain or metadata_unknown else "medium",
                            attribute="options",
                        )
                    )
            if callback_order is not None:
                for i in range(batch_start, len(result)):
                    result[i] = result[i]._replace(callback_order=callback_order)
        return apply_method_guards(self, mro, result, HTTP_METHODS)

    def resolve_manual_view(self, file: Path, call: ast.Call) -> list[Action] | None:
        """Django URLconf as_view() uses the same effective-method dispatch as routers."""
        assert isinstance(call.func, ast.Attribute)
        mro = self._mro(self._resolve_base(file, call.func.value))
        if not mro or "django.views.generic.base.View" not in mro:
            return None
        viewset = any(
            (kind := self._external_kind(ref)) and kind[0] == "viewset" for ref in mro
        )

        def value_of(expression):
            return self._constant(expression, file, limit_line=call.lineno)

        if len(call.args) > (1 if viewset else 0):
            return []
        init = {}
        unknown_keywords = False
        for kw in call.keywords:
            value = value_of(kw.value)
            if kw.arg is not None:
                init[kw.arg] = value
            elif isinstance(value, dict):
                init.update(value)
            else:
                unknown_keywords = True

        methods = self._http_methods(mro)
        if "http_method_names" in init or unknown_keywords:
            override = init.get("http_method_names", STATIC_UNKNOWN)
            methods = (
                set(override)
                if isinstance(override, (tuple, list, set))
                and all(isinstance(v, str) for v in override)
                else None
            )
        metadata = INHERIT_METADATA
        if "metadata_class" in init or unknown_keywords:
            override = init.get("metadata_class", STATIC_UNKNOWN)
            metadata = (
                STATIC_UNKNOWN if override is STATIC_UNKNOWN else override is not None
            )

        if viewset:
            if call.args and "actions" in init:
                return []
            bindings = value_of(call.args[0]) if call.args else init.get("actions")
            if not isinstance(bindings, dict) or not bindings:
                return []
        else:
            # View.setup supplies HEAD from GET only in the absence of an
            # explicit HEAD handler. Native verbs otherwise use the same lookup.
            bindings = {method: method for method in HTTP_METHODS}

        mapping: dict[str, list[Action]] = {}
        for verb, name in bindings.items():
            if verb not in HTTP_METHODS:
                continue
            if name is STATIC_UNKNOWN:
                mapping[verb] = [Action("待确认", verb.upper(), "", None, None, "low")]
                continue
            if not isinstance(name, str):
                continue
            for owner, definition, uncertain in self._lookup_all(mro, name):
                choices = mapping.setdefault(verb, [])
                if isinstance(owner, tuple) and isinstance(
                    definition, (ast.FunctionDef, ast.AsyncFunctionDef)
                ):
                    choices.append(
                        Action(
                            definition.name,
                            verb.upper(),
                            "",
                            *owner,
                            "low" if uncertain else "high",
                            definition.lineno,
                            name,
                        )
                    )
                elif definition is None:
                    choices.append(
                        Action(
                            name,
                            verb.upper(),
                            "",
                            None,
                            None,
                            "low" if uncertain else "medium",
                        )
                    )
        return self._dispatch(
            mro, [("", mapping, methods, metadata, False, set(), None)]
        )

    def resolve(
        self,
        file: Path,
        class_name: str | ast.AST,
        *,
        before: int | None = None,
        use_regex_path: bool | None = True,
    ) -> list[Action]:
        registered = (
            self._resolve_base(file, class_name)
            if isinstance(class_name, ast.AST)
            else self._resolve_symbol(file, class_name, before, set())
        )
        mro = self._mro(registered)
        if not mro:
            return []
        methods = self._http_methods(mro)
        if methods is None and "rest_framework.views.APIView" not in mro:
            return []

        action_names: set[str] = set()
        for reference in mro:
            external = self._external_kind(reference)
            if external:
                action_names.update(external[1])
            for name in self._bindings(reference):
                if name in ACTION_METHODS:
                    action_names.add(name)

        route_actions: list[Action] = []
        for action in sorted(action_names):
            method, suffix = ACTION_METHODS[action]
            bindings = self._lookup_all(mro, action)
            for owner, definition, uncertain in bindings:
                if definition is None:
                    route_actions.append(
                        Action(
                            action,
                            method,
                            suffix,
                            None,
                            None,
                            "low" if uncertain else "high",
                        )
                    )
                    continue
                if not isinstance(definition, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if any(
                    isinstance(decorator, ast.Name) and decorator.id == "property"
                    for decorator in definition.decorator_list
                ):
                    continue
                if isinstance(owner, tuple):
                    route_actions.append(
                        Action(
                            definition.name,
                            method,
                            suffix,
                            *owner,
                            "low" if uncertain else "high",
                            definition.lineno,
                            action,
                        )
                    )
                    continue

        standard: dict[str, dict[str, list[Action]]] = {}
        for action in route_actions:
            standard.setdefault(action.suffix, {}).setdefault(
                action.method.lower(), []
            ).append(action)
        routes = [
            (
                suffix,
                mapping,
                methods,
                INHERIT_METADATA,
                all(
                    a.confidence == "low"
                    for choices in mapping.values()
                    for a in choices
                ),
                set(),
                (2 if suffix.startswith("{lookup}/") else 0, ""),
            )
            for suffix, mapping in standard.items()
        ]
        if any(self._external_kind(reference) for reference in mro):
            routes.extend(self._custom_routes(mro, methods))

        result = self._dispatch(mro, routes)
        lookup = self._lookup_segment(mro, use_regex_path)
        for i, action in enumerate(result):
            if action.suffix.startswith("{lookup}/"):
                if lookup is not None:
                    result[i] = action._replace(
                        suffix=lookup + action.suffix[len("{lookup}") :]
                    )
                elif action.confidence == "high":
                    result[i] = action._replace(confidence="medium")
        return result


def resolve_viewset_actions(
    root: Path,
    class_file: Path,
    expression: ast.AST,
    use_regex_path: bool | None,
    trees: dict[Path, ast.Module],
    aliases: dict[Path, dict[str, tuple[str, str]]],
    external_aliases: dict[Path, dict[str, str]],
    external_module_aliases: dict[Path, dict[str, str]],
) -> list[Action]:
    resolver = DRFResolver(
        root, trees, aliases, external_aliases, external_module_aliases
    )
    return resolver.resolve(class_file, expression, use_regex_path=use_regex_path)


def resolve_manual_view_actions(
    root: Path,
    source: Path,
    call: ast.Call,
    trees: dict[Path, ast.Module],
    aliases: dict[Path, dict[str, tuple[str, str]]],
    external_aliases: dict[Path, dict[str, str]],
    external_module_aliases: dict[Path, dict[str, str]],
) -> list[Action] | None:
    return DRFResolver(
        root, trees, aliases, external_aliases, external_module_aliases
    ).resolve_manual_view(source, call)
