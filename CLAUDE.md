# Working in this repo

Implements ProofAge SDK standard v1 (https://github.com/ProofAge/sdk-standard/tree/v1).

## Releasing

Take the next version from PyPI, never from `git tag`:
`uv run python scripts/check_release.py X.Y.Z` prints what PyPI serves and refuses a
number already taken or below the latest.

Steps: edit `src/proofage/_version.py` and the CHANGELOG heading → commit
`chore: release X.Y.Z` → push `main` → `git tag vX.Y.Z` → push the tag. The tag runs
`.github/workflows/publish.yml` (Trusted Publishing, environment `pypi`). Never upload by hand.

## Changing the API surface

The API change checklist for every client lives in `.ai/guidelines/api-changes.md` in the app repo (`ProofAge/web-app`). Here:
`uv run python scripts/sync_spec.py` (reads `https://docs.proofage.net/openapi.json`; set
`PROOFAGE_OPENAPI_SRC` to the docs checkout's `openapi.json` for a spec that is not published yet),
then `uv run python scripts/generate_facts.py` (the reason and status types in
`src/proofage/_facts.py`), then make
`tests/test_api_contract.py` pass by updating `OPERATIONS`, the resource methods, the models
and `AGENTS.md` together. `AGENTS.md` ships in the wheel; this file does not.

## Standard fixtures

`tests/sdk-standard/` (fixtures, schemas, shared paragraphs, `manifest.json`) is vendored by
`scripts/sync_spec.py` from ProofAge/sdk-standard at the tag in `STANDARD_TAG`; never edit it by
hand. Set `PROOFAGE_STANDARD_SRC` to a local checkout of the standard for a version that is not
tagged yet. `tests/test_standard.py` runs every case; a failing case means the standard or the SDK
is wrong, so never bend a fixture to the SDK. `python3 scripts/sync_spec.py --check` is what the
weekly drift workflow runs.

## Supported Python versions

See the README table. A version leaves on its dated line, in a minor release announced a
release ahead. When one leaves: update `requires-python`, the classifiers, the CI matrix,
the README table and `[tool.ruff] target-version` / `[tool.mypy] python_version` together.
