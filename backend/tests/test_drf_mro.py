import ast

from shuttle.drf import DRFResolver

SOURCE = """
class CustomList(ListModelMixin):
    def list(self, request):
        pass

class Users(ReadOnlyModelViewSet, CustomList):
    pass

class LocalWithList(ViewSet):
    def list(self, request):
        pass

class MixinFirstUsers(ListModelMixin, LocalWithList, GenericViewSet):
    pass
"""


def resolver_for_source(tmp_path):
    file = tmp_path / "views.py"
    tree = ast.parse(SOURCE)
    aliases = {
        "ReadOnlyModelViewSet": "rest_framework.viewsets.ReadOnlyModelViewSet",
        "ListModelMixin": "rest_framework.mixins.ListModelMixin",
        "ViewSet": "rest_framework.viewsets.ViewSet",
        "GenericViewSet": "rest_framework.viewsets.GenericViewSet",
    }
    resolver = DRFResolver(
        tmp_path,
        {file: tree},
        {},
        {file: aliases},
        {},
    )
    return resolver, file


def runtime_class_types():
    from rest_framework.mixins import ListModelMixin
    from rest_framework.viewsets import GenericViewSet, ReadOnlyModelViewSet, ViewSet

    class RuntimeCustomList(ListModelMixin):
        def list(self, request):
            return None

    class RuntimeUsers(ReadOnlyModelViewSet, RuntimeCustomList):
        pass

    class RuntimeLocalWithList(ViewSet):
        def list(self, request):
            return None

    class RuntimeMixinFirstUsers(ListModelMixin, RuntimeLocalWithList, GenericViewSet):
        pass

    return RuntimeUsers, RuntimeMixinFirstUsers


def test_read_only_viewset_resolves_custom_mixin_override_like_real_drf(
    tmp_path, django_runtime
):
    runtime_users, _ = runtime_class_types()
    assert runtime_users.list.__qualname__.endswith("RuntimeCustomList.list")

    resolver, file = resolver_for_source(tmp_path)
    mro = resolver._mro((file, "Users"))
    owner, definition = resolver._lookup(mro, "list")

    assert owner == (file, "CustomList")
    assert isinstance(definition, ast.FunctionDef)


def test_leading_list_mixin_precedes_later_local_method_like_real_drf(
    tmp_path, django_runtime
):
    _, runtime_users = runtime_class_types()
    assert runtime_users.list.__qualname__ == "ListModelMixin.list"

    resolver, file = resolver_for_source(tmp_path)
    mro = resolver._mro((file, "MixinFirstUsers"))
    owner, definition = resolver._lookup(mro, "list")

    assert owner == "rest_framework.mixins.ListModelMixin"
    assert definition is None
