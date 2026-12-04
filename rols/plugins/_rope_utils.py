# Copyright 2017-2020 Palantir Technologies, Inc.
# Copyright 2021-2025 Python Language Server Contributors.
# Copyright 2026- Rope Language Server Contributors.

"""Shared helpers for the Rope-based language features.

These utilities centralise the boilerplate needed to talk to Rope from the
individual plugins: building a project, resolving the on-disk resource for a
document (falling back gracefully for in-memory documents such as notebook
cells) and translating between Rope's character offsets and LSP positions.
"""

import logging
import os.path

from rols import uris

log = logging.getLogger(__name__)


def get_project(config, workspace, document):
    """Build the Rope project for the given document.

    Returns ``None`` if the project cannot be built.
    """
    rope_config = config.settings(document_path=document.path).get("rope", {})
    try:
        return workspace._rope_project_builder(rope_config, document.path)
    except Exception as e:  # pragma: no cover - defensive
        log.warning("Failed to build Rope project: %s", e)
        return None


def get_resource(project, document):
    """Resolve the Rope resource backing ``document`` within ``project``.

    In-memory-only documents (notebook cells, transient temp documents) or
    documents that live outside the project root have no usable on-disk
    resource; ``None`` is returned in that case so callers can fall back to a
    source-only request.
    """
    if project is None:
        return None

    try:
        resource = path_to_resource(project, document.path)
    except Exception:
        return None

    if resource is None or not resource.exists():
        return None

    # Only use the on-disk resource when its contents match the in-memory
    # document. Rope resolves same-module definitions/occurrences from the
    # resource on disk, so a stale buffer (unsaved edits, or a transient test
    # document whose path points elsewhere) would yield mismatched offsets.
    # Falling back to ``None`` keeps Rope working from the provided source.
    try:
        if resource.read() != document.source:
            return None
    except Exception:
        return None

    return resource


def path_to_resource(project, path):
    """Resolve ``path`` to a Rope ``Resource``.

    This mimics ``rope.base.libutils.path_to_resource``, which would do the
    same job but goes through ``rope.base.libutils.relative`` - a function
    deprecated in Rope (calling it emits a DeprecationWarning on every
    document open, so it is avoided here).

    Returns ``None`` if the path lies outside the project root, the same way
    the library function does via ``get_no_project()``.
    """
    if project is None:
        return None

    if path == project.address:
        return project.get_resource("")

    if path.startswith(project.address + os.path.sep):
        return project.get_resource(os.path.relpath(path, project.address))

    from rope.base.project import get_no_project

    return get_no_project().get_resource(path)


def get_file(project, path):
    """Return the Rope file for ``path``, which need not exist on disk.

    ``project.get_resource()`` insists on an existing file, so a buffer
    that has not been saved yet would be rejected although the overlay
    can serve its text.
    """
    if path.startswith(project.address + os.path.sep):
        return project.get_file(os.path.relpath(path, project.address))

    from rope.base.project import get_no_project

    return get_no_project().get_file(path)


def offset_to_position(source, offset):
    """Convert a 0-based character offset in ``source`` to an LSP position."""
    line = source.count("\n", 0, offset)
    last_newline = source.rfind("\n", 0, offset)
    character = offset - (last_newline + 1)
    return {"line": line, "character": character}


def region_to_range(source, start, end):
    """Convert a ``(start, end)`` offset region to an LSP range."""
    return {
        "start": offset_to_position(source, start),
        "end": offset_to_position(source, end),
    }


def resource_source(resource, document):
    """Return the source code for ``resource``.

    Falls back to the document source when the resource is ``None`` (i.e. the
    location lives in the current in-memory module) or cannot be read.
    """
    if resource is None:
        return document.source
    try:
        return resource.read()
    except Exception:
        return document.source


def resource_uri(resource, document):
    """Return the document URI for ``resource``.

    Falls back to the current document URI for in-memory resources.
    """
    if resource is None:
        return document.uri
    try:
        return uris.from_fs_path(resource.real_path)
    except Exception:
        return document.uri


def normalize_newlines(text):
    """Convert ``\\r\\n`` and ``\\r`` line endings to ``\\n``, as Rope does."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def newline_of(text):
    """Return the line ending ``text`` uses, defaulting to ``\\n``."""
    if "\r\n" in text:
        return "\r\n"
    if "\r" in text:
        return "\r"
    return "\n"


def utf16_length(text):
    """Return the number of UTF-16 code units used by an LSP string."""
    return len(text.encode("utf-16-le", errors="surrogatepass")) // 2


def offset_to_utf16_position(source, offset):
    """Convert an offset into Rope's text to an LSP UTF-16 position.

    The inverse of :func:`position_to_offset`: ``offset`` counts Unicode
    code points in ``source`` with its line endings normalised to ``\\n``.
    """
    source = normalize_newlines(source)
    offset = min(max(offset, 0), len(source))
    line_start = source.rfind("\n", 0, offset) + 1
    return {
        "line": source.count("\n", 0, offset),
        "character": utf16_length(source[line_start:offset]),
    }


def utf16_range(source, start, end):
    """Convert a ``(start, end)`` region of Rope's text to an LSP range."""
    return {
        "start": offset_to_utf16_position(source, start),
        "end": offset_to_utf16_position(source, end),
    }


def position_to_offset(source, position):
    """Convert an LSP UTF-16 position to an offset into Rope's text.

    Rope normalises line endings to ``\\n`` and counts Unicode code points.
    Positions past the end of a line or the document are clamped. A position
    inside a surrogate pair is clamped to the start of that character.
    """
    source = normalize_newlines(source)
    lines = source.split("\n")
    line = max(position.get("line", 0), 0)
    character = max(position.get("character", 0), 0)
    if line >= len(lines):
        return len(source)
    offset = sum(len(text) + 1 for text in lines[:line])
    for char in lines[line]:
        units = 2 if ord(char) > 0xFFFF else 1
        if character < units:
            break
        character -= units
        offset += 1
    return offset
