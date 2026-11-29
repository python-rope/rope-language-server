# Copyright 2017-2020 Palantir Technologies, Inc.
# Copyright 2021-2025 Python Language Server Contributors.
# Copyright 2026- Rope Language Server Contributors.

"""Go to the implementations of a method with Rope.

Answers ``textDocument/implementation`` with the methods overriding the
method under the cursor, in subclasses anywhere in the project. Where
``textDocument/definition`` moves up the class hierarchy, this moves down
it. Rope reads the open documents through the workspace overlay, so the
search sees unsaved changes.

Adapted from python-lsp-server PR 644 by smheidrich.
"""

import logging
import os.path

from rope.base.exceptions import BadIdentifierError, RopeError
from rope.contrib.findit import find_implementations

from rols import hookimpl, uris
from rols.plugins import _rope_utils
from rols.workspace import Cell, Document

log = logging.getLogger(__name__)


@hookimpl
def rols_settings():
    return {"plugins": {"rope_implementation": {"enabled": True}}}


def _search_resources(project, workspace, resource):
    """Return the files to search, or ``None`` for Rope's default.

    Rope searches only the project's Python files on disk, so open
    documents which have not been saved yet, including the current one,
    have to be named explicitly.
    """
    unsaved = [] if resource.exists() else [resource]
    for document in list(workspace.documents.values()):
        if not isinstance(document, Document) or isinstance(document, Cell):
            continue
        path = document.path
        if not path.endswith((".py", ".pyi")):
            continue
        if not path.startswith(project.address + os.path.sep):
            continue
        other = _rope_utils.get_file(project, path)
        if not other.exists() and other not in unsaved:
            unsaved.append(other)
    if not unsaved:
        return None
    return [*project.get_python_files(), *unsaved]


@hookimpl
def rols_implementations(config, workspace, document, position):
    project = _rope_utils.get_project(config, workspace, document)
    if project is None:
        return []

    resource = _rope_utils.get_file(project, document.path)
    resources = _search_resources(project, workspace, resource)

    offset = _rope_utils.position_to_offset(document.source, position)
    try:
        locations = find_implementations(project, resource, offset, resources)
    except BadIdentifierError as exc:
        # Not on a method, or a name Rope cannot resolve.
        log.debug("No implementations at %s: %s", position, exc)
        return []
    except (RopeError, SyntaxError, ValueError) as exc:
        log.debug("Failed to run Rope find_implementations: %s", exc)
        return []

    sources = {}
    results = []
    for location in locations:
        if location.resource not in sources:
            try:
                sources[location.resource] = location.resource.read()
            except Exception:
                log.debug("Cannot read %s", location.resource.path, exc_info=True)
                sources[location.resource] = None
        source = sources[location.resource]
        if source is None:
            continue
        start, end = location.region
        results.append(
            {
                "uri": uris.from_fs_path(location.resource.real_path),
                "range": _rope_utils.utf16_range(source, start, end),
            }
        )
    return results
