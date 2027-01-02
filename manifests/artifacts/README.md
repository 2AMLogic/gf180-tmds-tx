# manifests/artifacts

Committed manifests for evidence whose bytes live in the artifact store, not in
git. One manifest per simulation run:
`<bench>-<record-id>.manifest.json`, cited from the run's
`sim/<bench>/records/<record-id>.md` (**Links**).

- **What a run commits**: this manifest and the summary record, which lists
  name, size and sha256 per object. The raw per-corner logs are not committed.
- **Entry names** are the paths the logs would have had on disk:
  `sim/<bench>/corners/<record-id>/<corner-id>.log`. `sim/check_records.py`
  runs the corner-id grammar and the Operating point rate cross-check over
  these names.
- **One member per key**: no object in a manifest writes a key twice. JSON
  leaves a repeated key to the reader (Python's `json` keeps the last member,
  SQLite's `json_extract` the first), so an entry with two `name` members
  named one log differently to each while every check passed. The writer,
  `sim/check_records.py` and `scripts/check_artifact_manifests.py` decode a
  manifest with one function (`decode_json` in `sim/harness/provenance.py`)
  and reject such a file, whichever member comes last and however a key is
  escaped. The same key in two entries is two objects' members.
- **URIs** are logical `artifact:<key>` only; no bucket, endpoint or broker URL
  appears anywhere in the repo. `scripts/check_artifact_manifests.py` (lint
  step 8) rejects anything else, rejects a malformed entry, and fails if a
  stored object's bytes are also committed. "Anywhere" is every string in the
  manifest, not only a `uri`: an `s3://`, `http://` or `https://` address or
  an `arn:aws:` name is rejected in any letter case and however the JSON
  escapes it, so a manifest cannot carry an ordinary web link either. The
  Spot job envelope is held to the same pattern.
- **Append-only**: a manifest is never edited or deleted; a re-run mints a new
  record-id and manifest.
- **Writing**: `python3 sim/run_corners.py <bench>` stages logs under the
  git-ignored `sim/.work/.stage/` and stores them with one `klt artifact put`
  call. It needs `KLT_ARTIFACT_BROKER` set and a `klt` 0.10.1 or later (the
  first with `artifact put --name-prefix`), and exits nonzero before
  simulating otherwise. The `klayout-tools==0.10.0` build CI pins for signoff
  grading (`signoff/README.md`) is older than that; CI never stores a run.
  There is no flag that commits the bytes instead.
- **Checked before publishing**: the writer reads the manifest `klt` leaves
  with the reader lint step 8 uses (`sim/harness/artifact_manifest.py`). A
  put that exits 0 with a manifest that check rejects (a `uri` ending in
  another digest, a broker URL inside the key, a missing `size`) publishes
  nothing: the run exits 3 with the logs still staged. The writer also pairs
  each sorted entry with the sorted staged log it must name and compares the
  entry's `size` and `sha256` with that file (one more local read per log), so
  a receipt whose entries are swapped between two equal-size logs, or that
  misreports a log, is refused the same way. Only the Git checks (no stored
  bytes committed) wait for lint.
- **Checking against the store**: `klt artifact verify <manifest>` (needs the
  broker, so CI does not run it).
- **Spot campaigns**: a record produced by `sim/run_spot_campaign.py` (the
  grid ran as one `repo-script` job on the Spot batch fleet) stores its logs
  the same way and additionally commits a public-safe job envelope,
  `sim/<bench>/records/<record-id>.job.json`, beside the record. It names the
  job, image and commit, never a storage location (`sim/README.md`, "Spot
  campaigns").

Records minted before this layout keep their committed logs under
`sim/*/corners/`; history is untouched.
