# Copyright 2017-2020 Palantir Technologies, Inc.
# Copyright 2021-2025 Python Language Server Contributors.
# Copyright 2026- Rope Language Server Contributors.

"""Rename a symbol with Rope.

Rope reads the open documents through the workspace overlay (see
:mod:`rols.plugins._rope_overlay`), so the rename works on what the user
sees in the editor, including unsaved changes and documents that have
never been written to disk. The result is a minimal ``WorkspaceEdit``
computed against the same text.
"""

import logging
import os.path

from pylsp_jsonrpc.exceptions import JsonRpcException
from rope.base.exceptions import RopeError
from rope.refactor.rename import Rename

from rols import hookimpl, lsp
from rols.plugins import _rope_edits, _rope_utils

log = logging.getLogger(__name__)


def _failed(message):
    return JsonRpcException(f"Rope: {message}", code=lsp.ErrorCodes.RequestFailed)


def _resource(project, path):
    """Return the Rope file for ``path``, which need not exist on disk.

    ``project.get_resource()`` insists on an existing file, so a buffer
    that has not been saved yet would be rejected although the overlay
    can serve its text.
    """
    if path.startswith(project.address + os.path.sep):
        return project.get_file(os.path.relpath(path, project.address))

    from rope.base.project import get_no_project

    return get_no_project().get_file(path)


@hookimpl
def rols_rename(config, workspace, document, position, new_name):
    log.debug(
        "Executing rename of %s to %s", document.word_at_position(position), new_name
    )

    project = _rope_utils.get_project(config, workspace, document)
    if project is None:
        raise _failed("cannot build a project for this document.")

    resource = _resource(project, document.path)
    source = _rope_utils.normalize_newlines(document.source)
    try:
        text = resource.read()
    except Exception as exc:
        log.debug("Rope cannot read %s", document.path, exc_info=True)
        raise _failed(f"cannot read {document.path}.") from exc
    if text != source:
        # Only documents inside the project go through the overlay; Rope
        # would rename the file on disk and the edit would throw away the
        # unsaved changes.
        raise _failed("save the document before renaming in it.")

    # Rope looks for occurrences only in the project's files on disk, so
    # a document that has not been saved yet has to be named explicitly.
    resources = None
    if not resource.exists():
        resources = [*project.get_python_files(), resource]

    try:
        rename = Rename(
            project, resource, _rope_utils.position_to_offset(document.source, position)
        )
        changeset = rename.get_changes(
            new_name, in_hierarchy=True, docs=True, resources=resources
        )
        log.debug("Finished rename: %s", changeset.changes)
        edit = _rope_edits.changeset_to_workspace_edit(
            workspace,
            changeset,
            document_changes=_rope_edits.supports_document_changes(config),
            first_uri=document.uri,
        )
    except RopeError as exc:
        raise _failed(exc) from exc

    # ``None`` (sent as ``null``) when the new name changes nothing.
    return edit
