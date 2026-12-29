# Contributing to Promenthus

Thanks for your interest! Promenthus is a small, zero-dependency project in three layers.
Keep that spirit: prefer stdlib / OS APIs over new runtime dependencies.

## Repository layout

- `core/` — C99 metrics engine + platform samplers (`collector.c` for Win32, `collector_linux.c` for Linux)
- `routing/` — Python 3.11+ stdlib-only package (`promenthus/`), JSON config files, and `tests/`
- `ui/` — TypeScript UI (`ui/src/`), built with `tsc` only
- `docs/` — static documentation site (`docs/index.html`), SVG diagrams, screenshots
- `scripts/` — build/run scripts (PowerShell for Windows, bash for Linux)

## Setting up a development environment

### Ubuntu 24.04

```bash
sudo apt-get update && sudo apt-get install -y build-essential cmake ninja-build python3 nodejs npm
bash scripts/build.sh
```

### Windows 10/11 / Server

Install LLVM/clang, CMake, Ninja, Python 3.11+, and Node.js. From cmd or PowerShell:

```powershell
.\build.cmd
```

If you run `build.ps1` directly and hit PowerShell's execution policy, use `build.cmd` or
`powershell -ExecutionPolicy Bypass -File scripts\build.ps1`.

## Running tests

Every build (`build.ps1` / `build.sh`) also compiles and runs the C test harness via `ctest`.
Run the Python suite with:

```bash
# Ubuntu / Linux
cd routing && python3 -m unittest discover -s tests -t . -v
```

```powershell
# Windows
cd routing
python -m unittest discover -s tests -t . -v
```

CI runs both suites on `windows-latest` and `ubuntu-24.04` for every push and PR.

## Making changes

1. Keep new code free of runtime dependencies (no new pip/npm packages for the app itself).
2. Keep the C ABI in `core/include/promenthus.h` and `routing/promenthus/binding.py` in sync;
   update both `collector.c` (Windows) and `collector_linux.c` (Linux) if you touch host/process APIs.
3. Add or update Python unittests in `routing/tests/` and C checks in `core/tests/test_core.c`.
4. Preserve security invariants: same-origin checks, `Content-Type` enforcement, bounded bodies,
   strict sample validation, and connection close on pre-body rejections.
5. If you change UI visuals or the API surface, refresh screenshots in `docs/screenshots/` and
   update `README.md` and `docs/index.html`.

## Pull requests

- Branch from `main`, keep commits focused, write clear commit messages.
- Describe what changed and how you verified it (tests run, platforms tested).
- Use the PR template checklist — CI must be green on both platforms before merge.
