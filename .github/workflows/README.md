# Manual Python checks

Start `Manual Python and security checks` through GitHub Actions, `Run workflow`. There is no push or pull_request trigger. It needs no Hugging Face token and does not start the app. Repository permission is read-only.

The workflow uses the project root when `main.py` and `requirements.txt` are there; otherwise it accepts `new_pyfun/`. It parses Python source without imports, runs Bandit for medium and high severity findings, and uses pip-audit on the declared requirements. It does not assess runtime behavior, authorization or safety policy. Since requirements have ranges rather than a lockfile, dependency resolution can change between runs.

After each run, download `python-check-reports` from the run's Artifacts section. `syntax.txt` contains parse results. `bandit.json` and `pip-audit.json` contain machine-readable findings if the scanners generated them. The respective `.log` files capture scanner errors, including input and network errors. `status.txt` gives each exit code. An exit code other than zero makes the check fail; scanner failure is not silently treated as a clean bill of health. Artifacts expire after seven days.

Reports may contain source snippets and dependency names. Do not commit secrets or private data to this repository. Treat downloaded reports as potentially sensitive. The current project is still a non-running work-in-progress; a successful check does not authorize deployment.

Other workflows in the upstream repository may force-push branches or deploy to Hugging Face. This workflow does neither. Do not run deployment or cleanup workflows as a substitute for this check.
