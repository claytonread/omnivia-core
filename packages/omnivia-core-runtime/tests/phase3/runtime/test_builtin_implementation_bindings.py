"""D2: a plan may name only an implementation this runtime can dispatch."""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from omnivia_core_runtime.execution.implementations import (
    BUILTIN_IMPLEMENTATIONS,
    CHAT_TURN_COMPONENT_ID,
    CHAT_TURN_COMPONENT_VERSION,
    CHAT_TURN_DISPATCH,
    UnsealableImplementation,
    builtin,
    require_sealable,
)
from omnivia_core_runtime.execution.workflow import (
    EXECUTION_CLASS_AGENT,
    EXECUTION_CLASS_DETERMINISTIC,
)


@dataclass(frozen=True)
class _Step:
    step_id: str
    component_id: str
    component_version: str
    execution_class: str


@dataclass(frozen=True)
class _Plan:
    steps: tuple[_Step, ...]


def test_the_chat_turn_is_registered_with_the_executor_it_dispatches() -> None:
    entry = builtin(CHAT_TURN_COMPONENT_ID, CHAT_TURN_COMPONENT_VERSION)
    assert entry is not None
    assert EXECUTION_CLASS_AGENT in entry.execution_classes
    assert entry.dispatch == CHAT_TURN_DISPATCH
    # One entry is the whole admitted set at this point in B2; a second would be a
    # second decision, not a drive-by addition.
    assert len(BUILTIN_IMPLEMENTATIONS) == 1


def test_a_plan_naming_a_registered_agent_step_is_sealable() -> None:
    require_sealable(
        _Plan((_Step("step", CHAT_TURN_COMPONENT_ID, CHAT_TURN_COMPONENT_VERSION, EXECUTION_CLASS_AGENT),))
    )


@pytest.mark.parametrize(
    ("component", "version"),
    [
        ("chat.turn.v2", CHAT_TURN_COMPONENT_VERSION),  # the wrong component
        (CHAT_TURN_COMPONENT_ID, "2.0.0"),  # the right component, a version nobody registered
        (CHAT_TURN_COMPONENT_ID, ""),  # no version at all
    ],
)
def test_an_unknown_agent_implementation_is_not_sealable(component: str, version: str) -> None:
    plan = _Plan((_Step("step", component, version, EXECUTION_CLASS_AGENT),))
    with pytest.raises(UnsealableImplementation) as refused:
        require_sealable(plan)
    assert "step 'step'" in str(refused.value)
    assert repr(component) in str(refused.value)
    assert "known: chat.turn@1.0.0" in str(refused.value)


def test_an_agent_step_naming_an_implementation_that_serves_another_class_is_refused() -> None:
    """Registered is not enough: the class it is named as has to be one it serves."""
    from omnivia_core_runtime.execution import implementations

    entry = _Fake("chat.other", "1", frozenset({EXECUTION_CLASS_DETERMINISTIC}), "x")
    original = implementations.BUILTIN_IMPLEMENTATIONS
    implementations.BUILTIN_IMPLEMENTATIONS = (*original, entry)  # type: ignore[assignment]
    try:
        plan = _Plan((_Step("step", "chat.other", "1", EXECUTION_CLASS_AGENT),))
        with pytest.raises(UnsealableImplementation) as refused:
            require_sealable(plan)
        assert "serves" in str(refused.value)
    finally:
        implementations.BUILTIN_IMPLEMENTATIONS = original  # type: ignore[assignment]


def _Fake(component_id, version, classes, dispatch):
    from omnivia_core_runtime.execution.implementations import BuiltinImplementation

    return BuiltinImplementation(
        component_id=component_id,
        version=version,
        execution_classes=classes,
        dispatch=dispatch,
    )
