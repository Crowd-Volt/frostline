"""Validate closed transition tables shared by the domain machines."""

from collections.abc import Mapping
from enum import Enum
from types import MappingProxyType
from typing import TypeVar

StateTag = TypeVar("StateTag", bound=Enum)
EventTag = TypeVar("EventTag")


class IllegalTransition(ValueError):
    def __init__(self, state: Enum, event: Enum | type[object]) -> None:
        self.state = state
        self.event = event
        name = event.name if isinstance(event, Enum) else event.__name__
        super().__init__(f"{state.name} cannot accept {name}")


def next_state(
    table: tuple[tuple[Enum, EventTag, StateTag], ...],
    state: Enum,
    event: EventTag,
) -> StateTag:
    for source, trigger, target in table:
        if source is state and trigger is event:
            return target
    if isinstance(event, (Enum, type)):
        raise IllegalTransition(state, event)
    raise IllegalTransition(state, type(event))


def index_transitions(
    table: tuple[tuple[Enum, EventTag, StateTag], ...],
) -> Mapping[tuple[Enum, EventTag], StateTag]:
    return MappingProxyType(
        {(source, event): target for source, event, target in table}
    )
