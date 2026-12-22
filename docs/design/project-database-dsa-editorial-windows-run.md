# Physical Windows qualification for DSA editorial persistence

On fixed local NTFS, use the generated clip, local Ollama model and PowerShell
variables from the [DSA writer procedure](project-database-dsa-windows-run.md).
Use a fresh archive with a completed qualified run and confirm the DSA
comparison exits 0. Use a normal Windows account. Deliberate failure or
interruption testing is unnecessary.

## Compare, then opt in

1. Open review with DSA review persistence. In **Block Builder**, set one frame
   explicitly to KEEP and the other to CUT, then save revision 001. Close the
   review server with Ctrl+C.

   ```powershell
   & $Python -m aeyes.analysis.directed_review_server $Archive --manifest (Join-Path $Run 'run-manifest.json') --project-database $Db
   $Legacy1 = Join-Path $Archive 'review\block-configurations\revision-001.json'
   $EditorialReport = Join-Path $Root 'editorial-parity.json'
   & $Python tools/compare_directed_editorial_database.py --project-database $Db --archive $Archive --run $Run --legacy-revision $Legacy1 | Tee-Object -FilePath $EditorialReport
   $EditorialExit = $LASTEXITCODE
   if ($EditorialExit -ne 0) { throw "Editorial parity exited $EditorialExit. See the diagnostic above and in $EditorialReport." }
   $Scope = (Get-Content -LiteralPath $EditorialReport -Raw | ConvertFrom-Json).editorial.review_scope_id
   ```

   The comparison runs after the review server stops. If it returns a
   diagnostic, preserve the saved revision and report. On a retry, compare
   the actual saved revision path against the same selected run and review
   state. The server assigns a new number each time you save. To list the
   existing files without making another save, run
   `Get-ChildItem -LiteralPath (Join-Path $Archive 'review\block-configurations') -Filter 'revision-*.json'`.

2. Start the same server with editorial persistence enabled. Save the same
   build as revision 002. Change one content review label, update the frame
   overrides, and save revision 003. Close the server. Keep both legacy saves.

   ```powershell
   & $Python -m aeyes.analysis.directed_review_server $Archive --manifest (Join-Path $Run 'run-manifest.json') --project-database $Db --persist-editorial
   $Legacy2 = Join-Path $Archive 'review\block-configurations\revision-002.json'
   $Legacy3 = Join-Path $Archive 'review\block-configurations\revision-003.json'
   & $Python tools/compare_directed_editorial_database.py --project-database $Db --review-scope $Scope --revision-number 2 --legacy-revision $Legacy2
   if ($LASTEXITCODE -ne 0) { throw 'Historical revision 002 parity failed' }
   & $Python tools/compare_directed_editorial_database.py --project-database $Db --review-scope $Scope --revision-number 3 --legacy-revision $Legacy3
   if ($LASTEXITCODE -ne 0) { throw 'Historical revision 003 parity failed' }
   ```

3. With the review server closed, copy only the generated database into a
   fresh directory. Reopen revision 002 from the copy using the scope and
   revision number. The reader needs no archive, images, model or source
   path. Automated coverage also verifies this with the generated source and
   legacy archive absent.

   ```powershell
   $CopyRoot = Join-Path $Root 'database-only'
   New-Item -ItemType Directory -Path $CopyRoot | Out-Null
   $Copy = Join-Path $CopyRoot 'generated.aeyes'
   Copy-Item -LiteralPath $Db -Destination $Copy
   & $Python tools/compare_directed_editorial_database.py --project-database $Copy --review-scope $Scope --revision-number 2
   if ($LASTEXITCODE -ne 0) { throw 'Database-only reopen failed' }
   ```

Expect matched status for both legacy saves and reopened status for the
database-only call. Revision 002 should still show its original KEEP and CUT
frames and original review event IDs. Revision 003 should show the newer
review and a separate database revision ID. Record the tested Git commit,
exit codes, JSON outputs, and any DSA editorial projection warnings. Only
share generated-fixture reports.

## Optional bounded D3D11VA diagnostic

This is a separate source qualification check. Generate an H.264 MKV from
test patterns and use the configured Intel D3D11VA adapter. The command
compares selected software and hardware timestamps and checks two runs of
the production D3D11VA image path on the same source. It samples only the
requested window. A pass supplies selection and replay evidence for this
configuration. An exact-PTS ambiguity proof is still required before
enabling hardware persistence.

```powershell
$HardwareMovie = Join-Path $Root 'generated-hardware.mkv'
ffmpeg -nostdin -v error -f lavfi -i 'testsrc2=size=128x96:rate=24' -frames:v 96 -c:v libx264 -x264-params 'bframes=2:b-adapt=0' $HardwareMovie
if ($LASTEXITCODE -ne 0) { throw 'Hardware fixture generation failed' }
& $Python tools/validate_d3d11va_metadata.py $HardwareMovie --start 0 --duration 2 --sample-rate 2 --verify-image-route --output (Join-Path $Root 'd3d11va-metadata.json')
Write-Host "D3D11VA diagnostic exit code $LASTEXITCODE"
```
