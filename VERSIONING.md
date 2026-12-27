# Versioning

The desktop app version is bumped **only on `dev`**. `main` is the release line:
it receives squash snapshots of `dev` and is never bumped on its own.

Single source of truth:
[`client/src-tauri/tauri.conf.json`](client/src-tauri/tauri.conf.json).
[`scripts/version.mjs`](scripts/version.mjs) mirrors it into
`client/src-tauri/Cargo.toml` and `client/src-tauri/Cargo.lock`, so the
installer, the Rust crate and the lockfile can never disagree. The bundled
backend's `VERSION` marker is read from the same `tauri.conf.json`, so it
follows automatically.

```bash
cd client && pnpm version:check        # do every carrier agree?
cd client && pnpm version:set 0.1.16   # bump tauri.conf.json + Cargo.toml + Cargo.lock
```

## Release flow

1. On `dev`, bump once and commit:
   `cd client && pnpm version:set X.Y.Z`.
2. Squash `dev` onto `main` (snapshot; `main` does not get its own bump).
3. Tag `main` with `vX.Y.Z`: `git tag vX.Y.Z && git push origin vX.Y.Z`.
4. CI checks out the tag commit, runs
   `node scripts/version.mjs check --tag vX.Y.Z`, stamps `X.Y.Z` into the
   carriers, and builds. A tag without the matching `dev` bump fails the build,
   so an installer can never silently carry a stale version.

The CI workflow runs `node scripts/version.mjs check` on every push, and the
desktop build does the same for `main` pushes and `workflow_dispatch` runs.
Never bump `main` directly, and never tag a version that `dev` does not carry.
