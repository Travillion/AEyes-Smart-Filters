# Native project occurrence indexing and resume

The occurrence index belongs to a verified source revision and absolute video
stream. It stores the ordered decoded integer PTS, time base, provenance and
duplicate occurrences in the existing append-only Pass 2 evidence. Scenes
and Pass 1 scans pin an index. Model runs, review and Pass 2 reuse that pin.
Reopening the database leaves the index available. Existing projects need no
migration.

## Standalone build

The Movie dashboard exposes decoder compatibility by registered source revision
and absolute stream index. The CLI exposes the same build with
`aeyes project index-movie DATABASE --decoder software|d3d11va`. Both call the
existing source verification and qualified census paths. Worker ownership
fences concurrent builds for the same stream and decoder configuration, also
when a scene or Pass 1 requests that index. Cancellation is checked through
decode and before the single SQLite publication transaction. Previously
completed compatible evidence is reused with the same decode ID.


## What reads the movie

| Entry point | At the reviewed handoff | With this change |
|---|---|---|
| Create project with `--full-source-hash` | One full SHA-256 read, sampled fingerprint and a stream/container probe | Same full read, timed |
| Native DSA scene | Bounded extraction and JPEG encoding. Two full hashes around acquisition, one in parity, plus one on an index miss | One full hash for the operation, bounded extraction and index reuse or creation. Windows holds a read handle without write/delete sharing while sealing. The source snapshot is checked before publishing. |
| Native DSA model execution or resume | One full hash if frames remain, then replay acquisition and infer pending batches | One full hash when frames remain. Acquired JPEGs must match the original digest. The replay seeks to the scene range and skips completed batch submissions. |
| Native Pass 1 plan | One full hash and stream/timeline probes | Same full read, timed |
| Native Pass 1 execution or resume | One full hash in `pin_pass1_source`, another on an index miss. Completed windows were skipped after that preparation. | Pending windows determined first. At most one full hash, then pinned index reuse and one bounded extraction per pending window. Finalization with every window committed needs no source read. |
| Open/reopen project or native review page | Database read and path availability checks | Same. Opening the dashboard reads the index catalog, no media decode. |
| Regenerate review image | Full hash on first access in a review session or after a source change, then bounded extraction. A standalone dashboard regeneration is independently verified. | Same verification boundary. Hardware-index/software-image acquisitions can be regenerated at their original PTS. |
| Native Pass 2 start from dashboard | One full hash for creation and another for execution, with reference images sharing the execution verification | One full hash across creation, execution and reference extraction in the same dashboard request. The Windows request holds a read handle without write/delete sharing. |
| Native Pass 2 resume | One full hash when execution is required. Bounded software shot search and candidate extraction skip completed blocks. | Same for unfinished blocks. When every block is already committed, finalization uses the SQLite checkpoints alone. |
| Exact JSON, Kodi EDL, approximate MP4 | JSON and EDL from SQLite. One independent full hash for MP4 preview plus transcoding. | Same, including D-017 output semantics. |

A probe reads container and stream metadata. The hardware packet census
uses FFprobe to demux the entire source and list selected-stream packet PTS.
It can traverse the full compressed media file, with no frame decode.
`observe_d3d11va_occurrences` separately decodes the full selected stream
to Intel D3D11VA surfaces. It reads ordered frame PTS through FFmpeg
`showinfo` with checksums disabled and avoids image transfer and conversion.
Packet multiplicity is a consistency check against those decoded occurrences.
It cannot establish frame identity by itself.

`observe_pass2_decode` verifies the source and loads a compatible software
index if present. A miss uses PyAV software decode to EOF with error
detection, retaining ordered PTS and end-of-stream evidence. Software decode
provenance includes the PyAV and linked library versions. The native DSA
scene and `_qualified_ticks` pass a source verification performed within
their own operation to the index selection path, preventing an extra full
hash. Pass 2 boundary work uses the sealed occurrence order for successors
and runs the bounded software shot detector and vision provider.

The legacy DSA archive tool and new legacy Pass 1 v3 runs default to
D3D11VA. Legacy Pass 2 CLI and its run config default to D3D11VA; database
qualification in that legacy runner requires explicit software. Native DSA
CLI, native DSA/Pass 1 dashboard forms and their creation APIs default to
software images. Native Pass 1 and Pass 2 execution use the dashboard or
Python APIs. Native Pass 2 requires software boundary processing.
These defaults are unchanged. On qualified Windows, explicitly choose
**Intel D3D11VA** for occurrence indexing even when using software images,
or select hardware images and match the image decoder. If qualification
fails, choose software explicitly. Software is never a silent fallback.
A new scan can select software when its hardware route fails; a scan with a
pinned index resumes against that index and requires its original decoder
provenance.

Cross-decoder selection is limited to the primary stream and a compatible
Intel census. Each software sample must match the unique first decoded
occurrence at or after the requested movie-relative time. The bounded
software acquisition also checks the decoded sequence from the seek and one
frame beyond each selected frame against the census. This catches local
duplicate, lost or reordered frames before submitting images. References are
regenerated using the original image decoder and checked against the
submitted JPEG digest where required. Hardware evidence stays distinct
from the software JPEG provenance. Known ambiguous ticks still cannot
enter canonical frame records. The hardware route rejects repeated or
missing PTS and packet/decoded multiplicity disagreement for qualification.

## Bounded qualification and interruption

Image extraction is already bounded by the directed scene or Pass 1 window
and by the Pass 2 boundary search. Those operations can use local decoded
data once the whole-stream index establishes frame occurrence identity.
The current schema stores one canonical frame per stream/PTS and treats
duplicate occurrences anywhere in the stream as ambiguous. A seek and
bounded decode cannot prove that a repeated PTS is absent elsewhere, that
the seek landed before the intended frame on every supported container and
codec, or that a local last frame has no decoded successor. A matching
whole-stream census supplies this missing evidence. An EOF boundary also
requires an exact terminal timestamp when there is no decoded successor.
Consequently a fresh short range still needs an initial full index. Once
built, a compatible hardware index plus bounded image extraction is the
supported fast path. No timing is derived from nominal FPS.

An interrupted initial census restarts from the beginning. The published
index is atomic, so a partial decode cannot be reused as complete evidence.
A future checkpoint design could persist ordered segments provisionally,
restart at a qualified random-access point before the last committed
segment, and verify an overlapping sequence and stream-relative ordinals on
restart. This needs evidence that demux seeking and decoder recovery preserve
the overlap across reorder, repeated PTS and timestamp discontinuities.
Verify the source revision again and publish only after unique accounting
through EOF. Packet rows or the last observed PTS alone cannot safely restore
decoder state. Independent processes that both miss the index can still
perform concurrent cold indexing. Identical complete evidence is deduplicated
on publication.

## Measurements and diagnosis

The two-hour report has no available workstation configuration, run log,
phase timings or matching database snapshot in the checkout. Earlier records
confirm successful Intel D3D11VA indexing of 4K HDR HEVC with irregular PTS.
The native default made a cold software decode possible. Multiple full hash
passes, storage read speed, packet demux and hardware execution also affect
wall time. The observed cause remains undetermined.

On Cloud Linux, loading and validating 172,800 synthetic occurrences from
SQLite took a median 0.285 s across seven new connections. This measures
index lookup, evidence digest and ordered PTS validation. It excludes the
source hash, decode and extraction. Five warm local reads of a 512 MiB
synthetic file had median 1.199 s for a full fingerprint and 0.001 s for
sampling alone. These figures measure this environment and do not predict
the workstation's I/O or decoding rates. A verified source still gets a
full content hash at independent qualification boundaries. The index cache
does not treat size and timestamps as a substitute for verified bytes.
