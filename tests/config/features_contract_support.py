"""Discovery and structural matching helpers for the feature-registry contract tests.

The feature registry (``config/features/``) keeps one ``TypedDict`` plus, for
most modules, one module-level default mapping annotated with it. Walking that
layout by hand would mean maintaining a second copy of the registry in the
tests, so this module imports every submodule once at collection time and
returns a stable inventory. The contract tests then parametrize over the
inventory instead of over a hand-written list.

Discovery deliberately tolerates two declaration styles the registry uses:
plain ``TypedDict`` subclasses and modules carrying
``from __future__ import annotations`` (where the mapping's annotation is the
string ``"BrowserAgentConfig"`` rather than the class). Only nested helper
``TypedDict``s (a field type such as ``LspServerSpec``) legitimately have no
top-level mapping; the tests keep those in an explicit allow-list.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
import types
import typing
from dataclasses import dataclass

import config.features as features_package


@dataclass(frozen=True)
class TypedDictRecord:
    """One discovered ``TypedDict`` and the module-level mappings annotated with it."""

    module: str
    name: str
    cls: type
    mappings: tuple[tuple[str, dict], ...]

    @property
    def declared_keys(self) -> frozenset[str]:
        """Every annotation key, with forward references already resolved."""
        return frozenset(typing.get_type_hints(self.cls))

    @property
    def required_keys(self) -> frozenset[str]:
        """Keys a complete instance must carry (``total=True`` by default)."""
        hints = self.declared_keys
        return frozenset(getattr(self.cls, "__required_keys__", hints))

    @property
    def optional_keys(self) -> frozenset[str]:
        """Keys a ``total=False`` declaration may omit."""
        return frozenset(getattr(self.cls, "__optional_keys__", frozenset()))


def _resolve_annotation(module: types.ModuleType, annotation: object) -> object:
    """Resolve a string annotation against ``module`` (future-style imports)."""
    if not isinstance(annotation, str):
        return annotation
    try:
        return eval(annotation, vars(module))  # noqa: S307 - trusted project source
    except (NameError, SyntaxError, TypeError):
        return None


def _records_for_module(module: types.ModuleType) -> list[TypedDictRecord]:
    """Return every ``TypedDict`` defined by ``module`` plus its default mapping(s)."""
    namespace = vars(module)
    annotations = getattr(module, "__annotations__", {})
    typed_dicts = {
        name: value
        for name, value in namespace.items()
        if inspect.isclass(value)
        and typing.is_typeddict(value)
        and value.__module__ == module.__name__
    }

    mappings: dict[type, list[tuple[str, dict]]] = {}
    for name, value in namespace.items():
        if not isinstance(value, dict):
            continue
        annotation = _resolve_annotation(module, annotations.get(name))
        if not (inspect.isclass(annotation) and typing.is_typeddict(annotation)):
            continue
        if annotation.__module__ != module.__name__:
            continue
        mappings.setdefault(annotation, []).append((name, value))

    return [
        TypedDictRecord(
            module=module.__name__,
            name=name,
            cls=cls,
            mappings=tuple(mappings.get(cls, ())),
        )
        for name, cls in sorted(typed_dicts.items())
    ]


def discover_typed_dicts() -> tuple[TypedDictRecord, ...]:
    """Import every ``config.features`` submodule and return a sorted inventory."""
    records: list[TypedDictRecord] = []
    package_name = features_package.__name__
    for module_info in pkgutil.walk_packages(features_package.__path__, package_name + "."):
        module = importlib.import_module(module_info.name)
        records.extend(_records_for_module(module))
    return tuple(sorted(records, key=lambda record: (record.module, record.name)))


def value_matches_annotation(value: object, annotation: object) -> bool:
    """Structural check that ``value`` satisfies a resolved ``TypedDict`` annotation.

    Covers the annotation shapes the registry actually uses: plain scalars,
    ``Literal``, ``X | None``, ``dict``/``list``/``tuple``/``frozenset``
    containers and nested ``TypedDict``s. Scalars use an exact type comparison
    so a ``bool`` cannot satisfy an ``int`` field (or an ``int`` a ``float``
    field), which is the drift this check exists to catch.
    """
    origin = typing.get_origin(annotation)
    args = typing.get_args(annotation)

    if annotation is typing.Any:
        return True
    if origin in (typing.Union, types.UnionType):
        return any(value_matches_annotation(value, member) for member in args)
    if origin is typing.Literal:
        return value in args
    if origin in (list, set, frozenset):
        return isinstance(value, origin) and all(
            value_matches_annotation(item, args[0]) for item in value
        )
    if origin is tuple:
        if not isinstance(value, tuple):
            return False
        if args and args[-1] is Ellipsis:
            return all(value_matches_annotation(item, args[0]) for item in value)
        return len(value) == len(args) and all(
            value_matches_annotation(item, arg) for item, arg in zip(value, args, strict=True)
        )
    if origin is dict:
        return isinstance(value, dict) and all(
            value_matches_annotation(key, args[0]) and value_matches_annotation(item, args[1])
            for key, item in value.items()
        )
    if inspect.isclass(annotation) and typing.is_typeddict(annotation):
        if not isinstance(value, dict):
            return False
        hints = typing.get_type_hints(annotation)
        required = set(getattr(annotation, "__required_keys__", hints))
        return required <= set(value) and all(
            key not in value or value_matches_annotation(value[key], hint)
            for key, hint in hints.items()
        )
    if annotation is bool:
        return type(value) is bool
    if annotation is int:
        return type(value) is int
    if annotation is float:
        return type(value) is float
    if annotation is str:
        return type(value) is str
    if inspect.isclass(annotation):
        return isinstance(value, annotation)
    return False
