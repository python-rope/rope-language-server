# Copyright 2017-2020 Palantir Technologies, Inc.
# Copyright 2021-2025 Python Language Server Contributors.
# Copyright 2026- Rope Language Server Contributors.

import textwrap
import threading
from typing import Any, cast
from unittest.mock import Mock, patch

import parso
import pytest
from rope.base.exceptions import InterruptedTaskError
from rope.base.resources import Resource
from rope.contrib.autoimport.defs import SearchResult, Source
from rope.contrib.autoimport.sqlite import AutoImport

from rols import IS_WIN, lsp, uris
from rols.config.config import Config
from rols.plugins._rope_task_handle import PylspTaskHandle
from rols.plugins.rope_autoimport import (
    AutoimportCache,
    _get_score,
    _process_statements,
    _should_insert,
    cache,
    get_name_or_module,
    get_names,
)
from rols.plugins.rope_autoimport import (
    rols_completions as rols_autoimport_completions,
)
from rols.workspace import Workspace
from test.test_notebook_document import wait_for_condition
from test.test_utils import (
    CALL_TIMEOUT_IN_SECONDS,
    send_initialize_request,
    send_notebook_did_open,
)

DOC_URI = uris.from_fs_path(__file__)

# Modules the autoimport tests actually assert on.  Indexing every
# module on sys.path (stdlib plus numpy, pandas, PyQt6, ... from the
# test extras) takes over a minute per index build, so the tests use
# this short list instead.  The full index is still exercised by
# test_autoimport_full_module_index, which is marked as slow.
TEST_INDEX_MODULES = ["os", "sys", "pathlib", "typing"]


def index_test_modules_only():
    """Patch AutoImport to index only TEST_INDEX_MODULES by default."""
    original = AutoImport.generate_modules_cache

    def generate_limited_modules_cache(self, modules=None, **kwargs):
        if modules is None:
            modules = TEST_INDEX_MODULES
        return original(self, modules, **kwargs)

    return patch.object(
        AutoImport, "generate_modules_cache", generate_limited_modules_cache
    )


@pytest.fixture
def limited_module_index():
    with index_test_modules_only():
        yield


@pytest.mark.parametrize("feature", ["completions", "code_actions"])
def test_suggestions_share_one_insertion_lookup(feature):
    autoimport = Mock()
    autoimport.find_insertion_line.return_value = 3
    document = Mock(source="import os\n\ndata")
    suggestions = [
        SearchResult(
            f"from example import data_{index}",
            f"data_{index}",
            Source.PROJECT.value,
            lsp.CompletionItemKind.Function,
        )
        for index in range(100)
    ]
    results = list(
        _process_statements(suggestions, DOC_URI, "data", autoimport, document, feature)
    )
    assert len(results) == 100
    autoimport.find_insertion_line.assert_called_once_with(document.source)
    for result, suggestion in zip(results, suggestions):
        edits = (
            result["additionalTextEdits"]
            if feature == "completions"
            else result["edit"]["changes"][DOC_URI]
        )
        assert edits == [
            {
                "range": {
                    "start": {"line": 2, "character": 0},
                    "end": {"line": 2, "character": 0},
                },
                "newText": suggestion.import_statement + "\n",
            }
        ]


@pytest.mark.parametrize("filtered", [False, True])
def test_no_insertion_lookup_without_accepted_suggestions(filtered):
    autoimport = Mock()
    autoimport.find_insertion_line.return_value = 3
    suggestions = (
        [SearchResult("import data", "data", Source.PROJECT.value, 9)]
        if filtered
        else []
    )
    with patch("rols.plugins.rope_autoimport._get_score", return_value=100001):
        assert not list(
            _process_statements(suggestions, DOC_URI, "data", autoimport, Mock())
        )
    autoimport.find_insertion_line.assert_not_called()


def contains_autoimport_completion(suggestion: dict[str, Any], module: str) -> bool:
    """Checks if `suggestion` contains an autoimport completion for `module`."""
    return suggestion.get("label", "") == module and "import" in suggestion.get(
        "detail", ""
    )


def contains_autoimport_quickfix(suggestion: dict[str, Any], module: str) -> bool:
    """Checks if `suggestion` contains an autoimport quick fix for `module`."""
    return suggestion.get("title", "") == f"import {module}"


@pytest.fixture(scope="session")
def autoimport_workspace(tmp_path_factory) -> Workspace:
    "Special autoimport workspace. Persists across sessions to make in-memory sqlite3 database fast."
    workspace = Workspace(
        uris.from_fs_path(str(tmp_path_factory.mktemp("rols"))), Mock()
    )
    workspace._config = Config(workspace.root_uri, {}, 0, {})
    workspace._config.update(
        {
            "rope_autoimport": {
                "memory": True,
                "enabled": True,
                "completions": {"enabled": True},
                "code_actions": {"enabled": True},
            }
        }
    )
    with index_test_modules_only():
        cache.reload_cache(workspace._config, workspace, single_thread=True)
    yield workspace
    workspace.close()


@pytest.fixture
def completions(config: Config, autoimport_workspace: Workspace, request) -> None:
    document, position = request.param
    com_position = {"line": 0, "character": position}
    autoimport_workspace.put_document(DOC_URI, source=document)
    doc = autoimport_workspace.get_document(DOC_URI)
    yield rols_autoimport_completions(
        config, autoimport_workspace, doc, com_position, None
    )
    autoimport_workspace.rm_document(DOC_URI)


@pytest.mark.slow
def test_autoimport_full_module_index(tmp_path) -> None:
    """Build the real, unrestricted module index once.

    The other tests index only TEST_INDEX_MODULES; this one makes sure
    that indexing everything on sys.path still works.
    """
    workspace = Workspace(uris.from_fs_path(str(tmp_path)), Mock())
    workspace._config = Config(workspace.root_uri, {}, 0, {})
    workspace._config.update({"rope_autoimport": {"memory": True, "enabled": True}})
    try:
        AutoimportCache().reload_cache(workspace._config, workspace, single_thread=True)
        autoimport = workspace._rope_autoimport({}, memory=True)
        # Neither textwrap (stdlib) nor rope (a dependency living in
        # site-packages) is in TEST_INDEX_MODULES, so finding them proves
        # the index was not restricted.
        assert {"textwrap", "rope"}.isdisjoint(TEST_INDEX_MODULES)
        assert ("import textwrap", "textwrap") in autoimport.search("textwrap")
        assert "textwrap" in autoimport.get_modules("dedent")
        assert ("import rope", "rope") in autoimport.search("rope")
    finally:
        workspace.close()


def should_insert(phrase: str, position: int):
    expr = parso.parse(phrase)
    word_node = expr.get_leaf_for_position((1, position))
    return _should_insert(expr, word_node)


def check_dict(query: dict, results: list[dict]) -> bool:
    for result in results:
        if all(result[key] == query[key] for key in query.keys()):
            return True
    return False


@pytest.mark.parametrize("completions", [("""pathli """, 6)], indirect=True)
def test_autoimport_completion(completions) -> None:
    assert completions
    assert check_dict(
        {"label": "pathlib", "kind": lsp.CompletionItemKind.Module}, completions
    )


@pytest.mark.parametrize("completions", [("""import """, 7)], indirect=True)
def test_autoimport_import(completions) -> None:
    assert len(completions) == 0


@pytest.mark.parametrize("completions", [("""pathlib""", 2)], indirect=True)
def test_autoimport_pathlib(completions) -> None:
    assert completions[0]["label"] == "pathlib"

    start = {"line": 0, "character": 0}
    edit_range = {"start": start, "end": start}
    assert completions[0]["additionalTextEdits"] == [
        {"range": edit_range, "newText": "import pathlib\n"}
    ]


@pytest.mark.parametrize("completions", [("""import test\n""", 10)], indirect=True)
def test_autoimport_import_with_name(completions) -> None:
    assert len(completions) == 0


@pytest.mark.parametrize("completions", [("""def func(s""", 10)], indirect=True)
def test_autoimport_function(completions) -> None:
    assert len(completions) == 0


@pytest.mark.parametrize("completions", [("""class Test""", 10)], indirect=True)
def test_autoimport_class(completions) -> None:
    assert len(completions) == 0


@pytest.mark.parametrize("completions", [("""\n""", 0)], indirect=True)
def test_autoimport_empty_line(completions) -> None:
    assert len(completions) == 0


@pytest.mark.parametrize(
    "completions", [("""class Test(NamedTupl):""", 20)], indirect=True
)
def test_autoimport_class_complete(completions) -> None:
    assert len(completions) > 0


@pytest.mark.parametrize(
    "completions", [("""class Test(NamedTupl""", 20)], indirect=True
)
def test_autoimport_class_incomplete(completions) -> None:
    assert len(completions) > 0


@pytest.mark.parametrize("completions", [("""def func(s:Lis""", 12)], indirect=True)
def test_autoimport_function_typing(completions) -> None:
    assert len(completions) > 0
    assert check_dict({"label": "List"}, completions)


@pytest.mark.parametrize(
    "completions", [("""def func(s : Lis ):""", 16)], indirect=True
)
def test_autoimport_function_typing_complete(completions) -> None:
    assert len(completions) > 0
    assert check_dict({"label": "List"}, completions)


@pytest.mark.parametrize(
    "completions", [("""def func(s : Lis ) -> Generat:""", 29)], indirect=True
)
def test_autoimport_function_typing_return(completions) -> None:
    assert len(completions) > 0
    assert check_dict({"label": "Generator"}, completions)


def test_autoimport_defined_name(config, workspace) -> None:
    document = """List = "hi"\nLis"""
    com_position = {"line": 1, "character": 3}
    workspace.put_document(DOC_URI, source=document)
    doc = workspace.get_document(DOC_URI)
    completions = rols_autoimport_completions(
        config, workspace, doc, com_position, None
    )
    workspace.rm_document(DOC_URI)
    assert not check_dict({"label": "List"}, completions)


class TestShouldInsert:
    def test_dot(self) -> None:
        assert not should_insert("""str.""", 4)

    def test_dot_partial(self) -> None:
        assert not should_insert("""str.metho\n""", 9)

    def test_comment(self) -> None:
        assert not should_insert("""#""", 1)

    def test_comment_indent(self) -> None:
        assert not should_insert("""    # """, 5)

    def test_from(self) -> None:
        assert not should_insert("""from """, 5)
        assert should_insert("""from """, 4)


def test_sort_sources() -> None:
    result1 = _get_score(1, "import pathlib", "pathlib", "pathli")
    result2 = _get_score(2, "import pathlib", "pathlib", "pathli")
    assert result1 < result2


def test_sort_statements() -> None:
    result1 = _get_score(
        2, "from importlib_metadata import pathlib", "pathlib", "pathli"
    )
    result2 = _get_score(2, "import pathlib", "pathlib", "pathli")
    assert result1 > result2


def test_sort_both() -> None:
    result1 = _get_score(
        3, "from importlib_metadata import pathlib", "pathlib", "pathli"
    )
    result2 = _get_score(2, "import pathlib", "pathlib", "pathli")
    assert result1 > result2


def test_get_names() -> None:
    source = textwrap.dedent(
        """
        from a import s as e
        import blah, bleh
        hello = "str"
        a, b = 1, 2
        def someone():
            soemthing
        class sfa:
            sfiosifo
        """
    )
    results = get_names(source)
    assert results == {"blah", "bleh", "e", "hello", "someone", "sfa", "a", "b"}


def test_autoimport_cache_uses_no_process_pool(workspace, config) -> None:
    autoimport_cache = AutoimportCache()
    autoimport = Mock()
    autoimport.project.get_python_files.return_value = []
    autoimport.project_package.name = "project"
    task_handle = PylspTaskHandle(workspace, threading.Event())

    autoimport_cache._generate_cache(autoimport, task_handle, None)

    autoimport.update_resource.assert_not_called()
    autoimport.connection.commit.assert_called_once_with()


def test_autoimport_cache_stops_before_next_resource(workspace) -> None:
    autoimport_cache = AutoimportCache()
    resources = [Mock(path="one.py"), Mock(path="two.py")]
    autoimport = Mock()
    autoimport.project_package.name = "project"
    task_handle = PylspTaskHandle(workspace, autoimport_cache._stopped)
    autoimport.update_resource.side_effect = lambda *_args, **_kwargs: (
        autoimport_cache.stop()
    )

    with pytest.raises(InterruptedTaskError):
        autoimport_cache._generate_cache(
            autoimport, task_handle, cast(list[Resource], resources)
        )

    autoimport.update_resource.assert_called_once_with(resources[0], commit=False)


def test_autoimport_module_cache_runs_single_threaded(workspace) -> None:
    autoimport_cache = AutoimportCache()
    autoimport = Mock()
    autoimport.project.get_python_files.return_value = []

    autoimport_cache._reload_cache(workspace, autoimport)

    autoimport.generate_modules_cache.assert_called_once()
    assert autoimport.generate_modules_cache.call_args.kwargs["single_thread"] is True


def test_autoimport_cache_closes_worker_connection(workspace) -> None:
    autoimport_cache = AutoimportCache()
    autoimport = Mock()
    autoimport.project.get_python_files.return_value = []
    mock_conn = Mock()
    autoimport.thread_local = threading.local()
    autoimport.thread_local.connection = mock_conn

    autoimport_cache._reload_cache(workspace, autoimport, close_connection=True)

    mock_conn.close.assert_called_once_with()
    assert not hasattr(autoimport.thread_local, "connection")


def test_autoimport_cache_preserves_connection_when_single_threaded(workspace) -> None:
    autoimport_cache = AutoimportCache()
    autoimport = Mock()
    autoimport.project.get_python_files.return_value = []
    mock_conn = Mock()
    autoimport.thread_local = threading.local()
    autoimport.thread_local.connection = mock_conn

    autoimport_cache._reload_cache(workspace, autoimport, close_connection=False)

    mock_conn.close.assert_not_called()
    assert autoimport.thread_local.connection is mock_conn


# Tests ruff, flake8 and pyflakes messages
@pytest.mark.parametrize(
    "message",
    ["Undefined name `os`", "F821 undefined name 'numpy'", "undefined name 'numpy'"],
)
def test_autoimport_code_actions_get_correct_module_name(
    autoimport_workspace, message
) -> None:
    source = "os.path.join('a', 'b')"
    autoimport_workspace.put_document(DOC_URI, source=source)
    doc = autoimport_workspace.get_document(DOC_URI)
    diagnostic = {
        "range": {
            "start": {"line": 0, "character": 0},
            "end": {"line": 0, "character": 2},
        },
        "message": message,
    }
    module_name = get_name_or_module(doc, diagnostic)
    autoimport_workspace.rm_document(DOC_URI)
    assert module_name == "os"


def test_autoimport_code_actions_accept_cursor_only_range(client_server_pair, tmp_path):
    """Neovim's cursor-only range must not suppress diagnostic-based fixes."""
    client, server = client_server_pair
    source = "os.path.join('a', 'b')\n"
    path = tmp_path / "sample.py"
    path.write_text(source, encoding="utf-8")
    doc_uri = uris.from_fs_path(str(path))
    # Rope refactorings have their own cursor-only tests.
    settings = {
        "rols": {
            "plugins": {
                "rope_autoimport": {"enabled": True},
                "rope_refactor": {"enabled": False},
            }
        }
    }
    autoimport_cache = AutoimportCache()
    with (
        patch("rols.plugins.rope_autoimport.cache", autoimport_cache),
        patch.object(autoimport_cache, "reload_cache"),
        patch.object(server, "lint"),
    ):
        # Suppress automatic environment-wide indexing, not action generation.
        client._endpoint.request(
            "initialize",
            {
                "rootUri": uris.from_fs_path(str(tmp_path)),
                "initializationOptions": settings,
            },
        ).result(timeout=CALL_TIMEOUT_IN_SECONDS)
        client._endpoint.notify("initialized", {})

        def index_os():
            autoimport = server.workspace._rope_autoimport(
                server.config.settings().get("rope", {}), memory=True
            )
            autoimport.generate_modules_cache(modules=["os"], single_thread=True)

        server._endpoint.run_on_worker(index_os)
        client._endpoint.notify(
            "textDocument/didOpen",
            {
                "textDocument": {
                    "uri": doc_uri,
                    "languageId": "python",
                    "version": 1,
                    "text": source,
                }
            },
        )
        ranges = [
            {"start": position(0, 1), "end": position(0, 1)},
            {"start": position(0, 0), "end": position(0, 2)},
            {"start": position(0, 0), "end": position(0, len(source.rstrip()))},
        ]
        actions_by_range = []
        for requested_range in ranges:
            params = {
                "textDocument": {"uri": doc_uri},
                "range": requested_range,
                "context": make_context("os", 0, 0, 2),
            }
            response = client._endpoint.request("textDocument/codeAction", params)
            actions = response.result(timeout=CALL_TIMEOUT_IN_SECONDS)
            assert any(contains_autoimport_quickfix(action, "os") for action in actions)
            quick_fix = next(
                action for action in actions if action["title"] == "import os"
            )
            assert quick_fix["kind"] == "quickfix"
            assert quick_fix["edit"]["changes"][doc_uri] == [
                {
                    "range": {"start": position(0, 0), "end": position(0, 0)},
                    "newText": "import os\n",
                }
            ]
            actions_by_range.append(actions)

            params["context"] = {"diagnostics": []}
            response = client._endpoint.request("textDocument/codeAction", params)
            assert response.result(timeout=CALL_TIMEOUT_IN_SECONDS) == []
        assert actions_by_range[0] == actions_by_range[1] == actions_by_range[2]


def make_context(module_name, line, character_start, character_end):
    return {
        "diagnostics": [
            {
                "message": f"undefined name '{module_name}'",
                "range": {
                    "start": {"line": line, "character": character_start},
                    "end": {"line": line, "character": character_end},
                },
            }
        ]
    }


def position(line, character):
    return {"line": line, "character": character}


def test_autoimport_completions_preserve_rope_completions(
    client_server_pair, tmp_path
) -> None:
    client, server = client_server_pair
    source = "def os_local():\n    pass\n\nos"
    path = tmp_path / "sample.py"
    path.write_text(source, encoding="utf-8")
    doc_uri = uris.from_fs_path(str(path))
    settings = {
        "rols": {
            "plugins": {
                "rope_autoimport": {
                    "enabled": True,
                    "memory": True,
                    "completions": {"enabled": True},
                },
                "rope_completion": {"enabled": True},
            }
        }
    }
    autoimport_cache = AutoimportCache()
    with (
        patch("rols.plugins.rope_autoimport.cache", autoimport_cache),
        patch.object(autoimport_cache, "reload_cache"),
        patch.object(server, "lint"),
    ):
        send_initialize_request(client, settings)
        client._endpoint.notify("initialized", {})

        def index_os():
            autoimport = server.workspace._rope_autoimport(
                server.config.settings().get("rope", {}), memory=True
            )
            autoimport.generate_modules_cache(modules=["os"], single_thread=True)

        server._endpoint.run_on_worker(index_os)
        client._endpoint.notify(
            "textDocument/didOpen",
            {
                "textDocument": {
                    "uri": doc_uri,
                    "languageId": "python",
                    "version": 1,
                    "text": source,
                }
            },
        )
        response = client._endpoint.request(
            "textDocument/completion",
            {
                "textDocument": {"uri": doc_uri},
                "position": position(3, 2),
            },
        ).result(timeout=CALL_TIMEOUT_IN_SECONDS)

    items = response["items"]
    assert any(contains_autoimport_completion(item, "os") for item in items)
    assert any(item["label"] == "os_local" for item in items)


@pytest.mark.skipif(IS_WIN, reason="Flaky on Windows")
def test_autoimport_code_actions_and_completions_for_notebook_document(
    limited_module_index,
    client_server_pair,
) -> None:
    client, server = client_server_pair
    send_initialize_request(
        client,
        {
            "rols": {
                "plugins": {
                    "rope_autoimport": {
                        "memory": True,
                        "enabled": True,
                        "completions": {"enabled": True},
                    },
                    "rope_completion": {
                        "enabled": False,
                    },
                }
            }
        },
    )
    with patch.object(server._endpoint, "notify") as mock_notify:
        # Expectations:
        # 1. We receive an autoimport suggestion for "os" in the first cell because
        #    os is imported after that.
        # 2. We don't receive an autoimport suggestion for "os" in the second cell because it's
        #    already imported in the second cell.
        # 3. We don't receive an autoimport suggestion for "os" in the third cell because it's
        #    already imported in the second cell.
        # 4. We receive an autoimport suggestion for "sys" because it's not already imported.
        # 5. If diagnostics doesn't contain "undefined name ...", we send empty quick fix suggestions.
        send_notebook_did_open(client, ["os", "import os\nos", "os", "sys"])
        wait_for_condition(lambda: mock_notify.call_count >= 4)
        # We received diagnostics messages for every cell
        assert all(
            "textDocument/publishDiagnostics" in c.args
            for c in mock_notify.call_args_list
        )

    rope_autoimport_settings = server.workspace._config.plugin_settings(
        "rope_autoimport"
    )
    assert rope_autoimport_settings.get("completions", {}).get("enabled", False) is True
    assert rope_autoimport_settings.get("memory", False) is True
    wait_for_condition(lambda: not cache.is_blocked())

    # 1.
    quick_fixes = server.code_actions("cell_1_uri", {}, make_context("os", 0, 0, 2))
    assert any(s for s in quick_fixes if contains_autoimport_quickfix(s, "os"))

    completions = server.completions("cell_1_uri", position(0, 2)).get("items")
    assert any(s for s in completions if contains_autoimport_completion(s, "os"))

    # 2.
    # We don't test code actions here as in this case, there would be no code actions sent bc
    # there wouldn't be a diagnostics message.
    completions = server.completions("cell_2_uri", position(1, 2)).get("items")
    assert not any(s for s in completions if contains_autoimport_completion(s, "os"))

    # 3.
    # Same as in 2.
    completions = server.completions("cell_3_uri", position(0, 2)).get("items")
    assert not any(s for s in completions if contains_autoimport_completion(s, "os"))

    # 4.
    quick_fixes = server.code_actions("cell_4_uri", {}, make_context("sys", 0, 0, 3))
    assert any(s for s in quick_fixes if contains_autoimport_quickfix(s, "sys"))

    completions = server.completions("cell_4_uri", position(0, 3)).get("items")
    assert any(s for s in completions if contains_autoimport_completion(s, "sys"))

    # 5.
    context = {"diagnostics": [{"message": "A random message"}]}
    quick_fixes = server.code_actions("cell_4_uri", {}, context)
    assert len(quick_fixes) == 0


def make_mypy_context(module_name, line, character_start, character_end):
    return {
        "diagnostics": [
            {
                "range": {
                    "start": {"line": line, "character": character_start},
                    "end": {"line": line, "character": character_end},
                },
                "code": "name-defined",
            }
        ]
    }


@pytest.mark.skipif(IS_WIN, reason="Flaky on Windows")
def test_autoimport_code_actions_and_completions_based_on_mypy_error(
    limited_module_index,
    client_server_pair,
) -> None:
    client, server = client_server_pair
    send_initialize_request(
        client,
        {
            "rols": {
                "plugins": {
                    "rope_autoimport": {
                        "memory": True,
                        "enabled": True,
                        "completions": {"enabled": True},
                    },
                }
            }
        },
    )
    with patch.object(server._endpoint, "notify") as mock_notify:
        # Expectations:
        # 1. We receive an autoimport suggestion for "os" in the first cell because
        #    os is imported after that.
        # 2. We don't receive an autoimport suggestion for "os" in the second cell because it's
        #    already imported in the second cell.
        # 3. We don't receive an autoimport suggestion for "os" in the third cell because it's
        #    already imported in the second cell.
        # 4. We receive an autoimport suggestion for "sys" because it's not already imported.
        # 5. If diagnostics doesn't contain "undefined name ...", we send empty quick fix suggestions.
        send_notebook_did_open(client, ["os", "import os\nos", "os", "sys"])
        wait_for_condition(lambda: mock_notify.call_count >= 4)
        # We received diagnostics messages for every cell
        assert all(
            "textDocument/publishDiagnostics" in c.args
            for c in mock_notify.call_args_list
        )

    rope_autoimport_settings = server.workspace._config.plugin_settings(
        "rope_autoimport"
    )
    assert rope_autoimport_settings.get("completions", {}).get("enabled", False) is True
    assert rope_autoimport_settings.get("memory", False) is True
    wait_for_condition(lambda: not cache.is_blocked())

    # 1.
    quick_fixes = server.code_actions(
        "cell_1_uri", {}, make_mypy_context("os", 0, 0, 2)
    )
    assert any(s for s in quick_fixes if contains_autoimport_quickfix(s, "os"))

    completions = server.completions("cell_1_uri", position(0, 2)).get("items")
    assert any(s for s in completions if contains_autoimport_completion(s, "os"))

    # 2.
    # We don't test code actions here as in this case, there would be no code actions sent bc
    # there wouldn't be a diagnostics message.
    completions = server.completions("cell_2_uri", position(1, 2)).get("items")
    assert not any(s for s in completions if contains_autoimport_completion(s, "os"))

    # 3.
    # Same as in 2.
    completions = server.completions("cell_3_uri", position(0, 2)).get("items")
    assert not any(s for s in completions if contains_autoimport_completion(s, "os"))

    # 4.
    quick_fixes = server.code_actions("cell_4_uri", {}, make_context("sys", 0, 0, 3))
    assert any(s for s in quick_fixes if contains_autoimport_quickfix(s, "sys"))

    completions = server.completions("cell_4_uri", position(0, 3)).get("items")
    assert any(s for s in completions if contains_autoimport_completion(s, "sys"))

    # 5.
    context = {"diagnostics": [{"code": "some-code"}]}
    quick_fixes = server.code_actions("cell_4_uri", {}, context)
    assert len(quick_fixes) == 0
