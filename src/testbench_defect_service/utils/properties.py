"""Read `.properties` files the way the legacy Java connectors did.

There used to be two readers: `migrate` split lines at `=` itself, the running service used
`javaproperties`. They disagreed on what a file says - `C:\\scripts\\x.bat` came out of one
as written and out of the other as `C:scriptsx.bat` - so a configuration could migrate to
something else than the service read from the same file. Everything goes through here now.

The format is `java.util.Properties`: `=`, `:` or whitespace between key and value, `\\`
escapes including `\\uXXXX`, and a trailing `\\` continuing a value on the next line.
"""

from dataclasses import dataclass
from pathlib import Path

import javaproperties

#: Keys whose value keeps its trailing whitespace. The legacy Excel connector trimmed every
#: value but this one: ids were built as prefix plus number, so `Bug ` numbers `Bug 0118`.
UNTRIMMED_KEYS = frozenset({"defect.id.prefix"})


@dataclass(frozen=True)
class PropertiesEntry:
    """One `key=value` entry, with the line it starts on for error messages."""

    line: int
    key: str
    value: str


def decode_properties(data: bytes) -> str:
    """Decode a `.properties` file.

    Java's `Properties.load(InputStream)` - what the legacy connectors used - reads
    ISO-8859-1. A file written for this service may well be UTF-8, though. Bytes that are
    valid UTF-8 are read as such; anything else is ISO-8859-1, which cannot fail. A
    ISO-8859-1 file with an umlaut is practically never valid UTF-8, so both read right.
    """
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("iso-8859-1")


def parse_properties(text: str) -> list[PropertiesEntry]:
    """Parse `.properties` *text* into its entries, in file order, duplicates included.

    Values are trimmed, as the legacy connector trimmed every value it read, except for
    `UNTRIMMED_KEYS`. (`java.util.Properties` itself only drops leading whitespace.)
    """
    entries = []
    line = 1
    for element in javaproperties.parse(text):
        if isinstance(element, javaproperties.KeyValue):
            value = element.value if element.key in UNTRIMMED_KEYS else element.value.strip()
            entries.append(PropertiesEntry(line, element.key.strip(), value))
        line += element.source.count("\n")
    return entries


def read_properties_entries(path: Path) -> list[PropertiesEntry]:
    """Read and parse the `.properties` file at *path*.

    Raises:
        OSError: When the file cannot be read.
    """
    return parse_properties(decode_properties(path.read_bytes()))


def read_properties(path: Path) -> dict[str, str]:
    """Read the `.properties` file at *path* into a dict; a repeated key keeps its last value.

    Raises:
        OSError: When the file cannot be read.
    """
    return {entry.key: entry.value for entry in read_properties_entries(path)}
