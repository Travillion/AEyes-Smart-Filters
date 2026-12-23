# AEyes-Smart-Filters
Leverage AI models and local computing to generate custom nudity/gore/violence filters for personal media files.


## Database-native Directed Scene Analysis

For a fresh movie project, create the database with a full source hash and
open its local dashboard.

```text
aeyes project create movie.aeyes --source movie.mkv --full-source-hash
aeyes project open movie.aeyes
```

Choose **Define a database-native scene**, then create and start an analysis
run with an installed local Ollama model. The completed run opens Directed
Scene Review and Block Builder. Save a revision to start software Pass 2
when the scene was acquired from the primary stream with the software
decoder. The dashboard can resume unfinished runs and retrieve exact
intervals, Kodi EDL and an optional approximate preview. The project file
and verified source media reopen the saved workflow.

The legacy commands continue to use their established workflow. See the
[authority transition and qualification notes](docs/design/project-database-authority-transition.md).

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
```

After moving the movie yourself, register its new location. This writes the
verified locator to the project and preserves the previous location in history.

```powershell
aeyes project relocate "Alien.aeyes" --source "E:\\Movies\\Alien.mkv"
```

The default asset directory is a sibling named `Alien.assets`. Keep it with
`Alien.aeyes` when relocating the project, or use `--assets-root` during verification.
A sampled match can miss differences outside the sampled regions. Use
`--full-source-hash` at creation when full byte comparison matters.
See the [project handoff](docs/design/project-database-v1-current-handoff.md)
for implementation status and remaining integration checks.
