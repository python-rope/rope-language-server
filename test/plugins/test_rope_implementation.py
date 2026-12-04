# Copyright 2017-2020 Palantir Technologies, Inc.
# Copyright 2021-2025 Python Language Server Contributors.
# Copyright 2026- Rope Language Server Contributors.

"""Go to implementation with Rope (adapted from python-lsp-server PR 644)."""

import os

import pytest

from rols import uris
from rols.plugins import _rope_utils, rope_implementation
from rols.plugins.rope_implementation import rols_implementations

ANIMALS = """\
from abc import ABC, abstractmethod


class Animal(ABC):
    @abstractmethod
    def breathe(self):
        pass

    @property
    @abstractmethod
    def size(self) -> str:
        pass


class WingedAnimal(Animal):
    @abstractmethod
    def fly(self, destination):
        pass


class Bird(WingedAnimal):
    def breathe(self):
        print("*inhales like a bird*")

    def fly(self, destination):
        print("*flies like a bird*")

    @property
    def size(self) -> str:
        return "bird-sized"


print("not a method at all")
"""

FISH = """\
from animals import Animal


class Fish(Animal):
    def breathe(self):
        return "water"
"""


def put(workspace, name, text, on_disk=True):
    path = os.path.join(workspace.root_path, name)
    if on_disk:
        with open(path, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
    uri = uris.from_fs_path(path)
    workspace.put_document(uri, text, version=1)
    return uri


def at(line, start, end):
    return {
        "start": {"line": line, "character": start},
        "end": {"line": line, "character": end},
    }


def implementations(config, workspace, uri, line, character):
    document = workspace.get_document(uri)
    results = rols_implementations(
        config, workspace, document, {"line": line, "character": character}
    )
    return sorted(results, key=lambda r: (r["uri"], r["range"]["start"]["line"]))


def test_implementations(config, workspace):
    uri = put(workspace, "animals.py", ANIMALS)

    # Over 'fly' in WingedAnimal.fly, implemented by Bird.fly.
    assert implementations(config, workspace, uri, 16, 8) == [
        {"uri": uri, "range": at(24, 8, 11)}
    ]


def test_implementations_skipping_one_class(config, workspace):
    uri = put(workspace, "animals.py", ANIMALS)

    # Over 'Animal.breathe', implemented two levels down.
    assert implementations(config, workspace, uri, 5, 8) == [
        {"uri": uri, "range": at(21, 8, 15)}
    ]


def test_implementations_in_other_modules(config, workspace):
    uri = put(workspace, "animals.py", ANIMALS)
    fish = put(workspace, "fish.py", FISH)

    assert implementations(config, workspace, uri, 5, 8) == [
        {"uri": uri, "range": at(21, 8, 15)},
        {"uri": fish, "range": at(4, 8, 15)},
    ]


def test_implementations_in_an_unsaved_document(config, workspace):
    uri = put(workspace, "animals.py", ANIMALS, on_disk=False)

    assert implementations(config, workspace, uri, 5, 8) == [
        {"uri": uri, "range": at(21, 8, 15)}
    ]


def test_implementations_in_other_unsaved_documents(config, workspace):
    # Rope cannot import a module which exists only as a buffer, so the
    # base class is saved, but the subclass is read from its open buffer.
    uri = put(workspace, "animals.py", ANIMALS)
    fish = put(workspace, "fish.py", FISH, on_disk=False)

    assert implementations(config, workspace, uri, 5, 8) == [
        {"uri": uri, "range": at(21, 8, 15)},
        {"uri": fish, "range": at(4, 8, 15)},
    ]


def test_implementations_see_unsaved_changes(config, workspace):
    uri = put(workspace, "animals.py", ANIMALS)
    fish = put(workspace, "fish.py", FISH)
    workspace.put_document(fish, "\n\n" + FISH, version=2)

    assert implementations(config, workspace, uri, 5, 8)[1] == {
        "uri": fish,
        "range": at(6, 8, 15),
    }


def test_implementations_from_a_call(config, workspace):
    source = ANIMALS + "animal = Animal()\nanimal.breathe()\n"
    uri = put(workspace, "animals.py", source)

    assert implementations(config, workspace, uri, 34, 8) == [
        {"uri": uri, "range": at(21, 8, 15)}
    ]


def test_implementations_crlf(config, workspace):
    uri = put(workspace, "animals.py", ANIMALS.replace("\n", "\r\n"))

    assert implementations(config, workspace, uri, 16, 8) == [
        {"uri": uri, "range": at(24, 8, 11)}
    ]


@pytest.mark.xfail(reason="not implemented in Rope", strict=True)
def test_property_implementations(config, workspace):
    uri = put(workspace, "animals.py", ANIMALS)

    # Over 'Animal.size', implemented by the property 'Bird.size'.
    assert implementations(config, workspace, uri, 10, 8) == [
        {"uri": uri, "range": at(28, 8, 12)}
    ]


@pytest.mark.parametrize(
    "line, character",
    [
        (32, 0),  # a call of a function, not a method
        (3, 8),  # a class
        (21, 8),  # a method nobody overrides
        (13, 0),  # nothing at all
    ],
)
def test_no_implementations(config, workspace, line, character):
    uri = put(workspace, "animals.py", ANIMALS)

    assert implementations(config, workspace, uri, line, character) == []


def test_implementations_syntax_error(config, workspace):
    uri = put(workspace, "broken.py", "class A:\n    def f(self):\n        pass\n(\n")

    assert implementations(config, workspace, uri, 1, 8) == []


def test_implementation_request(rols, tmpdir):
    # Installed checkouts load the plugin through its entry point.
    if not rols.config.plugin_manager.is_registered(rope_implementation):
        rols.config.plugin_manager.register(rope_implementation, "rope_implementation")
    assert rols.capabilities()["implementationProvider"] is True

    path = os.path.join(str(tmpdir), "animals.py")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(ANIMALS)
    uri = uris.from_fs_path(path)
    rols.workspace.put_document(uri, ANIMALS)

    assert rols.m_text_document__implementation(
        textDocument={"uri": uri}, position={"line": 16, "character": 8}
    ) == [{"uri": uri, "range": at(24, 8, 11)}]


@pytest.mark.parametrize(
    "source, offset, expected",
    [
        ("ab\ncd", 0, (0, 0)),
        ("ab\ncd", 2, (0, 2)),
        ("ab\ncd", 3, (1, 0)),
        ("ab\r\ncd", 4, (1, 1)),
        ('x = "🦊"; y', 10, (0, 11)),
        ("ab", 99, (0, 2)),
    ],
)
def test_offset_to_utf16_position(source, offset, expected):
    line, character = expected
    assert _rope_utils.offset_to_utf16_position(source, offset) == {
        "line": line,
        "character": character,
    }
