# Elips · DriftGuard AI

Preview changes to a Python project before upgrading a dependency. Elips identifies affected files, proposes patches and reports test results for review. It leaves your original source files unchanged.

## Install locally

Use Python 3.11 or newer. From a terminal, run

```sh
git clone https://github.com/Vilasith-c/Elips.git
cd Elips
python -m venv .venv
```

Activate the environment with `.\.venv\Scripts\Activate.ps1` in Windows PowerShell or `source .venv/bin/activate` in Bash or Zsh. Then install Elips with its test tools.

```sh
python -m pip install -e ".[dev]"
driftguard --help
```

## Try a sample upgrade

No API key is required. Run the built-in example to see an HTTPX migration report.

```sh
driftguard migrate --fixture httpx
```

To use the dashboard, run `driftguard serve` and open [localhost on port 8000](http://127.0.0.1:8000). Keep the dashboard on your own computer. Stop the server with Ctrl+C.

### What to look for in the demo

The sample service uses two HTTPX arguments removed in version 0.28. Look for the proposed changes to `app=` and `proxies=` in `client_factory.py`. Then compare the initial and final test results. One test checks the exact spacing of a JSON request body. Decide whether changing that expectation is appropriate for a client that depends on exact bytes.

To evaluate the project yourself, run `python -m pytest -q` for the test suite or `driftguard bench` for the bundled evaluation. These examples cover selected scenarios and do not predict results on every repository.

## Review your project

Replace the sample path and versions with your own. Start with tests disabled.

```sh
driftguard migrate --repo "../my-project" --package httpx --from-ver 0.27.2 --to-ver 0.28.0 --skip-tests
```

1. Read the findings and inspect the affected files.
2. Check the cited documentation against your target version. Review the proposed diffs, including any test edits.
3. For a trusted project, install its test dependencies and the target library version in a compatible environment. Run the command again without `--skip-tests`. Version flags alone do not install packages.
4. Apply the changes you accept on a working branch and rerun your own tests. A request for human approval does not mean the changes have been merged.

## Coverage

Elips handles selected changes in HTTPX, Pydantic, FastAPI, NumPy, pandas, SQLAlchemy and LangChain. Dynamic code and unsupported patterns can require manual changes. A clean report cannot guarantee compatibility.

## Privacy and safe use

- Running tests executes project code. The default temporary working copy does not isolate your computer from malicious code.
- For local use, leave `OPENROUTER_API_KEY` unset and keep any configured model endpoint local. A remote provider may receive source code and project context.
- Keep generated reports and the `.driftguard` folder private. Review diffs and logs before sharing.
