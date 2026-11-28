# Copyright 2017-2020 Palantir Technologies, Inc.
# Copyright 2021-2025 Python Language Server Contributors.
# Copyright 2026- Rope Language Server Contributors.

import os

import pytest
from pylsp_jsonrpc.exceptions import JsonRpcException

from rols import lsp, uris
from rols.config.config import Config
from rols.plugins.rope_rename import rols_rename
from rols.workspace import Document

DOC_NAME = "test1.py"
DOC = """class Test1():
    pass

class Test2(Test1):
    pass
"""

DOC_NAME_EXTRA = "test2.py"
DOC_EXTRA = """from test1 import Test1
x = Test1()
"""

DOC_NAME_SIMPLE = "test3.py"
DOC_SIMPLE = "foo = 12"


@pytest.fixture
def tmp_workspace(temp_workspace_factory):
    return temp_workspace_factory(
        {DOC_NAME: DOC, DOC_NAME_EXTRA: DOC_EXTRA, DOC_NAME_SIMPLE: DOC_SIMPLE}
    )


DOCUMENT_CHANGES = {"workspace": {"workspaceEdit": {"documentChanges": True}}}


@pytest.fixture
def dc_config(workspace):
    """A config whose client supports versioned ``documentChanges``."""
    return Config(workspace.root_uri, {}, 0, DOCUMENT_CHANGES)


def test_jedi_rename(tmp_workspace, dc_config) -> None:
    # rename the `Test1` class
    position = {"line": 0, "character": 6}
    DOC_URI = uris.from_fs_path(os.path.join(tmp_workspace.root_path, DOC_NAME))
    doc = Document(DOC_URI, tmp_workspace)

    result = rols_rename(dc_config, tmp_workspace, doc, position, "ShouldBeRenamed")
    assert len(result.keys()) == 1

    changes = result.get("documentChanges")
    assert len(changes) == 2

    assert changes[0]["textDocument"]["uri"] == doc.uri
    assert changes[0]["textDocument"]["version"] == doc.version
    assert changes[0].get("edits") == [
        {
            "range": {
                "start": {"line": 0, "character": 0},
                "end": {"line": 1, "character": 0},
            },
            "newText": "class ShouldBeRenamed():\n",
        },
        {
            "range": {
                "start": {"line": 3, "character": 0},
                "end": {"line": 4, "character": 0},
            },
            "newText": "class Test2(ShouldBeRenamed):\n",
        },
    ]

    path = os.path.join(tmp_workspace.root_path, DOC_NAME_EXTRA)
    uri_extra = uris.from_fs_path(path)
    assert changes[1]["textDocument"]["uri"] == uri_extra
    assert (
        changes[1]["textDocument"]["version"]
        == tmp_workspace.get_document(uri_extra).version
    )
    assert changes[1].get("edits") == [
        {
            "range": {
                "start": {"line": 0, "character": 0},
                "end": {"line": 2, "character": 0},
            },
            "newText": "from test1 import ShouldBeRenamed\nx = ShouldBeRenamed()\n",
        }
    ]


def test_rename_replaces_line_without_eol(tmp_workspace, dc_config) -> None:
    # Regression test for issue python-lsp/python-lsp-server#413: the last
    # line has no end-of-line, and it must be replaced, not prepended to.
    DOC_URI = uris.from_fs_path(os.path.join(tmp_workspace.root_path, DOC_NAME_SIMPLE))
    doc = Document(DOC_URI, tmp_workspace)

    result = rols_rename(
        dc_config, tmp_workspace, doc, {"line": 0, "character": 0}, "bar"
    )
    (change,) = result["documentChanges"]
    assert change["textDocument"] == {"uri": doc.uri, "version": doc.version}
    assert change["edits"] == [
        {
            "range": {
                "start": {"line": 0, "character": 0},
                "end": {"line": 0, "character": 8},
            },
            "newText": "bar = 12",
        }
    ]


def test_rename_returns_changes_without_document_changes(tmp_workspace, config):
    # Clients that do not announce ``documentChanges`` get plain ``changes``.
    DOC_URI = uris.from_fs_path(os.path.join(tmp_workspace.root_path, DOC_NAME_SIMPLE))
    doc = Document(DOC_URI, tmp_workspace)

    result = rols_rename(config, tmp_workspace, doc, {"line": 0, "character": 0}, "bar")
    assert result == {
        "changes": {
            doc.uri: [
                {
                    "range": {
                        "start": {"line": 0, "character": 0},
                        "end": {"line": 0, "character": 8},
                    },
                    "newText": "bar = 12",
                }
            ]
        }
    }


def test_rename_in_never_saved_document(workspace, config) -> None:
    # The document is open in the editor but has never been written to
    # disk; Rope must rename it from the buffer.
    path = os.path.join(workspace.root_path, "unsaved.py")
    assert not os.path.exists(path)
    uri = uris.from_fs_path(path)
    workspace.put_document(uri, 'myvar = 6\nprint(f"{myvar}")\n')
    doc = workspace.get_document(uri)

    result = rols_rename(config, workspace, doc, {"line": 0, "character": 0}, "yourvar")
    assert result == {
        "changes": {
            uri: [
                {
                    "range": {
                        "start": {"line": 0, "character": 0},
                        "end": {"line": 2, "character": 0},
                    },
                    "newText": 'yourvar = 6\nprint(f"{yourvar}")\n',
                }
            ]
        }
    }
    assert not os.path.exists(path)


def test_rename_to_the_same_name_returns_null(tmp_workspace, config) -> None:
    DOC_URI = uris.from_fs_path(os.path.join(tmp_workspace.root_path, DOC_NAME_SIMPLE))
    doc = Document(DOC_URI, tmp_workspace)
    assert (
        rols_rename(config, tmp_workspace, doc, {"line": 0, "character": 0}, "foo")
        is None
    )


def test_rename_error_is_request_failed(tmp_workspace, config) -> None:
    # Rope refuses to rename something that is not a name; the client gets
    # a JSON-RPC error carrying Rope's message instead of a bogus edit.
    DOC_URI = uris.from_fs_path(os.path.join(tmp_workspace.root_path, DOC_NAME_SIMPLE))
    doc = Document(DOC_URI, tmp_workspace)
    with pytest.raises(JsonRpcException) as excinfo:
        rols_rename(config, tmp_workspace, doc, {"line": 0, "character": 4}, "bar")
    assert excinfo.value.code == lsp.ErrorCodes.RequestFailed
    assert excinfo.value.message.startswith("Rope: ")
