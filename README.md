# DMR IQ Surveyor

Offline Python tooling for inspecting SDRconnect wideband IQ recordings, producing spectrum products, detecting DMR-like channels, extracting decoder-ready audio, running DSD-FME, and maintaining a persistent channel inventory.

The project is designed for a Raspberry Pi and SDRplay workflow. Wideband IQ files remain memory mapped and heavy stages run sequentially.

## Implemented stages

- Phase 1: RIFF/RF64 and SDRplay metadata inspection
- Phase 2: streamed FFT, noise floor, occupancy and waterfall
- Phase 3: narrowband candidate detection and ranking
- Phase 4: streamed channel extraction and DSD-FME attempts
- Phase 4.1: evidence-quality polarity scoring, active-slot parsing and peak-safe PCM
- Phase 5: persistent event, session and channel inventory in SQLite
- Phase 5.1: validated 10m/500k/250k targeted-capture profiles, metadata and standalone-log import
- Phase 5.2: exact 5m and 62k5 profiles for additional SDRconnect recording modes
- Phase 6A: protocol-agnostic RF survey (discovery, persistent inventory, run comparison), the first step toward multi-protocol support (P25 in 866-870 MHz)
- Phase 7: multi-session P25 site geolocation (reference registry, censored-likelihood grid posterior, credible-region polygons) and a field web app
- Phase 7.1: live (moving) survey — measure while driving, write no IQ, one virtual stop per 150 m
- Phase 8 (Stages 1–2): fixed-frequency emitter geolocation with no protocol decoding, and a calibration harness that measures whether credible regions are honest

## Project documentation

- [`docs/development-history.md`](docs/development-history.md)
- [`docs/phase4-design.md`](docs/phase4-design.md)
- [`docs/phase5-design.md`](docs/phase5-design.md)
- [`docs/phase5-session-semantics.md`](docs/phase5-session-semantics.md)
- [`docs/PHASE5-1-TARGETED-CAPTURE.md`](docs/PHASE5-1-TARGETED-CAPTURE.md)
- [`docs/PHASE5-2-ADDITIONAL-RATES.md`](docs/PHASE5-2-ADDITIONAL-RATES.md)
- [`docs/phase6-design.md`](docs/phase6-design.md)
- [`docs/phase6a-survey.md`](docs/phase6a-survey.md)
- [`docs/phase7-geolocation-design.md`](docs/phase7-geolocation-design.md)
- [`docs/phase8-fixed-emitter-geolocation.md`](docs/phase8-fixed-emitter-geolocation.md)
- [`docs/phase8-field-app-locate.md`](docs/phase8-field-app-locate.md)
- [`docs/phase8-burst-emitter-feasibility.md`](docs/phase8-burst-emitter-feasibility.md)
- [`docs/projects-and-campaigns.md`](docs/projects-and-campaigns.md)
- [`docs/OPERATIONS.md`](docs/OPERATIONS.md)
- [`docs/PHASE7-FIELD-GEOLOCATION.md`](docs/PHASE7-FIELD-GEOLOCATION.md)
- [`docs/PHASE6-FIELD-800MHZ.md`](docs/PHASE6-FIELD-800MHZ.md)
- [`docs/FIELD-RECORDING-GUIDE.md`](docs/FIELD-RECORDING-GUIDE.md)
- [`docs/TRANSMITTER-LOCATION-STUDY.md`](docs/TRANSMITTER-LOCATION-STUDY.md)
- [`docs/FIELD-SESSION-METADATA-TEMPLATE.csv`](docs/FIELD-SESSION-METADATA-TEMPLATE.csv)
- [`docs/NEXT-CONVERSATION-HANDOFF.md`](docs/NEXT-CONVERSATION-HANDOFF.md)

The field guide is the authoritative checklist before every future recording session.

## Install

```bash
sudo apt update
sudo apt install -y git python3 python3-venv python3-pip
cd dmr-iq-surveyor
./scripts/bootstrap.sh
source .venv/bin/activate
```

DSD-FME is optional for extraction. When it is missing, Phase 4 still creates discriminator WAV files and records `decoder_unavailable`.

## Configured Shahar workflow

```bash
cd ~/Projects/dmr-iq-surveyor
source .venv/bin/activate

./scripts/run_shahar_recordings.sh
./scripts/run_shahar_spectrum.sh
./scripts/run_shahar_detection.sh
./scripts/run_shahar_decode.sh
chmod +x scripts/run_shahar_inventory.sh
./scripts/run_shahar_inventory.sh
```

The two original SDRconnect recordings are analyzed independently and are never concatenated across their gap.

## Phase 1 — inspection

```bash
dmr-surveyor inspect /path/to/recording.wav --output runs/my-run/inspect
dmr-surveyor inspect-batch config/shahar_recordings.yaml
```

Phase 1 validates container metadata, sample encoding, center frequency, frame counts, clipping, zero regions and bounded IQ statistics.

## Phase 2 — spectrum

```bash
dmr-surveyor spectrum \
  /path/to/recording.wav \
  --output runs/my-run/spectrum

dmr-surveyor spectrum-batch config/shahar_recordings.yaml
```

Spectrum artifacts include average, max-hold and percentile spectra, local noise floor, occupancy and a reduced waterfall.

Power is relative `dBFS/Hz`, not calibrated dBm. DC and passband-edge regions are flagged rather than silently removed.

## Phase 3 — candidate detection

```bash
dmr-surveyor detect \
  runs/my-run/spectrum \
  --output runs/my-run/candidates

dmr-surveyor detect-batch config/shahar_recordings.yaml
```

The detector scores integrated average and P95 SNR, occupancy, occupied width, equivalent width, spectral fill, symmetry, persistence, raster proximity and peak concentration.

A `dmr_like_narrowband` label is a spectral hypothesis, not decoder confirmation.

## Phase 4 — extraction and DSD-FME

Extract one 10 MS/s channel:

```bash
dmr-surveyor extract-channel \
  /path/to/recording.wav \
  --frequency 165625000 \
  --output runs/manual-165625000
```

Decode an existing discriminator WAV:

```bash
dmr-surveyor decode-channel \
  runs/manual-165625000/discriminator.wav \
  --output runs/manual-165625000/decoder
```

Run ranked candidates:

```bash
dmr-surveyor decode-batch config/shahar_recordings.yaml
```

DSP path:

```text
wideband complex IQ
  -> phase-continuous mixer
  -> validated FIR decimation profile
  -> 50, 62.5 or 100 kHz complex baseband
  -> channel low-pass
  -> FM phase discriminator
  -> rational resampling
  -> 48 kHz mono PCM16
  -> DSD-FME normal and inverted profiles
```

## Phase 4.1 — decoder evidence quality

Only signed `Sync: +DMR` or `Sync: -DMR` lines count as explicit sync evidence. Attempts are classified as:

```text
dmr_sync_only
dmr_confirmed_degraded
dmr_confirmed_clean
```

Polarity scoring considers numeric Color Code ratio, dominant-CC consistency, clean sync ratio, decoder errors, coherent activity, voice-stage diversity and false inverted-decoding patterns.

Slot counts use only the bracketed active token, `[SLOT1]` or `[slot2]`.

PCM normalization uses a percentile target plus a hard peak-safe scale. The default PCM16 output contains zero clipped samples.

## Phase 5 — persistent inventory

Import one Phase 4/4.1 decode tree:

```bash
dmr-surveyor inventory-build \
  runs/20260713_163671500Hz/decodes \
  --output runs/20260713_163671500Hz/inventory \
  --database runs/inventory/dmr_inventory.sqlite3 \
  --run-id 20260713_163671500Hz_phase4_1
```

Configured import:

```bash
dmr-surveyor inventory-batch config/shahar_recordings.yaml
```

Phase 5 parses selected best-polarity logs into:

- signed sync, Color Code and active-slot events;
- IDLE, CSBK, DATA, VOICE and VC1–VC6 events;
- Activity Update states;
- explicit Talkgroup/Target and Radio/Source IDs;
- vendor-data and network-state evidence;
- decoder errors;
- correlated per-slot sessions.

The SQLite database contains:

```text
runs
attempts
events
sessions
channels
```

Re-importing the same `run_id` replaces that run. A different run ID accumulates into the same persistent channel inventory.

Sessions made entirely of decoder errors are retained as `error_only`. Reports distinguish total, meaningful, and error-only session counts.

DSD-FME clock strings are preserved as decoder-clock evidence. They are not treated as guaranteed original RF capture timestamps.

## Phase 5.1 and 5.2 — targeted known-frequency capture

Supported exact-rate profiles:

| Profile | Input rate | Intermediate rate |
|---|---:|---:|
| `10m` | 10,000,000 S/s | 100,000 S/s |
| `5m` | 5,000,000 S/s | 100,000 S/s |
| `500k` | 500,000 S/s | 100,000 S/s |
| `250k` | 250,000 S/s | 50,000 S/s |
| `62k5` | 62,500 S/s | 62,500 S/s |
| `auto` | detected | detected |

A rate/profile mismatch fails before IQ processing.

Process a known channel without Phase 2 or Phase 3:

```bash
dmr-surveyor targeted-decode \
  /path/to/channel-centered.wav \
  --frequency 164537500 \
  --profile auto \
  --metadata config/my_targeted_capture.yaml \
  --run-id field_20260720_site_a \
  --output runs/targeted/field_20260720_site_a \
  --database runs/inventory/dmr_inventory.sqlite3
```

Helper:

```bash
chmod +x scripts/run_targeted_164537500.sh
./scripts/run_targeted_164537500.sh \
  /path/to/channel-centered.wav \
  config/my_targeted_capture.yaml \
  field_20260720_site_a \
  auto
```

Capture metadata is preserved in extraction reports, Phase 5 exports, and `attempts.capture_metadata_json` in SQLite.

Import a DSD-FME log produced elsewhere:

```bash
dmr-surveyor inventory-import-log \
  /path/to/dsd-fme.log \
  --frequency 164537500 \
  --run-id external_20260720_site_a \
  --recording-id site_a \
  --metadata config/my_targeted_capture.yaml \
  --output runs/standalone/external_20260720_site_a \
  --database runs/inventory/dmr_inventory.sqlite3
```

See [`docs/PHASE5-1-TARGETED-CAPTURE.md`](docs/PHASE5-1-TARGETED-CAPTURE.md) and [`docs/PHASE5-2-ADDITIONAL-RATES.md`](docs/PHASE5-2-ADDITIONAL-RATES.md).

## Does Phase 5 require another field recording?

No. Phase 5 can be run and validated using the existing Phase 4.1 outputs.

New recordings are needed only to add new evidence, such as:

- longer voice/control activity for Talkgroup and Radio IDs;
- measurements from additional locations;
- transmitter coverage and location studies;
- cleaner recordings of degraded or edge-of-passband channels.

## Field recording modes

### Multi-location survey

Use short, identical wideband captures at multiple sites to compare all confirmed channels.

Recommended first campaign:

```text
center frequency: 164.831250 MHz
sample rate:      10.000 MS/s
capture length:   15–20 seconds
repeats:          2 per site
sites:            8–12
AGC:              off
manual gain:      identical at all sites
```

One recording covers all eight confirmed channels simultaneously. See [`docs/FIELD-RECORDING-GUIDE.md`](docs/FIELD-RECORDING-GUIDE.md).

### Targeted identity capture

The first targeted channel is:

```text
164.537500 MHz
Color Code 8
```

Recommended first profile:

```text
center frequency: 164.537500 MHz
sample rate:      500 kS/s
capture length:   5–15 minutes
AGC:              off
manual gain:      fixed and recorded
```

The `500k` profile remains the preferred first long capture. `250k` is supported, while `62k5` is intended for already-created narrow SDRconnect IQ files with limited tuning margin. `5m` supports short wideband candidate extraction.

### Transmitter location study

Sequential recordings from one receiver can build a coverage heatmap and reduce the probable search area. RSSI alone normally cannot produce a precise coordinate.

Preferred progression:

1. multi-location RSSI heatmap;
2. closer repeat measurements;
3. directional bearings from at least three sites;
4. simultaneous synchronized TDOA or coherent AoA only when higher precision is required.

See [`docs/TRANSMITTER-LOCATION-STUDY.md`](docs/TRANSMITTER-LOCATION-STUDY.md).

## Confirmed short-capture inventory

| Frequency | Color Code | Activity |
|---:|---:|---|
| 162.525000 MHz | 8 | CSBK/data |
| 162.587500 MHz | 5 | CSBK/data |
| 164.300000 MHz | 7 | mostly idle |
| 164.325000 MHz | 6 | mostly idle |
| 164.537500 MHz | 8 | idle and Group Voice |
| 164.725000 MHz | 7 | idle/data |
| 165.625000 MHz | 6 | idle/data, degraded |
| 167.137500 MHz | 7 | idle/data |

The short source captures did not contain reliable Talkgroup or Radio IDs. Empty ID lists are retained and are not replaced by guesses.

## IQ orientation

The original recordings use the conventional `IQ` assumption, but statistics alone cannot prove orientation. Phase 3 preserves the mirrored `QI` alternative. DSD-FME `-xr` symbol inversion is a separate question from IQ/QI frequency orientation.

## Phase 6A — protocol-agnostic RF survey

```bash
dmr-surveyor survey run recording.wav --band central_800 --site home
dmr-surveyor survey list
dmr-surveyor survey show RUN_ID
dmr-surveyor survey compare RUN_A RUN_B --band central_800
```

Given one wideband IQ recording, Phase 6A discovers active RF signals with no prior frequency list, using bounded time-segmented analysis so runtime and memory stay predictable on long captures. Every observation stores relative `dBFS/Hz` power (never dBm without calibration), an honestly separated `occupancy_pct` (fraction of analyzed time busy) and `persistence` (fraction of segments independently detected), and a measured usable passband rather than an assumed Nyquist width. No protocol decoder runs in Phase 6A: `classification` is always `unknown`; `spectral_class` is a spectral-shape hypothesis, never a protocol confirmation.

Runs and observations persist in the same SQLite database as the DMR inventory (`runs/inventory/dmr_inventory.sqlite3` by default), extended additively — existing tables are untouched. `survey compare` works with no protocol decoder installed and reports `NEW`, `MISSING_THIS_RUN`, `STABLE`, `SNR_CHANGE`, `OCCUPANCY_CHANGE`, `PERSISTENCE_CHANGE`, or `NOT_COMPARABLE` between two runs.

`--campaign <id>` tags a run with the collection round it belongs to -- on `survey run`, `survey capture`, `live stop` and `web serve`. Left unset a run is unassigned, which is what every run recorded before campaigns existed is; none was backfilled. `--campaign <id>` is also an **analysis boundary**, not only a tag: pass it to `geo measurements`, `geo solve`, `geo sites`, `geo history`, `geo plan`, `geo export` and `scripts/campaign_digest.py`, and every derived value -- the reference gain, the noise floor, the common-mode offsets, the solutions, the next-stop plan and the exports -- is computed from that round's runs alone. Runs recorded before campaigns existed carry no campaign and are excluded rather than swept in. Without the flag every command reads the whole database, exactly as before.

`survey compare` reports `campaign_differs` and names both rounds when two runs come from different ones. It never blocks: comparing two rounds is the point of running a second one, and what a reader needs is to know that a level difference may be the rounds rather than the RF.

Band profiles (`config/bands/*.yaml`, e.g. `central_800.yaml` for 866-870 MHz, `central_800_recon.yaml` for a short first-look capture) describe where to look; site profiles (`config/sites/*.yaml`, copy `home.example.yaml`) record the fixed measurement context. See [`docs/phase6a-survey.md`](docs/phase6a-survey.md) for the full design, schema and acceptance criteria, [`docs/phase6-design.md`](docs/phase6-design.md) for the overall Phase 6 roadmap toward P25, and [`docs/PHASE6-FIELD-800MHZ.md`](docs/PHASE6-FIELD-800MHZ.md) for a field-ready capture procedure at a new site.

## Phase 7 — P25 site geolocation

**Geolocation maturity: experimental.** The estimator itself is exercised by the test suite and CI,
but the current P25/868 MHz workflow has not received in-band ground-truth validation -- no
transmitter of known position has yet been measured at 868 MHz to check the model against. Software
tests passing is not evidence of RF accuracy. See `docs/known-issues-v0.10.md`.

```bash
dmr-surveyor geo import-sites config/p25_sites.csv --snapshot-id p25_sites_v1
dmr-surveyor geo sites
dmr-surveyor geo measurements
dmr-surveyor geo solve --output runs/geo
dmr-surveyor geo history BEE00:37D:1:30
dmr-surveyor geo export runs/geo/map.geojson
```

Phase 7 turns the Phase 6A observation inventory into per-site transmitter *location estimates*: a
posterior probability surface and credible-region polygons for each P25 site, built from several
passive recording sessions made at different places and improving as sessions accumulate.

### Site attribution is explicit, never assumed

A received level measured on a frequency is not a measurement of a site. Every measurement stores how
it was attributed:

| `attribution` | Meaning | Used by the solver |
|---|---|---|
| `decoded` | RFSS/Site read from control-channel decoder evidence | yes (reserved; nothing emits it yet) |
| `inferred_unique` | measured, and exactly one registry site uses that frequency | yes, flagged |
| `ambiguous_reuse` | measured, but more than one site uses that frequency | no — excluded with a reason |
| `frequency_unknown` | site is known, no control-channel frequency on record | no — nothing to measure |

and separately, whether it can be used at all:

| `usability` | Meaning |
|---|---|
| `usable` | inside the run's *measured* usable passband, and the run has a position |
| `not_covered` | outside the measured passband. **Not evidence** — we did not look there |
| `level_unreliable` | detected outside the measured passband, so the roll-off understates its level |
| `receiver_artifact` | landed on the receiver's own DC/LO spike, whose level is a property of the radio |
| `superseded_channel` | the site has two control channels; only one may count per stop |
| `run_excluded` | the whole stop was barred — a truncated capture, driver overflows, or set aside by the operator |
| `no_position` | the run has no coordinates |
| `ambiguous` | excluded by the ladder above |

A NAC is not a site identifier — one NAC is routinely shared by many sites in a system — so it is
stored as context and never used to attribute a measurement.

### Detections and non-detections are both evidence

A frequency that was inside the measured passband and produced nothing is a **left-censored**
measurement, not a missing one, and is often what closes a region. A campaign made entirely of
detections is reported `unbounded_region`, correctly.

### The estimator

For each site, a grid posterior over position with the log-distance model
`mu = P0 - 10 n log10(d/d0)`, Gaussian shadow fading, and `P0`/`n` marginalised out. Detections use a
Gaussian likelihood; non-detections use `Phi((y_threshold - mu)/sigma)`. Evaluation is a bounded
coarse pass over the whole region followed by a fine pass restricted to where the mass is, chunked
over cells so peak memory does not scale with the grid. Credible regions are highest-density regions,
emitted as GeoJSON MultiPolygons with holes where the posterior is annular.

The solver refuses rather than guessing:

| `status` | Raised when |
|---|---|
| `ok` | enough evidence and geometry for a bounded region |
| `insufficient_evidence` | fewer than `--min-detections` (default 2) usable detections, or fewer than 2 independent constraints -- `(detections - 1) + non-detections` -- on the position |
| `unbounded_region` | the 90% region reaches the edge of the analysed area |
| `weak_geometry` | detections span under 90 degrees of azimuth around the estimate |

A region is a search-area reduction, not a transmitter coordinate, and reports never present the
posterior mode as one. Simulcast — several transmitters keyed together as one logical site — is not
modelled; every solution records `source_model: single_transmitter_assumed`.

### Where to go next

```bash
dmr-surveyor geo plan
```

Geometry decides a campaign more than stop count does, and choosing well is hard from inside a car.
After every solve the system ranks candidate places by how much a stop there would teach: for each
site, the binary entropy of the detection probability its current posterior predicts, weighted so a
site already pinned down stops pulling the plan, and damped near places already measured.

A place where a site is certainly heard, or certainly not, teaches nothing about where it is. A place
where the posterior genuinely cannot say teaches the most. The field app draws this as a layer and
numbers the top suggestions; `geo export plan.gpx --format gpx` loads them into a phone navigator.

It is a planning aid computed from current beliefs, not a prediction about the transmitters.

### Keeping stops comparable

The method compares levels between places, so anything that shifts one stop's levels as a whole
corrupts it. Three guards, all reported whether or not they fire:

- **Per-stop common-mode offset.** If every site heard at one stop sits the same distance from its
  predicted level while the rest of the campaign fits, the stop is what differs — a re-seated
  antenna, local interference, front-end compression. The solve runs a second pass with that offset
  removed. It is only estimated where it is identifiable (three or more sites heard), only applied
  when the sites actually agree on it (a large but scattered residual is model misfit, not a shared
  shift), and the reported magnitude is a lower bound because the first pass already absorbed part
  of it. `--no-common-mode` reports without applying.
- **Gain drift.** Measurements from a stop recorded at a gain other than the campaign's are
  flagged. That check reads `sites.gain`, the site profile's declaration, which is rewritten on
  every run -- so stops sharing one site profile all report the same value, and editing that
  profile later rewrites what earlier stops appear to have used. Each run now also records its
  own receiver state in `survey_runs.hardware_json`: what the radio reported back, what it was
  asked for, and the profile as it stood, kept apart. `scripts/campaign_digest.py` shows every
  gain with that label. The solver still reads the old value.
- **Noise-floor shift.** Levels are SNR above the local noise floor, so a floor that moves takes
  every level with it. A stop more than 4 dB from the campaign's median floor is flagged.

### Managing stops and exporting

The field app's **Stops** tab lists every stop and can set one aside — its measurements stop
counting, the reason is recorded, and it can be put back — or delete it outright. Exports:

```bash
dmr-surveyor geo export survey.kml --format kml   # regions over imagery in Google Earth
dmr-surveyor geo export stops.gpx --format gpx    # suggested next stops for a navigator
dmr-surveyor geo export map.geojson               # everything, for anything else
```


### Field web app

For a Raspberry Pi that should bring the app back by itself after a reboot, install it as a service
instead of running any of the commands below by hand -- see **[docs/OPERATIONS.md](docs/OPERATIONS.md)**.
That path binds the Tailscale address rather than every interface, and keeps a token that survives a
restart so the bookmark on the phone keeps working. The commands here remain exactly as they were,
for running it by hand.

```bash
dmr-surveyor web serve --host 0.0.0.0 --token auto \
  --band central_800_narrow --site mobile --output runs/field
```

This serves plain HTTP: a stationary stop still works (mark a position by tapping the map), but a
**live drive cannot run** without HTTPS -- see the secure-context note below. To test Drive over
HTTPS, add `--tls` on a trusted staging network:

```bash
dmr-surveyor web serve --host 0.0.0.0 --tls --token auto \
  --band central_800_narrow --site mobile --output runs/field
```

A local control surface served by the Pi and opened from a phone on the same hotspot: mark your
position (phone GPS or a map tap), record a stop with one button, watch capture -> survey ->
measurements -> solve progress live, and see the measurement points and credible regions on the map.
Built on the standard library's HTTP server with a dependency-free single-page app — a field tool
must not fail because a dependency did not install.

It binds to loopback unless `--host` says otherwise, because the API can start a capture; on an open
network pass `--token auto` and use the printed URL.

Browsers gate `navigator.geolocation` behind a *secure context*: over plain HTTP a phone does not
merely warn, it refuses to share GPS at all. Pass `--tls` and the app issues a self-signed
certificate covering loopback and the Pi's own addresses, prints its SHA-256 fingerprint, and serves
over HTTPS. Accept the warning once per device ("Advanced" -> "Proceed"), or install the certificate
to trust it permanently — it is issued for 397 days precisely so a phone will accept it as trusted.
The pair lives in `<output>/tls` and is reused, not reissued, so a phone that has trusted it stays
trusted; `--tls-cert/--tls-key` take your own instead. Without TLS you can still tap the map to place
a position, but a **live drive cannot run**.

The solve that runs after each stop uses a coarser grid (`--solve-resolution-m`, default 250 m) so it
finishes in seconds; `--no-solve-after-capture` skips it entirely on a long campaign. Run
`dmr-surveyor geo solve --resolution-m 100` once at the end of the day.

**Recordings are not kept for long.** A 5 MS/s, 90 s stop writes 1.68 GiB, so a 20-stop campaign
would be 33 GiB — more than a Pi in the field has. The recording is only needed until the survey has
extracted its observations into SQLite, so free space is checked *before* every capture (a capture
that does not fit is refused, with the numbers) and, after a survey succeeds, recordings beyond
`--keep-recordings` (default **1**, so the most recent stop can still be re-analysed) are deleted,
with each deletion written to a ledger and every capture's `*_capture_report.json` left behind. A
failed stop keeps its IQ regardless of this setting. Pass `--keep-recordings 0` to keep none, or a
higher number on a campaign with more storage headroom; `live stop` measures the same thing without
writing IQ at all. The default of 1 is a transitional policy — no event-triggered IQ snippet
mechanism exists yet (see `docs/known-issues-v0.10.md`), so keeping zero recordings would leave
nothing to replay a field anomaly against.

### Live (moving) survey

A stationary stop records IQ; a drive does not record anything at all. The receiver streams
continuously, each second of samples is reduced to a spectrum and tagged with where the phone said
the car was, and the samples are dropped. Every 150 m square of road becomes one ordinary
`survey_runs` row with its observations — about **8 KiB, measured** — so a 13 km drive costs under a
megabyte and a whole campaign of driving costs single-digit megabytes. That is the reason the mode
exists on a Pi that does not have gigabytes to spare.

Because a bin is written as an ordinary survey run, `geo measurements`, `geo solve`, the stop list,
the exclusions, the common-mode check and the next-stop planner consume a drive without knowing one
happened.

Open the app over HTTPS on the phone, go to the **Drive** tab, tap *Share my location*, then *Start
drive*. Bins appear on the map as they are written. **Solve now** refreshes the credible regions
when you ask for it — bins are written the whole time either way, and a solve only decides when the
map catches up with them, at the cost of CPU the receiver is competing for. Stopping the drive runs
a final solve. Set `live_solve_every_bins` above zero to have it happen on its own.

**A GPS on the Pi, and a calibrated gain.** `web serve --gnss-device auto` (or
`FIELD_GNSS_DEVICE` for the service) reads a USB GNSS receiver such as a u-blox VK-162 directly, so
a drive no longer depends on the phone's GPS or on HTTPS; the phone becomes the fallback. The
Drive tab's **Calibrate gain** button steps the receiver through a gain ladder with a progress bar
and picks the least sensitive setting that still gives the best SNR, applying it only while the
campaign has no measurements yet. See
[`docs/FIELD-DRIVE-USB-GPS-AND-GAIN.md`](docs/FIELD-DRIVE-USB-GPS-AND-GAIN.md).

**Driving alone.** While a drive runs the tab shows three large numbers — bins, sites heard in the
last bin, GPS age — and speaks the events a driver cannot look down for: drive started, GPS lost
and back, every fifth bin, a stop suggestion, "done, you can drive" after a hold, drive stopped. The
screen is held awake for the length of the drive because some browsers throttle the GPS watch when
the tab sleeps. Voice can be turned off on the tab.

**"Worth a stop here."** A drive bin integrates for ten seconds. When a bin shows a registry
control channel that missed the detection gate by less than 3 dB in most of its windows, the app
says so, names the sites, and offers **Measure here, 60 s**. That is a *hold*: binning pauses, the
receiver integrates where it stands, the result is written as a `live_stop` run that supersedes the
drive bin at that spot, and binning resumes. If the positions during a hold spread more than 30 m
the row is written with `moved_during_hold: true` — kept, since the data is real, but not passed
off as stationary. A hold cannot make a detection out of nothing (see below); it settles a coin flip.

**A second day on the same road.** Every drive bin's id carries the place *and* the session.
Re-driving a road writes new bins and marks the earlier ones `superseded by …` — kept, with their
observations, but barred from the solve, so two days are one constraint per place and a free
consistency check. The digest puts the two side by side: median level shift and spread over the
channels both drives heard.

**What was measured about sensitivity, and what it rules out.** Every bin of the first real drive
hit the 10-window cap, so two levers were measured rather than reasoned about, with the live
pipeline's own detector on a synthesised 12.5 kHz carrier at in-channel SNRs around the 9 dB p95
gate:

| in-channel SNR | 5 windows | 10 windows | 20 windows | 30 windows |
|---|---|---|---|---|
| 3 dB | 0% | 0% | 25% | 25% |
| 5 dB | 25% | **100%** | 100% | 100% |
| 7 dB | 100% | 100% | 100% | 100% |

More *windows* past ten buy nothing: the cap stays at 10. And more *periodograms per window* go
the wrong way — at 5 dB, 24 frames detected 100% and 150 frames detected 0%. `p95_snr_db` is the
per-bin 95th percentile *across frames*, and with 24 frames that is roughly the second-highest of 24
chi-squared samples, inflated by a few dB above the true level; at 150 frames it converges to the
true ~5 dB and correctly fails the gate. So the detection floor is the gate itself, around 5 dB true
in-channel SNR in practice, and no amount of averaging moves it. Averaging only narrows the
*variance* of the decision — which is exactly what a hold is for: a channel at 6–9 dB is a coin
flip in one ten-second bin and a settled answer after sixty seconds. Each run now records its
`frames_per_window`, because a drive bin (24) and a recorded stop (~150) sit on different points of
that curve and a reader of the two side by side should know it.

**The drive view of a recorded stop.** Rather than leave that difference as a footnote, every
recorded stop taken through the field app is also read back the way a drive bin would have heard it:
one-second windows, 24 spread periodograms each, at the live FFT size, through the same
`spread_frame_starts` the drive loop uses. The result is stored as a second survey run named
`<run_id>_drive_view` (`mode: drive_view`, `derived_from`), beside the stop and with the stop's own
analysis and labels untouched, and is excluded from geolocation on the spot with the reason
`drive_view of <run_id>` — the solver must not see one stop as two agreeing places. What it buys is a
measurement on real air of the thing the synthetic table only predicted: the digest lists, over all
such pairs, the channels heard by both statistics, only by the long average, and only by the drive
statistic, with the median level shift between them. `survey run --drive-view` does the same for a
recording analysed by hand; the field app has it on by default (`drive_view_for_stops`).

**An exclusion takes effect at the next solve, whenever it was written.** A measurement row
carries the verdict that was true when it was built, and a superseded bin's exclusion is written
later, by the drive that replaced it. `geo solve` (and the field app's solves) now begin by
rebuilding the measurements of every run whose stored verdict disagrees with its exclusion, in
either direction, and the report lists them under `measurements_refreshed`. Before this, a bin
re-driven on day two kept counting beside its replacement until someone ran a full
`geo measurements` by hand. In the same spirit, a one-run rebuild now judges gain drift and noise
floor against the whole campaign rather than against the run itself, and a live run id is made
unique structurally (`…_2`, `…_3`) rather than by the clock, so two stationary measurements of one
place in one session are both kept.

**Both halves of the gain are stored.** The SDRplay's manual gain is an IF gain reduction *and* an
LNA state, and only the first was written to the database, so the digest's gain-discipline check
covered half the setting. `sites.lna_state` (additive, `NULL` on rows written before it existed) now
carries the state actually applied at each stop and each drive, and the digest reports it the same
way it reports IFGR: one value across the campaign, a warning when it varies, and "not recorded"
where an older stop cannot say.

Two length scales decide the design, and neither is adjustable by taste:

- **A window is one second.** At 50 km/h that is 14 m, about 40 wavelengths at 868 MHz — the
  drive-test convention for averaging fast (multipath) fading out of a level to recover the local
  mean, which is the quantity the path-loss model is written in.
- **A measurement covers 150 m of road, at every speed.** Feeding the solver a measurement per
  second would treat a thousand correlated samples as a thousand independent constraints and shrink
  a region by a factor near 240, almost all of it fabricated. 150 m is not a compromise between
  detail and caution — it is the shortest span that does not over-claim, and that was measured. A
  simulated city drive under *correlated* shadow fading (Gudmundson, σ = 6 dB, decorrelation 20 m),
  20 trials per spacing, asking the only question that matters about a credible region — does it
  contain the transmitter as often as it says?

  | spacing | measurements | 90% region contained the truth | median area |
  |---|---|---|---|
  | 50 m | 146 | **60%** | 151 km² |
  | 80 m | 91 | 80% | 218 km² |
  | 100 m | 73 | 80% | 261 km² |
  | 150 m | 48 | **90%** | 370 km² |

  Urban fading decorrelates over 10–50 m, so shortening the span in a city looks free. It is not: a
  90% region that contains the truth 60% of the time is not a smaller region, it is a false one.
  Adjacent spans *average* neighbouring ground, and the residual correlation between those averages
  accumulates across a drive. (Those regions all touched the analysed edge, so the areas are
  inflated; the coverage column carries the result. Twenty trials put about ±10 points on each
  figure — enough to separate 60% from 90%, not 80% from 90%.)

  What speed does change is the **pitch discipline**. A measurement starts only once the receiver
  has travelled a full span from where the last one began — because crawling in traffic a bin fills
  its ten-window cap in 40 m, and without the hold the next measurement would start there, which is
  the 50 m row above arriving by accident. Underneath, the grid is a fixed 50 m ledger of measured
  road rather than the measurement size, so no two measurements can ever cover the same ground — at
  any speed, on any day. Set `live_adaptive_bins: false` for the plain grid, which has no such
  guarantee at its cell boundaries.

The detector scans every raster step of the band once per window in a bin, so closing a bin is
seconds of arithmetic — and every one of those seconds is a second the SDR is not being read. It
therefore runs on a second thread while the stream keeps going, with a one-deep queue: when analysis
falls behind the road the bin is analysed inline (counted as `bins_analysed_inline`) rather than
queued without bound or thrown away. Live analysis uses a 16384-point FFT, 305 Hz at 5 MS/s;
measured against 65536 on a synthesised 12.5 kHz carrier at 35, 20 and 10 dB the reported SNR agrees
to within 0.2 dB, so a drive's bins and a stationary stop's offline analysis stay on **one scale**,
at a quarter of the memory and a third of the detection cost. End to end, one second of 5 MS/s
stream costs about 0.22 CPU-seconds across both threads on a development machine.

Sampling is therefore **time-triggered, placement is distance-triggered**. Standing still is bounded
too: a bin closes after `live_max_windows_per_bin` windows (10) instead of accumulating spectra for
as long as the car sits there, so a red light costs ~17 MB rather than 100 MB a minute, and windows
after that are dropped before the FFT.

Without a phone — for a stationary measurement that writes no IQ:

```bash
dmr-surveyor live stop --latitude 32.0500 --longitude 34.7900 --seconds 30 \
  --band central_800_narrow --site mobile
```

A 30 s live stop replaces a 560 MiB recording with an 8 KiB row. What is lost is the recording
itself: a live measurement cannot be re-analysed later with different settings, because the samples
are gone. That is the trade, and it is the right one when the alternative is not measuring at all
for want of a card.

See [`docs/phase7-geolocation-design.md`](docs/phase7-geolocation-design.md) for the full design and
schema, [`docs/PHASE7-FIELD-GEOLOCATION.md`](docs/PHASE7-FIELD-GEOLOCATION.md) for the campaign
procedure, and [`config/p25_sites.example.md`](config/p25_sites.example.md) for the snapshot format.


## Phase 8 — fixed-frequency emitter geolocation

Locates a transmitter that is on the air on a known frequency, with no protocol decoding: the
emitter *is* its frequency. It reuses the Phase 7 estimator unchanged, but attaches measurements to
a declared emitter instead of a P25 site.

```bash
# Declare what to locate. A known position is optional and used only to score the result.
dmr-surveyor geo emitter add tx1 --frequency-mhz 164.537500
dmr-surveyor geo emitter add ref1 --frequency-mhz 162.525000 \
  --truth-lat 32.0812 --truth-lon 34.7804 --truth-source "published site list"
dmr-surveyor geo emitter add bursty --frequency-mhz 165.625000 --emission intermittent

# After `survey run` stops (or live drive bins) are in the database:
dmr-surveyor geo emitter solve --output-root runs/emitters
```

An `intermittent` emitter's non-detections are kept with the reason `absence_not_evidence` and not
used: not hearing it may only mean it was off. Two declared emitters within tolerance of each other
are both `ambiguous`, never guessed.

A transmitter that sends in bursts (a beacon, a TDMA slot, a trunked site whose channels come and
go) does not have to be described beforehand. `geo emitter burst-profile` follows a channel of a
recording sample by sample and reports what it does: how long a burst lasts, how often bursts and
whole transmissions come, what share of the time it is on, and its S/N while on. With `--scan` it
asks the same of every channel step in the capture and lists the ones that were on at all, so not
even the frequency has to be known:

```bash
dmr-surveyor geo emitter burst-profile capture.wav --frequency-mhz 469.350 --scan --output profile.json
```

A live drive does the same for a Locate target declared `intermittent`: its bursts are heard even
when the averaged spectrum misses them, and its level is the level while it is on, whatever the
pattern. Nothing is decoded. See
[`docs/phase8-burst-emitter-feasibility.md`](docs/phase8-burst-emitter-feasibility.md), section 10.

One place that transmits on several frequencies in turn, such as a trunked site's repeaters, is
declared as one emitter with further frequencies. A measurement of it is heard when any of them
is, says which, and a silence counts only where all of them were looked at:

```bash
dmr-surveyor geo emitter frequencies site_a --also-mhz 469.3625 --also-mhz 469.500
dmr-surveyor geo emitter frequencies site_a            # show them
dmr-surveyor geo emitter frequencies site_a --clear    # one frequency again
```

The detector is still given only a window to look at; the list changes which observations are
read as this emitter. On the Locate page the same list is "תדרים נוספים של אותו אתר" in the
target's settings, and the drive then follows every one of them (section 11 of the same document).

Stops closer together than `--shadowing-correlation-m` (default 500 m) share their shadow fading
and are counted as less than one independent measurement each. Without this, dense drive data gave
90 % regions that held the transmitter only 30–50 % of the time in simulation.

`geo calibrate` measures whether the reported regions are honest, by simulation with the production
solver:

```bash
dmr-surveyor geo calibrate --trials 40 --layout drive_loop --stops 30 \
  --drive-spacing-m 300 --reference-level-db 45 --correlation-m 600
```

It reports how often the 50 % / 90 % regions contain the true transmitter (`consistent`,
`overconfident` or `conservative`), the mode error and the region size. A 90 % region that contains
the truth well under 90 % of the time is overconfident; that is the failure every later accuracy
change must not introduce. See
[`docs/phase8-fixed-emitter-geolocation.md`](docs/phase8-fixed-emitter-geolocation.md).


## Projects and campaigns

A **project** is one subject studied with one analyzer, held in one SQLite database — "P25 sites in central Israel". A **campaign** is one collection round inside it — "day 1, coastal road". Two manifests declare them, and the project's database carries a claim saying which project it belongs to.

```
config/projects/<name>/project.yaml        # id, analyzer, database, defaults
config/projects/<name>/campaigns/<id>.yaml # one collection round
```

`config/projects/example/` is a worked example; copy the directory and edit it.

```bash
# Take on the existing, already-validated database. Reports and stops.
dmr-surveyor project init --adopt \
  --project-id p25_central_il --label "P25 central Israel" \
  --database runs/inventory/dmr_inventory.sqlite3 \
  --manifest config/projects/p25/project.yaml
# ... then, once the report reads right:
dmr-surveyor project init --adopt ... --write

dmr-surveyor project show --project p25
dmr-surveyor web serve --project p25 --campaign 2026-09_day1 --host 0.0.0.0
```

Both `--adopt` and `--create` report and stop by default; only `--write` changes anything.

Adoption never moves or rewrites a row: it assigns the whole database, every historical run included, to the project. It assigns no run to a campaign — `campaign_id` stays `NULL` on existing rows, and there is no backfill. It also refuses to claim a file just because it is valid SQLite: before anything is written, through a connection that cannot write, it runs SQLite's own integrity check and looks for the Phase 5 table and column signature. A foreign or corrupt file is refused and left byte-for-byte as it was found.

Why this exists: opening a path in this codebase does not read a database, it **makes** one. A mistyped `--database` returns a fresh, fully schema'd, empty database rather than an error, and an existing empty file is silently schema'd the same way. Once a database is claimed, a command run with `--project` must open that path, it must already exist, and it must already carry that project's claim for that project's analyzer — checked by reading the file's first sixteen bytes rather than by connecting, so a wrong path creates no file and no directory. `web serve --project` therefore fails at startup, with a message, instead of on the first page load after somebody has driven somewhere.

Precedence is explicit flag, then campaign manifest, then project manifest, then the CLI's own default. A contradicting explicit `--band` is refused naming both origins, because levels recorded under different bands are not comparable; `--output` and the rest simply win. Bands are compared by resolved content rather than by spelling, so a name and a path to the same profile agree.

Without `--project` nothing binds, nothing is opened at startup, and every existing invocation behaves exactly as it did — including today's create-on-open behaviour, which is left alone rather than changed underneath commands that depend on it.

A campaign is an analysis boundary, not only a tag: `--campaign` on the `geo` commands and the digest computes every derived value -- reference gain, noise floor, common-mode, solutions, plan, exports -- from that round's runs alone, and never sweeps in a run recorded before campaigns existed.

In the field app the campaign says *where new evidence is written*, and a separate **view scope** says *what is on screen*. The status bar names both; a selector switches between the current campaign, `Legacy / unassigned` (the rounds recorded before campaigns existed), one other campaign, and an `All campaigns` overview grouped by round. Only the current campaign is writable -- recording, solving and editing stops are refused from a historical view, with a message naming where new work actually goes -- and the choice is never remembered, so a reload is back on the campaign being recorded. Nothing is moved, relabelled or backfilled; a view is a question asked of `campaign_id`, never an edit to it.

Legacy brings back the transmitter work, not just the run list: modes, credible regions, site verdicts and the plan the historical analysis produced, each marked `Historical whole-database analysis` because a conclusion stored without a campaign was computed from every round in the file at the time. `All campaigns` lists every round that solved a site separately and labelled, and offers no next-stop plan, since a plan only means anything inside one round.

A campaign is **open** until it is closed. `status: open | closed` in the
campaign manifest is the round's own lifecycle, and an absent key means open,
so nothing declared before it existed changes. Closed refuses new capture,
drive, hold and stop edits -- `web serve` fails at startup before the SDR is
opened, and `survey capture --project` / `live stop --project` fail before the
radio is probed -- while taking nothing away from reading: the round still
lists, still browses, and every analysis command still reads it. It is not
called `active`, because which campaign a *deployment* records into is a
different question, answered by `FIELD_CAMPAIGN` on that machine.

On a Pi, `fieldctl campaign list | current | new | use | close` manages that.
`current` names the effective project and campaign, which of the two
environment files each came from, and what the running service says it is
recording into. `use` switches safely: a lock, a refusal while any job is
unfinished, a stop before the config changes, a rewrite of only
`FIELD_PROJECT` and `FIELD_CAMPAIGN` in `field.env.local`, a restart, a
verification through the API, and a full rollback if any of it fails. Every
changing command reports first and needs `--write`. See
[`docs/OPERATIONS.md`](docs/OPERATIONS.md).

`config/hardware/*.yaml` declares the receiver a round is run with; a campaign names one under `defaults.hardware`, and `--hardware` names one directly on `survey run` / `survey capture`. It outranks the site profile for gain, because gain belongs to the radio rather than to the place -- but it is still a declaration, and only the radio's own read-back is ever recorded as `applied`. Beside that
declaration, a run records what the device itself answered when it was opened
-- its serial and its label -- in `hardware_json.identity`, which holds
observations and nothing else, so a campaign can say which radio recorded
which stop rather than only which one was meant to.

See [`docs/projects-and-campaigns.md`](docs/projects-and-campaigns.md) for the manifest reference, the adoption order of operations, the campaign-scoping rules, the hardware profile and the full precedence tables.

## Result packaging

Generated runs, reports, metadata and the persistent SQLite database can be archived without including raw IQ files:

```bash
python3 scripts/package_results.py \
  --output decoded_results.zip \
  runs/targeted/my_run \
  runs/inventory/dmr_inventory.sqlite3 \
  config/my_capture.yaml
```

## Tests

```bash
pytest -q
ruff check .
```

The suite covers metadata parsing, spectrum processing, candidate detection, streamed DSP, 10m/5m/500k/250k/62k5 profiles, off-center frequency mixing, peak-safe WAV output, DSD-FME quality parsing, polarity selection, active slots, event parsing, session semantics, capture metadata migration, standalone-log import, idempotent SQLite import and cross-run aggregation, plus Phase 6A band/site profiles, segmented discovery, occupancy vs. persistence, usable-passband measurement, idempotent survey import with capture-time-based history, and protocol-agnostic run comparison, plus Phase 7 reference-snapshot parsing and idempotent import, the measurement attribution and usability ladder, projection/geometry, the grid posterior and its refusal statuses, credible-region contours including annuli and separated modes, the geolocation CLI, and the field web app's routing, authorisation and job lifecycle — all against synthetic fixtures generated at test time, no real IQ data is committed. An optional real-recording integration test is documented in [`docs/phase6a-survey.md`](docs/phase6a-survey.md).

## Passive scope

The project performs receive-side offline analysis only. It contains no transmit, injection, impersonation, authentication bypass, brute-force or decryption capability.
