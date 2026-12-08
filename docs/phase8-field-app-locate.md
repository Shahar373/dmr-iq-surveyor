# Phase 8 field app: "Locate" (design)

Status: **approved 2026-11-12. PRs 1–3 implemented (server and page); PR 4 (field procedure) to follow.**
Mockup: [`mockups/field-app-locate.html`](mockups/field-app-locate.html), also published at
<https://claude.ai/artifact/7yU3JPrZwgGRu1M1Mi5oBX> (private to the owner). Open it in a phone
browser; every screen in section 3 can be clicked through.

This document is the design for the field app's Phase 8 workflow. It sits beside
[`phase8-fixed-emitter-geolocation.md`](phase8-fixed-emitter-geolocation.md), which stays
authoritative for the estimator. The UI work was explicitly requested by the owner on
2026-11-11. That request is what `CLAUDE.md` means by "the milestone that calls for it".

## 1. Goal

**Type a frequency, press Start, drive.** Everything else is optional and sits behind
*Advanced*. Today the field app is built around P25 sites. Locating one carrier means
importing a placeholder P25 row, tuning by hand, calibrating, driving, and then solving from
the command line (`FIELD-DRIVE-USB-GPS-AND-GAIN.md`). The new screen does the same work in
one flow and solves the Phase 8 way (`geo emitter solve`).

### Decisions made with the owner (2026-11-11)

| question | decision |
|---|---|
| language | Hebrew, right-to-left. Units and identifiers (MHz, dB, SNR) stay Latin |
| tuning | automatic from the target frequency, with an override under Advanced |
| targets per drive | one for now, with a structure that allows several later |
| existing features (IQ stops, P25 Sites/Stops, KML/GPX) | kept, one tap away under *Advanced* |
| gain calibration | automatic on the first Start of a new target, then fixed |
| region while driving | **only on request** (a button), never automatic |
| campaigns | one campaign per target frequency, continued across days; "start over" opens a new one |
| "where to drive next" | yes, simple: highlighted areas plus one spoken sentence, refreshed with the region |
| screen | phone or tablet, portrait or landscape: one responsive layout |
| stationary 60 s measurement | a button on the drive screen |
| known position (validation) | yes, under Advanced; hidden while driving, scored at the end |
| process | this document and a mockup first, then small PRs |

## 2. Principles this design keeps

- **The web app stays a thin layer over the spine.** Every server action calls something that
  already exists or is added to `geo/`, `live/` or `survey/` with its own tests:
  `upsert_emitter`, `run_gain_calibration`, `LiveSession`, `solve_emitters`, `plan_next_stops`.
  No estimator logic lives in `web/`.
- **Discovery before reference.** The target frequency chooses *where the receiver is tuned*,
  which any capture has to choose. It does not change what the detector looks for. The
  detector scans the whole generated window (section 4.3) with the same thresholds as every
  narrowband profile. The target is matched to observations afterwards, by
  `materialise_emitter_measurements`, exactly as from the command line.
- **A region is a search area, not a coordinate.** The result screen never shows a single pin
  as "the transmitter". The most likely cell is drawn as a small dot *inside* the region and
  labelled as such.
- **Backward compatibility.** No CLI command, table or label changes. The current app moves
  to `/classic` unchanged and is what *Advanced* opens. Schema changes are additive only.

## 3. Screens

Hebrew strings are the proposed copy; the mockup shows them in place.

### 3.1 Home: "מה מאתרים?" (what are we locating?)

- One large numeric field, `MHz`, e.g. `469.350`. The keyboard is numeric on a phone.
- Under it, the **recent targets** as chips: frequency, label, number of drives, region size
  if solved. A tap fills the field and resumes that target's campaign.
- One primary button: **התחל** (Start).
- Status row: SDR ✓/✗, GPS (USB GPS / phone / none), disk. A red item disables Start and
  says why in one line ("אין GPS: חבר את ה-USB GPS או שתף מיקום מהטלפון").
- Menu (☰): *Advanced*, *Settings*, *Classic app*.

Start does, in order: declare the emitter if new (4.1), choose the tuning (4.2), select or
open the target's campaign (4.4), calibrate gain if this campaign has none yet (3.2), and
start the drive (3.3).

### 3.2 Calibration: "עמוד במקום, דקה אחת" (stay still, one minute)

Shown only on the first Start of a target, or after "start over". A progress ring, a voice
prompt in Hebrew, a Cancel button. At the end: "ההגבר נקבע. אפשר לנסוע." and the drive starts
by itself. If the target was not heard while parked, the screen says so and offers *Drive
anyway* (noise-floor choice) or *Move and retry*. This is the same decision the backend makes
today, now put to the operator.

### 3.3 Drive

The map fills the screen and follows the car. Over it, a compact HUD with three numbers that
can be read at a glance:

| cell | content |
|---|---|
| last measurement | **נשמע · 14 dB** (green) / **לא נשמע** (grey), from the target only |
| measurements | count of bins this drive, and total in the campaign |
| GPS | USB GPS / phone / **lost** (red) |

The map shows the drive bins coloured by the target's level, grey where it was looked for
and not heard, and the road already covered.

Three buttons, large, bottom of the screen (on the side in landscape):

- **עצור** (Stop): ends the drive. Every bin is already stored.
- **מדוד כאן 60 ש׳** (measure here 60 s): the existing hold. It pulses when the last bin
  had the target just under the detection gate ("שווה לעצור כאן").
- **עדכן תוצאה** (update result): solve now (3.4). Disabled while a solve runs. The previous
  region stays visible, marked with its age ("לפני 6 דק׳").

Voice, in Hebrew, off with one toggle: drive started, GPS lost/back, every 5th bin, target
heard after a silence or lost after hearing it ("נשמע שוב", "אבד"), worth a stop, solve done.

### 3.4 Result (on request, and at Stop)

- The 50 % and 90 % regions, with the most likely cell as a small dot.
- One status line in words, from the solver's own status:
  - `ok` → "אזור חיפוש: 3.2 קמ״ר"
  - `unbounded_region` → "האזור פתוח לכיוון ... ; כדאי לנסוע גם מעבר לו"
  - `weak_geometry` → "נשמע מכיוון אחד בלבד"
  - `insufficient_evidence` → "עוד אין מספיק מדידות"
- **Where to go next**: up to three highlighted areas and one spoken sentence that names a
  compass direction relative to the region ("כדאי למדוד גם מצפון-מזרח לאזור").
- **Suspect measurements**, if any: marked on the map with "כדאי למדוד שוב כאן".
- With a known position on record: the error and whether it is inside the 90 % region.
- Actions: *continue driving*, *share* (GeoJSON / KML file), *start over* (new campaign,
  new calibration).

### 3.5 Advanced (per target, collapsed by default)

Label; emission (continuous / intermittent, with the one-line consequence); **channel
bandwidth** (12.5 / 25 / 50 kHz, default 12.5; section 4.8); tolerance;
centre frequency and sample rate (auto values shown, editable before the first measurement
of a campaign only); gain (read-only after calibration); shadowing correlation (500 m,
"1000 בשטח פתוח"); known position for validation (lat/lon or tap on map, and its source).

## 4. What the server needs

Each item names the existing function it composes. New endpoints sit beside the old ones;
none of the old ones changes.

### 4.1 Target

`POST /api/locate/target {frequency_mhz, label?, emission?, tolerance_hz?, truth?}` →
`upsert_emitter`. Key derived from the frequency, `f469_350000`, so the same frequency always
resumes the same target. `GET /api/locate/targets` lists them with their last solution
(`latest_emitter_solutions`).

### 4.2 Automatic tuning

Rule, unless overridden: sample rate 2 MS/s; centre = target − 100 kHz rounded to 1 kHz. This
is the same offset as `uhf_469_narrow`: it keeps the target off the DC spike and well inside
the inner 80 % that is measured. The chosen values are stored with the target (4.4) and shown
under Advanced.

### 4.3 Generated band profile

A profile for the window target ± 250 kHz with the detection, segmentation and comparison
values of `uhf_469_narrow.yaml` (themselves those of `central_800_narrow`). It is written once
to `<output>/bands/target_<key>.yaml` and passed to `resolve_band_profile` by path, so every
run names a profile that still exists and can be re-read. It is not written to `config/bands/`.

### 4.4 Campaign per target, and the gain that belongs to it

Today the write campaign is fixed for the life of the process (`FieldSettings.campaign_id`),
on purpose. The new flow switches it when the operator picks a target, so this is the most
safety-relevant change here. Rules:

- The switch happens only when no job is running, under the same device-transition lock
  that a capture start takes. It can never land between two bins.
- Campaign id `loc-<key>[-n]`. "Start over" increments `n`.
- **Additive table `locate_targets`** (`emitter_key`, `campaign_id`, `center_frequency_hz`,
  `sample_rate_hz`, `band_profile_path`, `if_gain_reduction_db`, `lna_state`,
  `calibrated_at_utc`, `calibration_path`). A restart resumes a target at its own gain, so a
  campaign stays at one gain across days without copying lines into a site profile.
- **A deployment bound to a project (`FIELD_PROJECT`) is supported.** The field Pi is one
  (`fieldctl status`, 2026-11-12). The service cannot write a campaign manifest there:
  `/etc` is read-only to it (`ProtectSystem=full`). It does not need one, because
  `locate_targets` pins what a manifest would (tuning, band profile, gain, bandwidth). The
  database binding is untouched. `/api/state` names the target in `scope.locate_target`,
  and `fieldctl campaign current` explains the switch ("locating ...; a restart returns it
  to ...") instead of reporting a missed restart. `fieldctl campaign use` says the same if
  it meets one. A Locate campaign cannot be closed with `fieldctl campaign close`, since it
  has no manifest. (PR 1 refused this case; that was reversed once the field Pi turned out
  to be bound.)
- A restart comes up on its startup campaign (`FIELD_CAMPAIGN`), not on the last target.
  Choosing the frequency again resumes that target's campaign, tuning and gain.
- `FIELD_CAMPAIGN`, `/classic` and the CLI keep their current meaning. A service started with
  `FIELD_CAMPAIGN` opens on that campaign until a target is picked.

### 4.5 Calibration

`start_gain_calibration` already accepts `target_frequencies_hz`; the new flow passes
`[target]`. The P25 placeholder import is no longer needed. The result is written to
`locate_targets`, and calibration still refuses a campaign that already has measurements.

### 4.6 The drive

`start_live` with the target's tuning, profile and gain, and with
`spread_windows_over_bin = true`, the setting Stage 3.3 recommends for field drives. The
default for `/classic` and the CLI is unchanged. The HUD's "heard / not heard, dB" comes from
matching the closed bin's observations to the target within its tolerance. The pull-over hint
uses the same `near_threshold` list as today, matched to the target instead of the registry.

### 4.7 Solve and plan, on request

`POST /api/locate/solve` → a job running `solve_emitters(emitter_keys=[key],
scope=campaign, output_root=…)` with the emitter defaults (excess SNR, L = 500 m). It returns
the regions as GeoJSON.

The plan needs a small additive change in `geo/emitters.py`. Today `solve_emitters` discards
the posterior surface (`row, _ = _solve_emitter(...)`). It gains `plan=False`; when true, the
surface is passed to `build_target` / `plan_next_stops`, exactly as `geo/pipeline._plan` does
for sites, including its refusal to plan from an under-determined fit. Default off, so
`geo emitter solve` output is unchanged. A test pins that.

## 5. Front end

- New page at **`/locate`** (`web/static/locate.html`, `locate.js`, `locate.css`): Hebrew,
  `dir="rtl"`, CSS logical properties. Leaflet and the tile proxy are reused unchanged.
  The classic app **stays at `/`**: an existing test pins it there, and existing bookmarks
  keep working. It gained one "איכון" link to `/locate`; *Advanced* on the new page links
  back to `/`. `fieldctl url --locate` prints the bookmark with the token.
- One layout: in portrait, the map is on top with a bottom sheet; in landscape or on a tablet,
  the panel is on the right and the map on the left. Buttons are at least 56 px, and drive
  controls are reachable with one thumb.
- Voice uses `speechSynthesis` with a `he-IL` voice when the device has one. Without one,
  short tones mark events, and the screen says Hebrew voice is unavailable on this device.
- Screen kept awake with the Wake Lock API while driving. It needs HTTPS, which drive mode
  already requires.

## 6. Delivery plan

Each PR keeps every existing test passing unmodified, and `ruff` stays clean.

1. **Server: targets, tuning, campaign switch, stored gain** (4.1–4.5), with tests for the
   switch rules and for a restart resuming a target at its gain.
2. **Drive and result: the target's drive defaults and HUD, the solve endpoint, a plan
   for emitters, and the channel bandwidth** (4.6–4.8), with tests that `plan=False` is
   unchanged.
3. **Front end: the new page** (section 3), with `/classic` unchanged.
4. **Field procedure**: `FIELD-DRIVE-USB-GPS-AND-GAIN.md` rewritten around the new screen; the
   command-line route kept as the fallback.

The first drive after PR 3 should be a validation drive against a transmitter with a known
position (3.5), as Phase 8 §4.3 asks.

### 4.8 Channel bandwidth (added 2026-11-12, owner's request)

A target is declared with a channel bandwidth of 12.5, 25 or 50 kHz, default 12.5. It is
fixed per campaign, like the gain and tuning: levels integrated over two widths are not
comparable. Changing it is accepted only while the campaign holds no runs; "start over"
opens a campaign with another.

The generated profile scales its width-like values (scan step, integration width, the
equivalent and 90 % width limits, merge tolerance, comparison tolerance, rasters) by the
bandwidth over 12.5 kHz and leaves every SNR gate unchanged. At 12.5 kHz it is exactly the
`uhf_469_narrow` profile. The emitter's match tolerance defaults to half the bandwidth.

Why it is needed, measured on synthetic carriers through the real survey pipeline at
469.35 MHz:

| signal width | 12.5 kHz profile | its own profile |
|---|---|---|
| 8 kHz | one observation at the centre | (same profile) |
| 16–20 kHz | one observation at the centre | one, at the centre |
| 32–40 kHz | **split in two, 14 kHz either side: read as *not heard*** | one, at the centre |

A wide carrier under the narrow profile becomes a non-detection beside the transmitter,
which for a continuous emitter is false evidence pulling the region away from it. A test
pins both rows of the last line. The SNR read through a wider profile is lower (the same
power against more noise bandwidth), which is why the bandwidth cannot change inside a
campaign.

## 7. Implemented in PR 1

`geo/locate.py` holds the rules and the `locate_targets` table; `web/service.py` composes it
(`select_locate_target`, `locate_targets`, and two hooks in the gain calibration);
`web/server.py` adds `GET /api/locate/targets` and `POST /api/locate/target`. Tests:
`tests/test_geo_locate.py`, `tests/test_web_locate.py`.

Choices made while building it:

- **An emitter already declared at the frequency is reused**, under its own key (`cc469`
  declared from the CLI becomes campaign `loc-cc469`). A declared emitter *within tolerance*
  but not at the frequency is refused by name. Declaring a second one beside it would make
  every observation between them `ambiguous`, and neither could ever be solved.
- **The gain is stored when the campaign opens**, as the gain in force then
  (`gain_source = in_force_at_creation`), and replaced by a calibration while the campaign
  has no runs. A campaign driven without calibrating therefore still resumes at the gain it
  was measured with.
- **The tuning of a campaign that holds runs cannot change**; "start over" opens the next
  campaign for that.
- **The generated band profile is written once** to `<output>/bands/target_<key>.yaml` and
  never rewritten, because runs name it. Its thresholds are pinned equal to
  `uhf_469_narrow.yaml` by a test.
- Choosing a target clears the in-memory drive drawing (bins, last solve). The database
  keeps everything.

`POST /api/locate/target` takes `frequency_mhz` and optionally `label`, `emission`,
`tolerance_hz`, `truth` (`{latitude, longitude, source}`, or `{}` to clear),
`center_frequency_hz`, `sample_rate_hz` and `start_over`. It answers 400 with the reason
when the target cannot be prepared, and 409 while a job runs or from a read-only view.

## 7a. Implemented in PR 2

- **Drive (4.6).** With a target chosen, a drive spreads its windows over each bin's span
  unless the request says otherwise; other drives keep the configured default. Each bin
  reports whether the target was heard and at what level (`_target_in_bin`: the same
  nearest-within-tolerance match the emitter measurements make, on excess S/N), and
  `/api/live` carries a `target` block with heard / not-heard counts and the last bin. The
  pull-over hint names the target like a registry control channel. A Locate drive ends
  without the Phase 7 site solve. The live session's bin callback gained an additive
  `levels` list (centre, `snr_db`, `excess_snr_db` per observation) for this.
- **Solve and plan (4.7).** `POST /api/locate/solve` runs `solve_emitters` for the active
  target and its campaign on the field grid with L = 500 m and `plan=True`: during a drive
  on a side thread, otherwise as a job. `GET /api/locate/result` returns the solution, its
  regions (GeoJSON), the plan's top stops with their bearing and distance from the most
  likely cell, and the plan as GeoJSON. After a restart it falls back to the stored
  solution, without a plan. `solve_emitters(plan=False)` is unchanged; a test pins that the
  plan changes no solution.
- **Channel bandwidth (4.8).**

## 7b. Implemented in PR 3

The page at `/locate` follows section 3 and the mockup. What it does, screen by screen:

- **Home.** The frequency field, recent targets as chips (frequency, label, measurements,
  region size), status pills for the receiver, the GPS (USB on the Pi, or the phone) and the
  disk. Start chooses the target (`POST /api/locate/target`), then calibrates if the
  target's campaign has not been calibrated, then starts the drive.
- **Calibration.** Progress from the job; on success the drive starts by itself. If the
  target was not heard while parked, the screen says so and offers *drive anyway* or
  *calibrate again*, the decision the backend used to make silently.
- **Drive.** HUD: heard / not heard and the level for the last bin, heard in *n* of *m*, and
  the GPS source and age. Bins are coloured by the target's level, grey where it was not
  heard. Hold 60 s (pulsing when the pull-over hint fires), *update result*, Stop. Speech
  in Hebrew when the phone has a Hebrew voice: GPS lost / back, every fifth bin, heard
  again / lost, worth a stop, result updated.
- **Result.** Solved automatically when a drive stops, and on request. Status in words,
  the 50 % / 90 % regions, the most likely cell labelled as *not* a transmitter position,
  up to three "measure here" markers and one sentence naming the compass direction, any
  suspect measurements, and the known-position check when one is on record.
- **Target settings.** Label, emission, channel bandwidth, tuning (locked once the campaign
  holds runs), the gain (read-only), the known position, and *start over*. Before a
  frequency's first Start, the same screen stores settings for it.
- A drive or a calibration running on the Pi is rejoined after a reload. The map loads
  alongside the rest and never changes the screen; without Leaflet the page still works
  and says the map is missing.

Tested end to end in a headless browser against a server with a simulated receiver, USB
GPS and a car on a loop around a simulated transmitter: home → calibration → drive →
update result during the drive → stop → result, in portrait and landscape.

## 8. Open points

- **Hebrew TTS on the phone in use.** Android's Google TTS has Hebrew; it is checked on the
  actual device before PR 3.
- **Several targets in one tuning** (later). The table and endpoints take one key per call,
  and the HUD has room for a small list. Nothing in PRs 1–3 assumes one target per process
  beyond the active one.
- **Intermittent targets** ~~are supported through Advanced only~~ are chosen on the home screen
  since the usability pass (section 9). The HUD's "not heard" for them says "לא שודר או לא
  נשמע", since absence is not evidence for them. What a bursty transmitter does to the
  measurement and to the region is measured in
  [`phase8-burst-emitter-feasibility.md`](phase8-burst-emitter-feasibility.md).

## 9. Usability pass (2026-12-07, owner's request)

The owner asked for the page to be more convenient to use. The page was walked end to end in a
phone-sized browser (390 x 844, and landscape) against a simulated receiver, GPS and car
(`scripts/dev_locate_sim.py`, below), and what got in the way was fixed. Everything is in
`web/static/locate.{html,js,css}`: no endpoint, table or CLI changed, and the page still only
composes the existing `/api/...` calls.

| what got in the way | what the page does now |
|---|---|
| Menu → target settings → back → back went round in a circle between the two | the menu and the settings are overlays on a stack over the flow screen; each *back* closes one, and so does the phone's Back button (`history.pushState` per overlay) |
| the HUD's "last measurement" was cut off on a 390 px phone ("נשמע · 15…") | the value is short (`15 dB`, "לא נשמע", "שקט", "ממתין…") and the qualifier moved to the label under it |
| the map jumped back to the car every two seconds, so the region could not be looked at while driving | dragging the map stops the follow; a "חזרה לרכב" button brings it back |
| *continuous / intermittent* sat three taps away, though it changes what a silent place means | a two-way switch on the home screen, with one sentence on what each choice does; Advanced keeps it too |
| a missing receiver or GPS was reported only after Start had been pressed | the reason is written above Start, which waits for it (no receiver; no GPS and no https for the phone's), and it clears by itself |
| a known target could only be looked at by driving again | Start reads "המשך נסיעה" for it, and "הצג תוצאה" opens its last result without a drive |
| nothing showed that the phone had lost the Pi | after two failed polls: a notice, a dimmed HUD and one spoken sentence. The drive itself runs on the Pi and is not affected |
| a region on the map had no age | "אזור מחישוב לפני N דק׳" on the map and on the result |
| the suggested next stop was a dot on the map | "נווט לנקודת המדידה המוצעת" opens it in the phone's navigation app (`geo:` on Android, a maps URL elsewhere). It is the suggested *measurement point*, never the posterior mode |
| an intermittent target got the 60 s hold and the continuous target's wording | a hold of 1 / 3 / 5 minutes (3 by default), a note on why stopping matters, "שקט" in the HUD, and calibration and result messages that do not ask for places where it was *not* heard |
| the hold countdown read "ש׳ 55" | only the digits are left-to-right |

Not done, deliberately: sharing or exporting a result from this page (the classic app exports
KML/GPX), and a confirmation before *Stop* (a stopped drive is resumed with one tap).

## 10. Second pass: what the owner said gets in the way (2026-12-07)

After the first pass the owner was asked how the page is used and what bothers. The answers: the
page is used **alone, while driving, with the phone on a mount**; the target transmits in dense
trains of 30 ms bursts (30 on / 30 off) that come **every few minutes**
([`phase8-burst-emitter-feasibility.md`](phase8-burst-emitter-feasibility.md), section 1.1); and
four things get in the way. Each is answered below. As before, everything is in
`web/static/locate.{html,js,css}`; no endpoint, table or CLI changed.

| the owner said | what the page does now |
|---|---|
| **Calibration: "not clear what happened and what to do"** | every outcome is one bold sentence on what happened and one on what to do, with the gain that is in force, and the usual next step is the filled button (retry for a failure, "המשך לנסיעה" otherwise). The Pi's own text stays below in small print. A failure that names the receiver says to check its USB cable |
| **Calibration: "the transmitter is not on the air during the calibration"** | for an `intermittent` target a calibration from the noise floor is the *expected* outcome, not a question: the page says the gain was set, speaks it and goes on to the drive by itself. Only a `continuous` target that was not heard still asks (retry here, or drive on). The calibration hint says so before it starts |
| **During the drive: a measure of "how much is still missing"** | three cells on the drive and result screens, each grey / amber / green: places where the target was heard ("6 of ~10"), how far around the region they spread (under 90° "one side only", 90–180° partial, more is done), and the region (none / open "2,455+ km²" / closed). Under them one sentence, "מה חסר:", names the single most useful next thing. The numbers come from the last solve; places heard since are counted live and the page says "N more since the calculation — press update" (the region itself is still computed only on request) |
| **The result: "not clear how to read it"** | a legend under the map (90 % search region, 50 %, most likely cell, heard, not heard), the plan worded as "לאן עכשיו", and a folded "איך לקרוא את התוצאה": the transmitter is somewhere in the region, not at a point; what open and closed mean; what this target's emission type does to the region. One sentence of it is spoken when a result arrives |
| **The result: "the region is too large"** | the page cannot make it smaller, and says what would: the "מה חסר" sentence (a new direction before more places on the same side), and, after a second solve, by how much the last drive changed the area. The size itself is a limit of the method: section "limits" below |
| **Faults: GPS with no reception or poor accuracy** | home: a missing position blocks Start with its cause (USB GPS not found / not opening / searching, with the satellite count); a poor one (under 5 satellites or HDOP over 4) only warns, since a position error of up to 250 m does not change a region (Stage 3.2). Drive: a notice counting the seconds without a position, that measurements without one are not kept, the cause, a button to use the phone's GPS (https only) and a spoken reminder once a minute; the HUD says "דיוק נמוך" |
| **Faults: the receiver is not found or hangs** | home: the reason above Start and a "בדוק שוב את המקלט" button (`POST /api/device/rescan`), instead of waiting for the registry's backoff. A drive that ends by itself says why (the receiver, the GPS, or the Pi's own error text for anything else), that the measurements were kept and what to do, in a notice on the result screen and in speech, and asks the registry to rescan |

Also, since the page is used hands-free: a finished hold now says what it found ("כאן נשמע, 10
דציבל" / "כאן היה שקט"), the chosen hold length is remembered between drives, and the note on why
to stop goes away after the first hold.

**The meter's thresholds are rules of thumb, not a solver output.** "About ten places" comes from
the calibration scenarios (regions stop shrinking quickly past roughly ten detections that
surround the emitter); 90° is the solver's own `min_azimuth_span_deg`. The meter never says the
transmitter was found, and a green third cell means only that the region closed.

**Limits, stated to the owner as they are.**

- *The region is large because of the method, not the page.* A level-only fix under ~6 dB of
  shadowing leaves a 90 % region of tens of km² or more, and an `intermittent` target's region
  stays open because its silences are ignored. What would shrink it is estimator work: absences
  that count in proportion to the hold (stage B3 of the burst study) and bearings (Stage 5).
- *A receiver that stops delivering samples without the drive failing cannot be seen by the
  page.* `/api/live` reports the drive's counters only when it ends. Showing "no window for N
  seconds" needs one additive field there; it was not added in this pass, which kept to the
  static files.
- *Not chosen by the owner, so not done:* a hold that starts by itself, spoken guidance to the
  next point, a result that updates by itself.

## 11. A target declared intermittent is followed for bursts (2026-12-07)

The owner's target is a trunked site's downlink that transmits in bursts whose pattern is not
known, and asked for enough to start without knowing it. So the drive now measures the pattern
instead of being told it ([`phase8-burst-emitter-feasibility.md`](phase8-burst-emitter-feasibility.md),
section 10). For a target declared **intermittent**, and for no other:

- `FieldService.live_settings` sets `LiveSettings.burst_frequency_hz` / `burst_bandwidth_hz` from
  the target. The live session then follows that one channel over every sample of each window it
  analyses (`survey.burst`), beside the spectrum it always took.
- Each bin and hold carries the result in its run's `settings_json["burst"]` and in the bin
  report: whether the channel was on, its level while on, and the pattern (burst length, burst
  period, transmission length and interval, share of the time on the air).
- `geo.emitters.build_emitter_run_measurements` reads it for an emitter declared intermittent:
  such a measurement is *heard* when the followed channel was on, even if the averaged spectrum
  found nothing (`heard_by_envelope_only`), and its level is the level while on
  (`level_while_on`). A run without the key, and every continuous emitter, is derived exactly as
  before.
- `/api/live` → `target.last_bin` says the same thing the measurement will (`_target_in_bin`),
  and adds `burst` with the pattern. Additive: nothing that read the payload before reads it.

On the page: under the meter, "הדפוס שנמדד: bursts של 121 מ״ש · שידור כל 1.9 ש׳ · באוויר 5.4%
מהזמן", from the last place the target was heard; after a hold, the spoken result adds how long
the target was on the air ("שידר 11 שניות מתוך 60"); and "worth stopping here" is no longer said
of a bin that already heard the target.

Three things to know in the field:

- **Start a new campaign for a target that already has drive bins** ("התחל מחדש" in the target's
  settings). Earlier bins of an intermittent target hold window-averaged levels, which read low
  by an amount that depended on the pattern; the new ones do not.
- **The Pi's CPU is not measured.** On a desktop core the followed channel costs about 6–8 ms per
  second of IQ. The drive reports what it spent in `stats.burst_seconds_spent` over
  `stats.burst_windows`; if that approaches a second per window the stream will fall behind.
- **Silences still do not count.** An intermittent target's region stays open as before (stage B3
  of the study). What changed is that the target is heard much more often, and at the right level.

## 12. A target on several frequencies (2026-12-07)

A trunked site is one place that transmits on several frequencies in turn. Followed on one of
them it is silent most of the time; declared on all of them it is heard whenever it is on the
air ([`phase8-burst-emitter-feasibility.md`](phase8-burst-emitter-feasibility.md), section 11).

- **Where**: "תדרים נוספים של אותו אתר (MHz)" in the target's settings, a list separated by
  commas. For a frequency not yet started the list is kept with the draft and sent when the
  target starts. `POST /api/locate/target` takes `further_frequencies_mhz` (or `_hz`): absent
  keeps what is stored, `[]` makes the target one frequency again. `GET /api/locate/targets`
  and every `active` carry `further_frequencies_hz`.
- **What the Pi does with it** (`geo.locate.prepare_target`): checks the list (a frequency
  within tolerance of another of the target's, or of another declared emitter, is refused in
  words), tunes the receiver to the middle of the set clear of the DC spike, and writes a band
  profile that covers the whole set, named `target_<key>_site<count>_<checksum>.yaml`. The
  profile still lists no frequency. A set that does not fit one capture is refused with what
  one capture reaches (1.1 MHz at 2 MS/s). A list that puts a frequency beside the tuned centre
  moves the tuning, which is free to move while the campaign holds no runs. Typing one of a
  target's further frequencies on the home screen as a new target is refused, naming the target
  it belongs to: two targets on one frequency would make both ambiguous.
- **Pinned to the campaign**: the list can change only before the campaign's first measurement,
  like tuning and bandwidth. The field is disabled afterwards and says why; "התחל מחדש" opens a
  new campaign that keeps the list unless another is given.
- **The drive** follows every frequency (`LiveSettings.burst_further_frequencies_hz`), whether
  the target is declared intermittent or continuous. The title reads "469.350 MHz +2", the last
  measurement "נשמע ב-469.3625" (and "+1" when a second frequency was heard in the same
  place), the recent-targets chip "3 תדרים". `/api/live` → `target.last_bin.heard_on_hz` lists
  the frequencies, the one the level was read from first.
- **Calibration** looks at every frequency of the set that the tuning can see.
- **Continuous or intermittent** is still the operator's declaration, and the hint under the
  switch says what it means for a site: intermittent keeps silences out; continuous counts a
  place where the site was heard on none of its frequencies, which is right when the site is
  always on the air on one of them. Measured in the study, section 11.3: that declaration is
  what closes the region.

### `scripts/dev_locate_sim.py`

Serves the real field app with the three seams the tests already use replaced by a simulation: a
receiver whose noise and carrier follow its gain, a USB GNSS, and a car on a loop around a
transmitter (log-distance path loss, optional shadowing, optional bursts with `--burst-on` /
`--burst-period`). The car moves only while a drive is running and not holding, so a walk through
the page behaves like a drive. Nothing in the package knows about it. It is how the table above
was found and checked, and it is the quickest way to try a change to the page without a Pi:

    python scripts/dev_locate_sim.py --speedup 3
    python scripts/dev_locate_sim.py --burst-on 4 --burst-period 20   # a bursty target
    # a trunked site: beacons on one of three frequencies, moving every 30 s
    python scripts/dev_locate_sim.py --burst-on 0.12 --burst-period 1.92 \
        --site-mhz 469.3625,469.5 --rest-seconds 30

Faults can be staged, which is how section 10 was checked: `--no-receiver-for SECONDS` (the
receiver appears late), `--receiver-fail-after SECONDS` (it stops answering once, mid-drive),
`--gps-outage START,LENGTH` (no fix for a while in each drive) and `--gps-poor` (4 satellites,
HDOP 6.5).
