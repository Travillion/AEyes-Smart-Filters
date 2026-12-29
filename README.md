# AEyes Smart Filters

AEyes uses local models to review content in personal movies and generate
Kodi EDLs and ASS blackout subtitles. Database-native Directed Scene Analysis is the qualified production
workflow on the project database foundation branch.

Start with the [Windows installation and project workflow](docs/project-workflow.md)
for setup, source verification, directed scenes, review, Pass 2, Movie EDL,
Movie ASS, backup and restoration.

```powershell
aeyes project create "Alien.aeyes" --source "D:\Movies\Alien.mkv"
aeyes project open "Alien.aeyes"
```

Use `--full-source-hash` at creation if you want to read and hash the entire
source. For read-only inspection use `aeyes project verify` and
`aeyes project report`.

Existing legacy command-line workflows remain available. Consult the
[authority transition](docs/design/project-database-authority-transition.md)
and [current handoff](docs/design/project-database-v1-current-handoff.md)
for qualification and integration status.
