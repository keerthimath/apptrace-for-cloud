# Contributing

Thanks for helping. Bug reports, ideas and pull requests are all welcome. By taking part you agree to the
[Code of Conduct](CODE_OF_CONDUCT.md). Security problems go to [SECURITY.md](SECURITY.md), not to issues.

## Set up

```bash
git clone https://github.com/keerthimath/apptrace-for-cloud.git
cd apptrace-for-cloud
python3 -m venv .venv && source .venv/bin/activate      # Python 3.12 or newer
python -m pip install -r requirements-dev.txt
python -m pytest

cd web && npm ci && npm test && npm run build          # the web app: Node.js 22 or newer
```

You don't need an Azure subscription to work on most of the code: the tests use a fictional audit
(`tests/fixtures/contoso.py`). To try a real run you need the [Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli),
`jq`, `git` and Reader access to a subscription; see the README.

[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) explains how the pieces fit together.

## Ground rules

1. **No real data, anywhere.** No real subscription, tenant, resource, host, team or person names, IDs, URLs or
   screenshots in code, tests, docs, issues or commit messages. Use fictional names (Contoso, `orders-api-prod`,
   `00000000-0000-0000-0000-000000000000`). Generate screenshots from the test fixture.
2. **Never store secrets.** Anything read from settings, code or documents is reduced to what it points at;
   secret-looking text is reported by kind only. Tokens go to the OS credential store (`src/keychain.py`).
3. **Read-only against Azure and other systems.** Collectors list, show and query; they never change anything.
4. **Explain, don't guess.** Every resource the app dashboard includes carries evidence saying why. Mark weak
   evidence as weak.
5. **Tests for behaviour.** New checks, linking rules, parsers and server behaviour get a test, using the fixture.

## Style

- Web app (`web/`): React function components and TypeScript, no UI framework; the CSS in `web/src/styles.css`
  keeps the look. Pin exact versions and add a library only when it earns its place (the bundle ships to users).
  Dashboard text arrives as plain text from the data, never HTML.
- Python: standard library first (Flask is the only runtime dependency). Match the surrounding code: short
  docstrings that say why, plain names, no clever one-liners.
- Shell: `bash`, quote variables, `set` sensible failure handling; scripts must pass `bash -n`.
- User-facing text: short, plain English; say what happened and what to do next.

## Pull requests

1. Branch from `master`, keep the change focused, and describe what and why in the PR.
2. Make sure `python -m pytest` and, for `web/` changes, `npm test` and `npm run build` pass; CI also runs the tests
   on Linux and macOS, builds the web app and scans for secrets.
3. Update the README or docs when behaviour or settings change, and add a line to `CHANGELOG.md`.

Contributions are accepted under the project's [Apache-2.0 licence](LICENSE).
