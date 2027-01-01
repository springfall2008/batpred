# Predbat Modern UI

The Modern UI is a React and TypeScript application built with Vite. It is
served by the development server or by Predbat from the generated
`apps/predbat/predbat_ui*` files.

## Start developing

```bash
cd frontend
npm install
npm run dev
```

Open the address printed by Vite. Run Predbat locally as well when testing
live data; the frontend reads its APIs relative to the current Predbat URL, so
the same build works through Home Assistant ingress.

## Check a change

```bash
npm test
npm run lint
npm run build
```

`npm run build` writes flat files with stable `predbat_ui` names directly into
`../apps/predbat/`. It replaces only files with that reserved prefix and preserves
the backend files beside them. `npm run bundle` is an alias for the same build.
Run the build before testing in Home Assistant, but do not commit the generated
files: a pull request changes only the source in `frontend/`, and CI fails one that
changes `apps/predbat/predbat_ui*`. After a merge, CI rebuilds the files from `main`
and opens or updates one "Rebuild Modern UI bundle" pull request with them. Each
pull request's CI run also uploads its build as the `predbat-ui-bundle` artefact,
for trying the change without building it.

After testing, put the built files back. Left in place, they can stop you merging
`main` into your branch:

```bash
git restore -- '../apps/predbat/predbat_ui*'
git clean -f -- '../apps/predbat/predbat_ui*'
```

Until the rebuild pull request is merged, `main` holds the new backend with the
previous UI. Keep an API change working with the previous bundle, or ask for the
rebuild pull request to be merged straight after yours.

The rebuild pull request needs the repository setting "Allow GitHub Actions to create
and approve pull requests" (Settings, Actions, General), or a `UI_BUNDLE_TOKEN` secret:
a fine-grained token from the repository owner's account that can write contents and
pull requests. Without the token, the owner closes and reopens the pull request to
start its required checks.

Assets are served with conditional caching and compression for text files.
Stable filenames overwrite older versions during Predbat updates.

## Useful project locations

| Location | Purpose |
| --- | --- |
| `src/pages/` | Full-page views and route-level UI |
| `src/components/` | Reusable UI components and their CSS |
| `src/types/` | TypeScript contracts for Predbat API data |
| `src/utils/` | Formatting and data transformation helpers |
| `tests/` | Node-based component and utility tests |
| `tests/fixtures/` | Anonymised API examples for repeatable tests |
| `docs/` | Frontend API and design conventions |

## Working conventions

- From modern UI pages under `./ui/`, use `../api/plan_data` for backend API
  calls and `../` for POST and download endpoints. Keep page navigation relative
  to `./`, so it stays within the modern UI and works through Home Assistant ingress.
- Add or update a fixture when an API field has important display behaviour.
- Prefer a focused regression test for a reported UI problem.
- Do not edit or commit the generated `apps/predbat/predbat_ui*` files.
- Read [the API contract](docs/api-contract.md) and
  [UI conventions](docs/ui-conventions.md) before changing a page.
