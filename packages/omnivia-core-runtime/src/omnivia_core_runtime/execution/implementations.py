"""Executable implementation bindings for plan steps (B2 D2).

A plan may name any ``component_id``. A plan naming an implementation nothing can
dispatch is sealable and not runnable -- the sealed-artifact-nothing-consumes defect the
B2 definition exists to remove, one layer down. So the components a plan may name are
listed here, with the version that is admitted and the execution classes each one serves,
and ``require_sealable`` refuses anything not listed BEFORE the plan is stored.

This is the binding mechanism, not an authoring catalogue: one entry (the chat turn) and
the place a second entry would go. A DETERMINISTIC step is deliberately not listed here;
those resolve through ``DeterministicImplementationRegistry`` at dispatch, which is their
existing mechanism, and this module does not duplicate it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from omnivia_core_runtime.execution.profile import canonical_hash
from omnivia_core_runtime.execution.workflow import EXECUTION_CLASS_AGENT

#: The component the B2 pilot's single step names.
CHAT_TURN_COMPONENT_ID: Final = "chat.turn"
CHAT_TURN_COMPONENT_VERSION: Final = "1.0.0"

#: What the dispatcher looks up for that component. It is the existing chat generation
#: executor -- the binding's whole job is to say that the admitted plan reaches it.
CHAT_TURN_DISPATCH: Final = "chat.generation.executor"


@dataclass(frozen=True, slots=True)
class BuiltinImplementation:
    """One component implementation this runtime can actually dispatch."""

    component_id: str
    version: str
    execution_classes: frozenset[str]
    dispatch: str

    def digest(self) -> str:
        """The implementation's own address, for a binding to pin.

        Derived from the four fields rather than stored, so two registrations that differ
        in any of them cannot share an address -- and so the binding does not have to
        invent a build hash for a built-in.
        """
        return canonical_hash(
            {
                "component_id": self.component_id,
                "version": self.version,
                "execution_classes": sorted(self.execution_classes),
                "dispatch": self.dispatch,
            }
        )


#: Every implementation a sealed plan may name, in one place so a reader can see the
#: whole admitted set at once.
BUILTIN_IMPLEMENTATIONS: Final = (
    BuiltinImplementation(
        component_id=CHAT_TURN_COMPONENT_ID,
        version=CHAT_TURN_COMPONENT_VERSION,
        execution_classes=frozenset({EXECUTION_CLASS_AGENT}),
        dispatch=CHAT_TURN_DISPATCH,
    ),
)


class UnsealableImplementation(Exception):
    """A plan names a component that cannot be dispatched.

    Not an ``ExecutionRefused``: this is refused at seal, in the storage layer, before any
    execution exists to refuse. The message names the step and the component, because the
    author needs to know which step to change.
    """


def builtin(component_id: str, version: str | None = None) -> BuiltinImplementation | None:
    """The binding for ``component_id``, or ``None`` when nothing here can dispatch it."""
    for entry in BUILTIN_IMPLEMENTATIONS:
        if entry.component_id == component_id and (
            version is None or entry.version == version
        ):
            return entry
    return None


def require_sealable(plan: object) -> None:
    """Refuse a plan whose agent steps name no dispatachable implementation.

    Reads only ``steps``, each with ``step_id``, ``component_id``, ``component_version``
    and ``execution_class`` -- the four fields the seal already stores -- so a caller does
    not have to hand it a particular plan class.
    """
    for step in plan.steps:  # type: ignore[attr-defined]
        if step.execution_class != EXECUTION_CLASS_AGENT:
            continue
        entry = builtin(step.component_id, step.component_version)
        if entry is None:
            known = ", ".join(
                f"{e.component_id}@{e.version}" for e in BUILTIN_IMPLEMENTATIONS
            )
            raise UnsealableImplementation(
                f"step {step.step_id!r} names agent implementation "
                f"{step.component_id!r} version {step.component_version!r}, which this "
                f"runtime cannot dispatch (known: {known or 'none'})"
            )
        if EXECUTION_CLASS_AGENT not in entry.execution_classes:
            raise UnsealableImplementation(
                f"step {step.step_id!r} names {step.component_id!r} as "
                f"{EXECUTION_CLASS_AGENT}, but that implementation serves "
                f"{sorted(entry.execution_classes)}"
            )
