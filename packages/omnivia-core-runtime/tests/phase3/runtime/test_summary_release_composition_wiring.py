"""The App-Release first-publication composition wiring, proven at the source.

`_build_production_application_surface` gained one optional parameter:
`summary_first_publication`. The wrapping it enables must satisfy four
source-level properties (the same wiring-assertion idiom
`test_workspace_inspect_refusals` uses), because behaviour tests alone cannot
distinguish a composed authority from one a later edit hard-activates:

1. the wrapper exists only behind the `is not None` guard — removing the guard
   would make the publication answer on every service;
2. `enabled` is the carrier's field, never a literal — a literal `True` in the
   wiring would be activation without an owner decision;
3. the publication bytes come from the carrier (`publication()`), which is
   host-mediated — a request-sourced publication would be self-certifying;
4. the parameter itself defaults to `None`, so every existing caller's surface
   is unchanged.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import omnivia_core_runtime.service.main as main_module

MAIN_PY = Path(inspect.getsourcefile(main_module) or "")
WRAPPER_NAME = "FirstPublicationSummaryReleaseAuthority"
PARAMETER_NAME = "summary_first_publication"


def _main_function(name: str) -> ast.FunctionDef:
    tree = ast.parse(MAIN_PY.read_text(encoding="utf-8"))
    node = next(
        item for item in tree.body if isinstance(item, ast.FunctionDef) and item.name == name
    )
    return node


def _wrapper_call(wiring: ast.FunctionDef) -> ast.Call:
    return next(
        node
        for node in ast.walk(wiring)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == WRAPPER_NAME
    )


def test_the_wrapper_exists_only_behind_the_not_none_guard() -> None:
    wiring = _main_function("_build_production_application_surface")
    wrapper = _wrapper_call(wiring)
    guarded_by = next(
        node for node in ast.walk(wiring) if isinstance(node, ast.If) and wrapper in ast.walk(node)
    )
    test = guarded_by.test
    assert isinstance(test, ast.Compare)
    assert isinstance(test.left, ast.Name) and test.left.id == PARAMETER_NAME
    assert isinstance(test.ops[0], ast.IsNot)
    assert isinstance(test.comparators[0], ast.Constant) and test.comparators[0].value is None


def test_enablement_is_the_carriers_field_never_a_literal() -> None:
    wiring = _main_function("_build_production_application_surface")
    enabled = next(
        keyword
        for keyword in _wrapper_call(wiring).keywords
        if keyword.arg == "enabled"
    )
    assert isinstance(enabled.value, ast.Attribute) and enabled.value.attr == "enabled"
    assert (
        isinstance(enabled.value.value, ast.Name)
        and enabled.value.value.id == PARAMETER_NAME
    )


def test_the_publication_comes_from_the_carrier_over_the_recorded_authority() -> None:
    wiring = _main_function("_build_production_application_surface")
    wrapper = _wrapper_call(wiring)
    recorded = next(
        keyword for keyword in wrapper.keywords if keyword.arg == "recorded"
    )
    assert isinstance(recorded.value, ast.Name)
    assert recorded.value.id == "release_authority"
    delivered = next(
        keyword for keyword in wrapper.keywords if keyword.arg == "publication"
    )
    assert isinstance(delivered.value, ast.Call)
    assert isinstance(delivered.value.func, ast.Attribute)
    assert delivered.value.func.attr == "publication"
    assert (
        isinstance(delivered.value.func.value, ast.Name)
        and delivered.value.func.value.id == PARAMETER_NAME
    )


def test_the_parameter_defaults_to_none_so_existing_surfaces_are_unchanged() -> None:
    wiring = _main_function("_build_production_application_surface")
    # After `*,` the parameter is keyword-only: kwonlyargs + kw_defaults align by index.
    index = next(
        position
        for position, parameter in enumerate(wiring.args.kwonlyargs)
        if parameter.arg == PARAMETER_NAME
    )
    default = wiring.args.kw_defaults[index]
    assert isinstance(default, ast.Constant) and default.value is None
