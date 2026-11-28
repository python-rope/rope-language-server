# Copyright 2017-2020 Palantir Technologies, Inc.
# Copyright 2021-2025 Python Language Server Contributors.
# Copyright 2026- Rope Language Server Contributors.

from unittest.mock import patch

import pytest

from rols import IS_WIN, hookimpl
from test.test_notebook_document import wait_for_condition
from test.test_utils import send_initialize_request

INITIALIZATION_OPTIONS = {
    "rols": {
        "plugins": {
            "flake8": {"enabled": True},
            "pycodestyle": {"enabled": False},
            "pyflakes": {"enabled": False},
        },
    }
}


@pytest.mark.skipif(IS_WIN, reason="Flaky on Windows")
def test_set_flake8_using_init_opts(client_server_pair) -> None:
    client, server = client_server_pair
    send_initialize_request(client, INITIALIZATION_OPTIONS)
    for key, value in INITIALIZATION_OPTIONS["rols"]["plugins"].items():
        assert server.workspace._config.settings().get("plugins").get(key).get(
            "enabled"
        ) == value.get("enabled")


@pytest.mark.skipif(IS_WIN, reason="Flaky on Windows")
def test_set_flake8_using_workspace_did_change_configuration(
    client_server_pair,
) -> None:
    client, server = client_server_pair
    send_initialize_request(client, None)
    assert (
        server.workspace._config.settings().get("plugins").get("flake8").get("enabled")
        is False
    )

    with patch.object(server.workspace, "update_config") as mock_update_config:
        client._endpoint.notify(
            "workspace/didChangeConfiguration",
            {"settings": INITIALIZATION_OPTIONS},
        )
        wait_for_condition(lambda: mock_update_config.call_count >= 1)

        for key, value in INITIALIZATION_OPTIONS["rols"]["plugins"].items():
            assert server.workspace._config.settings().get("plugins").get(key).get(
                "enabled"
            ) == value.get("enabled")


class _FailingPlugin:
    """A plugin whose hooks raise, as a buggy plugin would."""

    @hookimpl
    def rols_rename(self, config, workspace, document, position, new_name):
        raise RuntimeError("rename failed")

    @hookimpl
    def rols_folding_range(self, config, workspace, document):
        raise RuntimeError("folding failed")


def test_failing_firstresult_hook_returns_none(config, workspace) -> None:
    # A firstresult hook answers with a single object (here a WorkspaceEdit),
    # so a failure must give ``null``, never an empty list, which is not a
    # valid result and which clients choke on.
    config.plugin_manager.register(_FailingPlugin(), name="failing")
    try:
        result = config.plugin_manager.hook.rols_rename(
            config=config,
            workspace=workspace,
            document=None,
            position={"line": 0, "character": 0},
            new_name="x",
        )
        assert result is None
    finally:
        config.plugin_manager.unregister(name="failing")


def test_failing_list_hook_returns_empty_list(config, workspace) -> None:
    config.plugin_manager.register(_FailingPlugin(), name="failing")
    try:
        result = config.plugin_manager.hook.rols_folding_range(
            config=config, workspace=workspace, document=None
        )
        assert result == []
    finally:
        config.plugin_manager.unregister(name="failing")
