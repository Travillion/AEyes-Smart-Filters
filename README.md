# AEyes-Smart-Filters
Leverage AI models and local computing to generate custom nudity/gore/violence filters for personal media files.


## Project database foundation

The new `.aeyes` project database is being introduced alongside the existing workflow. It is currently opt-in; existing DSA/Pass 1 workflows and JSON manifests are not migrated automatically.

Create a project from a local movie file (requires FFprobe on `PATH`):

```powershell
aeyes project create "Alien.aeyes" --source "D:\\Movies\\Alien.mkv"
```

The command registers all video streams, source metadata, a deterministic sampled SHA-256 fingerprint, and the initial verified source revision. Full-file SHA-256 is optional because it requires reading the entire movie:

```powershell
aeyes project create "Alien.aeyes" --source "D:\\Movies\\Alien.mkv" --full-source-hash
```

Inspect a project without modifying it:

```powershell
aeyes project verify "Alien.aeyes"
aeyes project verify "Alien.aeyes" --deep --json
aeyes project report "Alien.aeyes"
aeyes project relocate "Alien.aeyes" --source "E:\\Movies\\Alien.mkv"
```

The default managed asset directory is a sibling named `Alien.assets`; move it alongside `Alien.aeyes` when relocating a project. To move the original movie file while preserving its source identity, use `aeyes project relocate` with the new path. The `--assets-root` option overrides that convention. The verifier opens the SQLite database read-only. It never repairs or changes project state. This foundation is still under development; consult `docs/design/project-database-v1-current-handoff.md` for current validation status and remaining integration work.
