"""Command declarations shared by the CLI, code mode, and reference generators."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import Field, dataclass, field, fields
from enum import Enum
from importlib import import_module
from typing import TYPE_CHECKING, Generic, Protocol, TypedDict, TypeVar, cast

from .host import Host

if TYPE_CHECKING:
    from typing import Unpack

    from _typeshed import DataclassInstance


class Route(Enum):
    LOCAL = "local"
    MEMBER = "member"
    REMOTE = "remote"
    CODE_MODE = "code-mode"


class Converter(Enum):
    COORD_OR_REF = "coord_or_ref"
    DURATION = "dur_syntax"
    MINUTES = "minutes"
    MILLISECONDS = "dur_ms"
    ORDERED_ARG = "_OrderedArg"


class Visibility(Enum):
    PUBLIC = "public"
    ADVANCED = "advanced"
    HIDDEN = "hidden"


class FlagOptions(TypedDict, total=False):
    convert: Converter | Callable[[str], object]
    help: str
    visibility: Visibility
    choices: Iterable[object]
    action: Converter | str | type[argparse.Action]
    nargs: int | str
    metavar: str | tuple[str, ...]
    const: object
    required: bool
    dest: str
    group: str


class ArgparseOptions(TypedDict, total=False):
    type: Callable[[str], object]
    default: object
    help: str
    choices: Iterable[object]
    action: str | type[argparse.Action]
    nargs: int | str
    dest: str
    metavar: str | tuple[str, ...]
    const: object
    required: bool


@dataclass(frozen=True, slots=True)
class Flag:
    names: tuple[str, ...]
    convert: Converter | Callable[[str], object] | None = None
    help: str | None = None
    visibility: Visibility = Visibility.PUBLIC
    choices: Iterable[object] | None = None
    action: Converter | str | type[argparse.Action] | None = None
    nargs: int | str | None = None
    metavar: str | tuple[str, ...] | None = None
    const: object = None
    required: bool = False
    dest: str | None = None
    group: str | None = None

    def add(
        self,
        parser: argparse._ActionsContainer,
        destination: str,
        default: object,
        *,
        advanced: bool,
        converters: Mapping[Converter, Callable[[str], object]],
        actions: Mapping[Converter, type[argparse.Action]],
        help_suffix: str,
    ) -> None:
        options: ArgparseOptions = {
            "default": list(default) if isinstance(default, tuple) else default
        }
        if self.names[0].startswith("-"):
            options["dest"] = self.dest or destination
            if self.required:
                options["required"] = True
        if self.visibility is Visibility.HIDDEN or (
            self.visibility is Visibility.ADVANCED and not advanced
        ):
            options["help"] = argparse.SUPPRESS
        elif self.help is not None:
            options["help"] = self.help + help_suffix
        if self.convert is not None:
            options["type"] = (
                converters[self.convert]
                if isinstance(self.convert, Converter)
                else self.convert
            )
        if self.choices is not None:
            options["choices"] = self.choices
        if self.action is not None:
            options["action"] = (
                actions[self.action]
                if isinstance(self.action, Converter)
                else self.action
            )
        if self.nargs is not None:
            options["nargs"] = self.nargs
        if self.metavar is not None:
            options["metavar"] = self.metavar
        if self.const is not None:
            options["const"] = self.const
        parser.add_argument(*self.names, **options)


Value = TypeVar("Value")


# The declaration returns the default's type for dataclass field checking.
def flag(default: Value, *names: str, **options: Unpack[FlagOptions]) -> Value:
    return field(default=default, metadata={"flag": Flag(names, **options)})


@dataclass(frozen=True, slots=True)
class CodeMode:
    args: tuple[tuple[tuple[str, str], ...], ...]
    reply: str
    doc: str | None = None

    def manifest(self) -> dict[str, object]:
        contract: dict[str, object] = {
            "args": [dict(variant) for variant in self.args],
            "reply": self.reply,
        }
        if self.doc is not None:
            contract = {"doc": self.doc, **contract}
        return contract


Result = dict[str, object]
Args = TypeVar("Args", bound="DataclassInstance")
Effect = TypeVar("Effect")
Reply = TypeVar("Reply", bound=Result | None)


@dataclass(frozen=True, slots=True)
class LazyHandler(Generic[Args, Reply]):
    """Resolve a command implementation on dispatch or explicit inspection."""

    module: str
    name: str

    def resolve(self) -> Callable[[Args, Host], Reply]:
        return cast(
            Callable[[Args, Host], Reply],
            getattr(import_module(f".{self.module}", __package__), self.name),
        )

    def __call__(self, args: Args, host: Host) -> Reply:
        return self.resolve()(args, host)


class AddParser(Protocol):
    def __call__(self, name: str, **kwargs: object) -> argparse.ArgumentParser: ...


@dataclass(frozen=True, slots=True)
class Command(Generic[Args, Effect, Reply]):
    name: str
    args_type: type[Args]
    handler: Callable[[Args, Effect], Reply]
    routes: frozenset[Route]
    summary: str | None = None
    description: str | None = None
    examples: tuple[str, ...] = ()
    code_mode: CodeMode | None = None
    manifest_routes: Mapping[str, Mapping[str, object]] = field(default_factory=dict)
    manifest_verbs: Mapping[str, Mapping[str, object]] = field(default_factory=dict)

    def add_parser(
        self,
        add: AddParser,
        *,
        advanced: bool,
        converters: Mapping[Converter, Callable[[str], object]],
        actions: Mapping[Converter, type[argparse.Action]],
        help_suffixes: Mapping[str, str],
        name: str | None = None,
        examples: tuple[str, ...] | None = None,
    ) -> argparse.ArgumentParser:
        options: dict[str, object] = {}
        if self.summary is not None:
            options["help"] = self.summary
        if self.description is not None:
            options["description"] = self.description
        examples = self.examples if examples is None else examples
        if examples:
            options["formatter_class"] = argparse.RawDescriptionHelpFormatter
            options["epilog"] = "examples:\n" + "\n".join(
                f"  {line}" for line in examples
            )
        parser = add(name or self.name, **options)
        groups: dict[str, argparse._MutuallyExclusiveGroup] = {}
        for option in command_fields(self.args_type):
            specification: Flag = option.metadata["flag"]
            group = specification.group
            if group is not None and group not in groups:
                groups[group] = parser.add_mutually_exclusive_group()
            specification.add(
                parser if group is None else groups[group],
                option.name,
                option.default,
                advanced=advanced,
                converters=converters,
                actions=actions,
                help_suffix=help_suffixes.get(option.name, ""),
            )
        return parser

    def bind(self, namespace: argparse.Namespace) -> Args:
        values = vars(namespace)
        arguments = {
            option.name: freeze_argument(values[option.name])
            for option in fields(self.args_type)
            if option.name in values
        }
        return self.args_type(**arguments)


def command_fields(args_type: type[DataclassInstance]) -> Iterable[Field[object]]:
    return (option for option in fields(args_type) if "flag" in option.metadata)


def freeze_argument(value: object) -> object:
    if isinstance(value, list):
        return tuple(value)
    return value


class CommandSurface(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def code_mode(self) -> CodeMode | None: ...
    @property
    def examples(self) -> tuple[str, ...]: ...


def code_mode_contracts(
    commands: Sequence[CommandSurface],
) -> dict[str, dict[str, object]]:
    return {
        command.name: contract.manifest()
        for command in commands
        if (contract := command.code_mode) is not None
    }
