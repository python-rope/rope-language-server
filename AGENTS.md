# Agent instructions for rope-language-server

## Where development happens

* Development happens on **Codefloe** (Forgejo):
  <https://codefloe.com/mcepl/rope-language-server>. The git remote
  is `codefloe`.
* **Never** open pull requests, issues or push feature branches to
  GitHub (`github` remote, `python-rope/rope-language-server`). It is
  only a mirror, updated by pushing `main` through the `publish-main`
  remote.
* Base new branches on `codefloe/main` (GitHub's `main` may lag
  behind).
* Use `gt` (not `gh`) for pull requests and issues, e.g.:

  ```sh
  git push -u codefloe <branch>
  gt pr create -R codefloe.com/mcepl/rope-language-server \
      --base main --head <branch> --title "..." --body-file <file>
  ```

## Tests

* Tests marked `slow` are deselected by default (`-m 'not slow'` in
  `pyproject.toml` addopts). Run them with `python3 -m pytest -m slow`
  or the whole suite with `python3 -m pytest -m ''`.
* Use `--durations=15` to find slow tests.
