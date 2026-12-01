# Local workspace notes (not runtime)

## Why `scratch/` may still appear on disk

Audit PR [#111](https://github.com/Tiaszz-03/BachelorProject_BE/pull/111) **moved** tracked scripts to `archive/scratch/`. Git does **not** delete the old folder if anything remains inside it:

- `__pycache__/` or `*.pyc` from an old run
- Untracked outputs you created locally
- Ignored artefacts

On this branch, **`git ls-files scratch/` is empty** — there is no tracked content under `scratch/`.

### Safe inspection (Windows PowerShell)

From the backend repo root:

```powershell
git status --ignored scratch
Get-ChildItem -Recurse -Force scratch -ErrorAction SilentlyContinue
```

Compare with tracked archive:

```powershell
git ls-files archive/scratch/
```

Do **not** delete `archive/` or `models/` to “clean up”; remove only untracked clutter inside an empty `scratch/` if you are sure it is not evidence you need.

## Caches and generated output

Git ignores `.venv/`, `venv/`, `__pycache__/`, `.pytest_cache/`, `recordings/`, `replay_exports/`, `logs/`, `reports/*` (except `reports/.gitkeep`), and local model binaries under `models/**/*.pkl`.

## Editor clutter

Committed [`.vscode/settings.json`](../.vscode/settings.json) hides cache folders in the explorer **locally only**; it does not affect Python imports or CI.