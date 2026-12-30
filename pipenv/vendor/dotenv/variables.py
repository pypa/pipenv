import re
from abc import ABCMeta, abstractmethod
from typing import Iterator, Mapping, Optional, Pattern

_name_end: Pattern[str] = re.compile(r"[}:]")


class Atom(metaclass=ABCMeta):
    def __ne__(self, other: object) -> bool:
        result = self.__eq__(other)
        if result is NotImplemented:
            return NotImplemented
        return not result

    @abstractmethod
    def resolve(self, env: Mapping[str, Optional[str]]) -> str: ...


class Literal(Atom):
    def __init__(self, value: str) -> None:
        self.value = value

    def __repr__(self) -> str:
        return f"Literal(value={self.value})"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, self.__class__):
            return NotImplemented
        return self.value == other.value

    def __hash__(self) -> int:
        return hash((self.__class__, self.value))

    def resolve(self, env: Mapping[str, Optional[str]]) -> str:
        return self.value


class Variable(Atom):
    def __init__(self, name: str, default: Optional[str]) -> None:
        self.name = name
        self.default = default

    def __repr__(self) -> str:
        return f"Variable(name={self.name}, default={self.default})"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, self.__class__):
            return NotImplemented
        return (self.name, self.default) == (other.name, other.default)

    def __hash__(self) -> int:
        return hash((self.__class__, self.name, self.default))

    def resolve(self, env: Mapping[str, Optional[str]]) -> str:
        default = self.default if self.default is not None else ""
        result = env.get(self.name, default)
        return result if result is not None else ""


def parse_variables(value: str) -> Iterator[Atom]:
    """
    Split a value into literals and `${name}` or `${name:-default}` variables.

    This scans the value once, which is faster than searching with a regex.
    """
    cursor = 0
    search_from = 0

    while True:
        start = value.find("${", search_from)
        if start == -1:
            break

        name_end = _name_end.search(value, start + 2)
        if name_end is None:
            break

        end = name_end.start()
        name = value[start + 2 : end]
        default: Optional[str] = None

        if value[end] == ":":
            if not value.startswith(":-", end):
                # Any other `${` before this colon would fail here too.
                search_from = end
                continue
            default_start = end + 2
            end = value.find("}", default_start)
            if end == -1:
                break
            default = value[default_start:end]

        if start > cursor:
            yield Literal(value=value[cursor:start])

        yield Variable(name=name, default=default)
        cursor = search_from = end + 1

    if cursor < len(value):
        yield Literal(value=value[cursor:])
