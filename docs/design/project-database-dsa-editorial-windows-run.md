# Physical Windows qualification for DSA editorial persistence

On fixed local NTFS, use the generated clip, local Ollama model and PowerShell
variables from the [DSA writer procedure](project-database-dsa-windows-run.md).
Use a fresh archive with a completed qualified run and confirm the DSA
comparison exits 0. Use a normal Windows account. Deliberate failure or
interruption testing is unnecessary.

## Compare, then opt in

1. Open review with DSA review persistence. In **Block Builder**, set one frame
   explicitly to KEEP and the other to CUT, then save. Close the review server
   with Ctrl+C. If you already saved this build and the selected model run and
   human review are still current, go directly to the comparison below.

   ```powershell
   & $Python -m aeyes.analysis.directed_review_server $Archive --manifest (Join-Path $Run 'run-manifest.json') --project-database $Db
   ```

   Run the comparison from the repository root. It uses the latest saved
   revision in the generated archive. Each save receives a new number.

   ```powershell
   $CompareEditorial = Join-Path $PWD 'tools\compare_directed_editorial_database.py'
   if (-not (Test-Path -LiteralPath $CompareEditorial -PathType Leaf)) {
       throw 'Comparison script missing. Run from the updated feature branch checkout.'
   }
   $BlockDirectory = Join-Path $Archive 'review\block-configurations'
   function Get-EditorialRevisions {
       Get-ChildItem -LiteralPath $BlockDirectory -File -Filter 'revision-*.json' |
           Where-Object { $_.BaseName -match '^revision-\d+$' } |
           Sort-Object { [int]($_.BaseName.Substring(9)) }
   }
   $Legacy1 = Get-EditorialRevisions | Select-Object -Last 1
   if (-not $Legacy1) { throw 'No saved Block Builder revision found for this archive.' }
   Write-Host "Comparing $($Legacy1.Name)"
   $EditorialReport = Join-Path $Root 'editorial-parity.json'
   & $Python $CompareEditorial --project-database $Db --archive $Archive --run $Run --legacy-revision $Legacy1.FullName | Tee-Object -FilePath $EditorialReport
   $EditorialExit = $LASTEXITCODE
   if ($EditorialExit -ne 0) { throw "Editorial parity exited $EditorialExit. See the Python output above and $EditorialReport." }
   $Scope = (Get-Content -LiteralPath $EditorialReport -Raw | ConvertFrom-Json).editorial.review_scope_id
   ```

2. Start the same server with editorial persistence enabled. Save the same
   build once. Change one content review label, update the frame overrides,
   and save again. Close the server with Ctrl+C. The comparison uses the two
   files added during this session and reads their actual revision numbers.

   ```powershell
   $PreviousNames = @(Get-EditorialRevisions | ForEach-Object { $_.Name })
   & $Python -m aeyes.analysis.directed_review_server $Archive --manifest (Join-Path $Run 'run-manifest.json') --project-database $Db --persist-editorial
   $NewRevisions = @(Get-EditorialRevisions | Where-Object { $_.Name -notin $PreviousNames })
   if ($NewRevisions.Count -ne 2) { throw "Expected two new saves. Found $($NewRevisions.Count)." }
   foreach ($Revision in $NewRevisions) {
       $Number = [int]($Revision.BaseName.Substring(9))
       & $Python $CompareEditorial --project-database $Db --review-scope $Scope --revision-number $Number --legacy-revision $Revision.FullName
       if ($LASTEXITCODE -ne 0) { throw "Saved revision $Number parity failed. See the Python output above." }
   }
   $FirstMirroredNumber = [int]($NewRevisions[0].BaseName.Substring(9))
   ```

3. With the review server closed, copy only the generated database into a
   fresh directory. Reopen the first mirrored revision from the copy. The
   reader needs no archive, images, model or source path. Automated coverage
   also verifies this with the generated source and legacy archive absent.

   ```powershell
   $CopyRoot = Join-Path $Root ('database-only-' + [Guid]::NewGuid().ToString('N'))
   New-Item -ItemType Directory -Path $CopyRoot | Out-Null
   $Copy = Join-Path $CopyRoot 'generated.aeyes'
   Copy-Item -LiteralPath $Db -Destination $Copy
   & $Python $CompareEditorial --project-database $Copy --review-scope $Scope --revision-number $FirstMirroredNumber
   if ($LASTEXITCODE -ne 0) { throw 'Database-only reopen failed. See the Python output above.' }
   ```

Expect matched status for both legacy saves and reopened status for the
database-only call. The first mirrored revision should still show its
original KEEP and CUT frames and original review event IDs. The second
should show the newer review and a separate database revision ID. Record the
tested Git commit, exit codes, JSON outputs, and any DSA editorial projection
warnings. Only share generated-fixture reports.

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
