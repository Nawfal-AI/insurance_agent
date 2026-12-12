# Contributing / Git workflow

* **Trunk-based with short-lived branches.** `main` is always deployable and protected: PR + passing CI + CODEOWNERS review, no force-push.
* Branch names: `feat/<topic>`, `fix/<topic>`, `chore/<topic>`, `eval/<topic>`. Keep PRs small and single-purpose.
* **Conventional Commits**: `feat(tools): add convert_currency`, `fix(rag): embed titles with bodies`, `test(agent): cover approval rejection`.
* Every behaviour change ships with a test; changes to retrieval/prompt/model/tools also attach eval output (see PR template).
* Releases: tag `vX.Y.Z` from `main`; the deploy workflow builds the image tagged with the commit SHA and requires environment approval.
* Dependencies: Dependabot opens grouped, rate limited update PRs monthly (see `.github/dependabot.yml`); regenerate the hashed lock file with pip-compile in hash mode.
* Never commit `.env`, keys or real policyholder data. If a secret leaks, **rotate it first**, then clean history.

Local setup: `make install && pre-commit install`; `make test`; `make eval-retrieval`; `LLM_PROVIDER=demo make run`.
