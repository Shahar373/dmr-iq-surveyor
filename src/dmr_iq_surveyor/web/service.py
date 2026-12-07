"""Field service layer: the operations the web app exposes.

Every operation here is a thin composition of code that already exists and
is tested elsewhere -- `capture.run_capture`, `survey.run_survey`,
`geo.pipeline` -- so the web app cannot drift into a second, differently
behaved implementation of the pipeline.
"""

from __future__ import annotations

import contextlib
import json
import math
import re
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dmr_iq_surveyor import __version__
from dmr_iq_surveyor.capture.core import CaptureSettings, run_capture
from dmr_iq_surveyor.capture.device import DeviceSettings, IqDevice, SoapyIqDevice
from dmr_iq_surveyor.capture.gaincal import (
    STATUS_OK as CALIBRATION_OK,
)
from dmr_iq_surveyor.capture.gaincal import (
    CalibrationCancelled,
    CalibrationSettings,
    StepMeasurement,
    run_calibration,
)
from dmr_iq_surveyor.capture.gnss import GNSS_SOURCE_USB, GnssFix, GnssReader
from dmr_iq_surveyor.capture.probe import (
    DEFAULT_PROBE_TIMEOUT_SECONDS,
    ProbeRunner,
    SubprocessProbeRunner,
)
from dmr_iq_surveyor.geo.emitters import (
    EMITTER_SHADOWING_CORRELATION_M,
    combine_readings,
    solve_emitters,
)
from dmr_iq_surveyor.geo.export import to_gpx, to_kml
from dmr_iq_surveyor.geo.locate import (
    LocateError,
    connect_locate_database,
    describe_target,
    list_targets,
    prepare_target,
    record_target_gain,
)
from dmr_iq_surveyor.geo.measurements import MeasurementSettings
from dmr_iq_surveyor.geo.model import SolveSettings, bearing_deg, haversine_m
from dmr_iq_surveyor.geo.pipeline import (
    VALIDATION_NOTE,
    build_map_geojson,
    materialise_measurements,
    site_overview,
    solve_all_sites,
)
from dmr_iq_surveyor.geo.solver import GEOLOCATION_MATURITY
from dmr_iq_surveyor.geo.store import (
    EXCLUSION_SCOPE_NON_DETECTIONS,
    clear_run_exclusion,
    connect_geo_database,
    exclude_run,
    latest_plan,
    run_exclusion,
    solution_history,
)
from dmr_iq_surveyor.live.session import LiveSession, LiveSettings, Position
from dmr_iq_surveyor.project.manifest import (
    CAMPAIGN_DIR_NAME,
    ProjectError,
    load_campaign_manifest,
)
from dmr_iq_surveyor.reference.store import list_sites
from dmr_iq_surveyor.survey.burst import burst_for_frequency
from dmr_iq_surveyor.survey.curation import superseded_analysis
from dmr_iq_surveyor.survey.pipeline import DEFAULT_DATABASE_PATH, DriveViewSettings, run_survey
from dmr_iq_surveyor.survey.profiles import (
    HardwareProfile,
    ProfileError,
    SiteProfile,
    resolve_band_profile,
    resolve_hardware_profile,
    resolve_site_profile,
)
from dmr_iq_surveyor.survey.provenance import (
    hardware_from_capture_manifest,
    normalise_campaign_id,
)
from dmr_iq_surveyor.survey.scope import CampaignScope, stored_analysis_label
from dmr_iq_surveyor.survey.store import delete_survey_run
from dmr_iq_surveyor.web.devices import STATE_CHECKING as DEVICE_STATE_CHECKING
from dmr_iq_surveyor.web.devices import DeviceMonitor
from dmr_iq_surveyor.web.jobs import Job, JobCancelled, JobRegistry
from dmr_iq_surveyor.web.recordings import disk_status, enforce_retention, purge_recordings
from dmr_iq_surveyor.web.tiles import TileCache, proxiable
from dmr_iq_surveyor.web.viewscope import (
    CAMPAIGN_PREFIX,
    CURRENT_VIEW,
    LEGACY_VIEW,
    ReadOnlyViewError,
    ViewScope,
    parse_view_scope,
    refuse_if_read_only,
)

_SLUG = re.compile(r"[^a-z0-9]+")

# How much of a drive the status endpoint carries back. Both are for drawing,
# not for the record -- the record is in the database -- so they are bounded
# and the oldest end is dropped. A phone polling this every second should not
# be handed a growing payload for an hour.
_LIVE_TRAIL_LIMIT = 1_200
_LIVE_BIN_LIMIT = 400


class PositionStale(RuntimeError):
    """The marked position is old enough that it must be confirmed."""


# Whether what a view is showing is this round's live conclusion, or a stored
# one that a membership change has withdrawn. Named rather than left to an
# absent field, because "no plan" and "a plan that no longer applies" send an
# operator to two different buttons.
ANALYSIS_CURRENT = "current"
ANALYSIS_SUPERSEDED = "superseded"

POSITION_SOURCE_BROWSER = "browser_gps"
POSITION_SOURCE_MANUAL = "user"
POSITION_SOURCE_USB_GNSS = "usb_gnss"


def slugify(value: str, fallback: str) -> str:
    slug = _SLUG.sub("_", value.strip().lower()).strip("_")
    return slug or fallback


# Minimum wall-clock spacing between forwarded capture-progress callbacks.
# Fast enough to look live to a human, far below the per-chunk rate a
# capture actually delivers at.
_CAPTURE_PROGRESS_MIN_INTERVAL_SECONDS = 0.5


def throttle_capture_progress(
    callback: Callable[[int, int, float], None],
    *,
    min_interval_seconds: float = _CAPTURE_PROGRESS_MIN_INTERVAL_SECONDS,
) -> Callable[[int, int, float], None]:
    """Wrap a capture `on_progress` callback so it forwards at most a few
    times a second, always including the final (`frames >= target`) call.

    `run_capture()` calls its `on_progress` on every device read -- tens of
    times a second at a field sample rate -- from INSIDE the same loop that
    reads from the SDR. `Job.emit()` (the callback this wraps in practice)
    takes a lock, formats a timestamp and appends to a list; cheap once, but
    SoapySDR's own ring buffer is only tens of milliseconds deep (see
    `capture/device.py`), so that overhead, paid on every single chunk for
    the whole capture, is enough to starve the read loop into a real buffer
    overflow. Reproduced live in the field: a 90 s capture at 5 MS/s through
    this app overflowed continuously and had to be aborted, while the
    identical rate and gain through the plain CLI -- whose progress callback
    only updates a Rich progress bar, no lock or list involved -- completed
    two clean 15 s runs with zero overflows.
    """
    last_emitted = -min_interval_seconds

    def wrapped(frames: int, target: int, elapsed: float) -> None:
        nonlocal last_emitted
        if frames < target and elapsed - last_emitted < min_interval_seconds:
            return
        last_emitted = elapsed
        callback(frames, target, elapsed)

    return wrapped


@dataclass(slots=True)
class FieldSettings:
    database_path: Path = field(default_factory=lambda: DEFAULT_DATABASE_PATH)
    recordings_dir: Path = field(default_factory=lambda: Path("runs/field/recordings"))
    output_root: Path = field(default_factory=lambda: Path("runs/field"))
    profile_base_dir: Path = field(default_factory=lambda: Path("."))
    band: str = "central_800"
    site_profile: str = "home"
    # Which collection round the stops taken here belong to. Unset means
    # unassigned, which is what every stop recorded before campaigns
    # existed is, and it stays that way rather than being backfilled.
    #
    # Read it through `capture_campaign_id` below wherever the value is
    # about *writing*. The field keeps its name because it is on the wire in
    # `/api/state` and named by `--campaign`, but it is no longer also the
    # answer to "what is the operator looking at" -- that is a per-request
    # `ViewScope`, and confusing the two is what hid 51 rounds of earlier
    # work the moment a campaign was named.
    campaign_id: str | None = None
    # Which project this server was started for, when it was started with
    # one. `None` is every invocation that predates projects: nothing is
    # bound, the database is whatever `--database` named, and the app
    # behaves exactly as it did. Set, they are a record of the manifest the
    # settings above were resolved from -- reported to the client, never
    # consulted to decide anything, because the binding made in `cli_web`
    # is what actually enforces which database this process may open.
    project_id: str | None = None
    project_root: Path | None = None
    # The receiver this round is run with, by name under config/hardware/ or
    # by path. `None` is every deployment before hardware profiles existed:
    # the site profile stays the only declaration source, exactly as before.
    hardware_profile: str | None = None
    center_frequency_hz: float = 867_406_250.0
    sample_rate_hz: float = 5_000_000.0
    # 90 s at 5 MS/s is 1.68 GiB. With one recording kept that peaks at
    # 3.35 GiB, which fits the ~10 GiB a Pi in the field actually has, and
    # still yields 18 analysis segments -- enough for persistence to tell a
    # continuous control channel from a passing burst.
    duration_seconds: float = 90.0
    if_gain_reduction_db: float = 40.0
    lna_state: int = 2
    driver: str = "sdrplay"
    allow_capture: bool = True
    # Solving every site after each stop is what makes the map update in
    # the field, but a full-resolution solve over a few dozen sites takes
    # minutes on a Pi -- too long to sit through at every stop. The field
    # solve therefore runs at a coarser grid by default; `geo solve` at
    # full resolution is the end-of-day step.
    solve_after_capture: bool = True
    solve_resolution_m: float = 250.0
    solve_max_cells: int = 40_000
    # A 5 MS/s, 120 s stop writes ~2.24 GiB, so a campaign cannot keep every
    # recording on the storage a Pi has in the field. The survey has already
    # extracted everything geolocation needs into SQLite, and `live stop`
    # takes a stationary measurement without writing IQ at all -- but nothing
    # in this codebase yet captures a short IQ snippet around an interesting
    # event, so keeping zero recordings would leave nothing to replay a field
    # anomaly against. Transitional policy (stabilize/p25-geolocation-v0.10,
    # see docs/known-issues-v0.10.md): keep the most recent one. Revisit once
    # event-triggered IQ snippets exist. A failed stop still keeps its IQ
    # regardless of this setting, and every deletion is written to a ledger.
    keep_recordings: int = 1
    # Every recorded stop is also read back the way a drive bin hears it
    # (24 spread periodograms per one-second window, at the live FFT size)
    # and stored as a second, solve-excluded run beside the stop. Measured
    # reason: the detector's p95 is a percentile across frames, so a channel
    # near the gate is decided differently by 24 frames and by ~150. Keeping
    # both views is what lets the digest say how often that happens on air.
    drive_view_for_stops: bool = True
    # A capture that delivered materially less than it asked for must not
    # contribute: undetected weak signals would become non-detections, which
    # is evidence, not absence.
    min_capture_completeness: float = 0.8
    # Fraction of the recorded wall-clock span the samples actually account
    # for. Below this the gaps are wide enough that "heard nothing" might
    # mean "was not listening", and the stop's non-detections are set aside.
    #
    # 0.95 is set against what these measurements actually are. A registry
    # channel here is a P25 CONTROL channel, which transmits continuously --
    # so a site audible from a stop is audible across the whole recording,
    # not in one window that a gap might straddle. Losing a few percent of
    # the span costs a little averaging, and leaves a non-detection saying
    # exactly what it said before: nothing was there.
    #
    # A threshold appropriate to intermittent traffic would have to be far
    # tighter, since a gap really could swallow the only transmission. That
    # is a different measurement than the one this system makes.
    #
    # On what an overflow actually costs, measured rather than assumed: a
    # 90 s capture reporting 23 overflows spanned 137 s of wall clock, and a
    # 60 s capture reporting 27 spanned 153 s. That is seconds per event,
    # not the milliseconds the FIFO is deep -- because the depth is the
    # buffer, while the loss is however long the stall lasted, and the
    # driver goes on overflowing throughout it. So 0.95 admits a couple of
    # brief stalls in a 90 s capture, not the dozens a naive
    # milliseconds-per-event reading would suggest.
    #
    # Those two recordings covered under half the span they occupied. Their
    # non-detections were rightly refused, and the fix for that was to stop
    # the stalls (see throttle_capture_progress), never to widen this.
    #
    # What it is deliberately NOT is a count of overflows: a stop recorded
    # 8 km east of every other one -- the geometry the campaign most needed
    # -- was discarded over a single overflow, because one event and
    # twenty-seven events were treated identically.
    min_time_coverage: float = 0.95
    # Beyond this, the marked position is presumed stale and the operator has
    # to confirm it before a stop is recorded against it.
    position_stale_after_seconds: float = 1_200.0
    # -- live (moving) survey ---------------------------------------------
    # A drive never writes IQ. Each spatial bin becomes an ordinary survey
    # run of about 8 KiB, measured, so a whole campaign of driving costs
    # single-digit megabytes against the gigabytes a handful of stationary
    # stops cost. That is the reason the mode exists on a Pi at all.
    live_window_seconds: float = 1.0
    live_bin_size_m: float = 150.0
    live_min_windows_per_bin: int = 3
    live_max_windows_per_bin: int = 10
    live_max_position_age_seconds: float = 5.0
    # Analysis size per window: 305 Hz at 5 MS/s, forty bins across a 12.5 kHz
    # channel. Measured against 65536 on a synthesised carrier at 35, 20 and
    # 10 dB, the reported SNR agrees within 0.2 dB -- so a drive's bins and a
    # stationary stop's offline analysis stay on one scale -- while costing a
    # quarter of the memory and a third of the detection time, both of which
    # bind on a Pi.
    live_fft_size: int = 16_384
    live_frames_per_window: int = 24
    # Re-solve automatically after this many new bins. Zero -- the default --
    # means never: the operator asks for a solve when they want one. Solving
    # is seconds to minutes of CPU across a campaign's sites, and although it
    # runs on its own thread while the stream keeps going, it still competes
    # for the Pi's cores and every core it takes is overflows on the stream.
    # Bins are being written the whole time either way; what a solve buys is
    # only seeing them, and that is a decision worth leaving to the person in
    # the car. Set it above zero to have it happen on its own.
    live_solve_every_bins: int = 0
    # The measurement span itself is fixed at 150 m either way (see
    # live/bins.py: MIN_ADAPTIVE_BIN_M == MAX_ADAPTIVE_BIN_M == 150.0,
    # measured against correlated shadow fading -- a shorter span was tried
    # and rejected). What "adaptive" controls is the *pitch*: the grid
    # underneath becomes a fixed 50 m ledger of measured road, and the next
    # measurement only starts a full 150 m span from where the last one
    # began, which is what stops spans from ever overlapping at any speed.
    live_adaptive_bins: bool = True
    # Phase 8, Stage 3.3: spread a drive bin's windows over its span rather
    # than keeping the first ones. Off by default, as before.
    live_spread_windows_over_bin: bool = False
    # Backstop only, not a plan: a drive normally ends when the operator
    # stops it. Without a cap a forgotten session holds the SDR and burns
    # the battery until the Pi is found.
    live_max_seconds: float = 7_200.0
    # Origin of the bin grid, a campaign constant. Falls back to the map
    # centre, which the operator already configured for this campaign, so
    # two drives on different days land on the SAME grid and the second
    # pass down a street replaces its measurement instead of adding a
    # near-identical one beside it.
    live_anchor: tuple[float, float] | None = None
    # A GNSS receiver plugged into the Pi itself (NMEA over USB serial), by
    # device path or `auto`. Unset is every deployment before it existed:
    # positions come only from the phone's browser, exactly as before. Set,
    # its fixes feed the same slot the phone's do, and while it has a fresh
    # fix a phone fix is not allowed to interleave with it -- two receivers
    # a few metres apart alternating would smear every window's midpoint.
    gnss_device: str | None = None
    tile_url: str = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
    tile_attribution: str = "(c) OpenStreetMap contributors"
    # Serve tiles through the Pi (`/tiles/...`, web/tiles.py) instead of the
    # phone fetching `tile_url` itself. OSM refuses browser requests with no
    # Referer, and the app deliberately sends none so the token cannot leak;
    # the proxy also caches, so tiles seen at home work offline in the field.
    # Only applies to an http(s) `tile_url`; False restores direct fetching.
    tile_proxy: bool = True
    map_center: tuple[float, float] = (32.0853, 34.7818)
    map_zoom: int = 11
    token: str | None = None
    # Which `Host` header values a request may carry, or None for no check
    # (every deployment before `web serve --no-auth` existed). Set only when
    # the API runs without a token: then nothing else ties a request to this
    # server, and a page on another domain that resolves to this address (DNS
    # rebinding) would otherwise count as same-origin.
    allowed_request_hosts: tuple[str, ...] | None = None

    @property
    def capture_campaign_id(self) -> str | None:
        """The one campaign new evidence is written into.

        A view can be anything; this cannot. Every `run_survey` call and
        every drive bin takes its campaign from here, so a change of view
        can never move where the next stop lands.
        """
        return self.campaign_id

    def to_public_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload.pop("token", None)
        for key in ("database_path", "recordings_dir", "output_root", "profile_base_dir"):
            payload[key] = str(payload[key])
        # Optional, so it cannot join the loop above: `str(None)` would put
        # the string "None" on the wire as if it were a path.
        payload["project_root"] = (
            str(self.project_root) if self.project_root is not None else None
        )
        payload["map_center"] = list(self.map_center)
        payload["live_anchor"] = list(self.live_anchor) if self.live_anchor else None
        payload["tool_version"] = __version__
        return payload


# Kinds of job that hold the SDR open. While one runs, the device must not be
# probed at all: enumerating a device a capture already has reports it as
# missing, which is what once sent an operator off to diagnose working
# hardware (see the note in start_capture below).
DEVICE_HOLDING_JOB_KINDS = frozenset({"capture", "live", "calibration"})

# How fresh a device reading has to be before opening the device for real,
# and how long a caller will wait for one. The wait is deliberately longer
# than the probe's own timeout, so a probe that times out reports a timeout
# rather than being cut off and reported as "no answer".
READINESS_MAX_AGE_SECONDS = 5.0
READINESS_WAIT_SECONDS = DEFAULT_PROBE_TIMEOUT_SECONDS + 2.0


def default_probe_runner() -> ProbeRunner:
    """The probe runner a FieldService builds when it is not given one.

    A module-level factory rather than a hardcoded constructor call so that
    tests have one documented place to substitute a stub -- the whole point
    being that neither FieldService nor DeviceMonitor ever inspects the
    runner it was handed.
    """
    return SubprocessProbeRunner()


# A fix older than this is not a slow phone, it is a broken report. The age is
# still honoured -- the fix is simply stale at once -- but capped so a bogus
# value cannot underflow the monotonic clock arithmetic.
_MAX_REPORTED_FIX_AGE_S = 86_400.0


def _fix_age_seconds(value: Any) -> float | None:
    """The phone's own measure of how old its fix was when sent, or None.

    Negative values -- a provider timestamp a few milliseconds ahead of the
    page clock -- are clamped to 0. Anything that is not a finite number is
    treated as not sent rather than refused: a malformed age must not cost
    the operator the position itself.
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        age = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(age):
        return None
    return min(max(age, 0.0), _MAX_REPORTED_FIX_AGE_S)


# What a Locate target pins for its campaign (`_refuse_locate_override`).
_LOCATE_PINNED_TUNING = ("center_frequency_hz", "sample_rate_hz")
_LOCATE_PINNED_ALL = (*_LOCATE_PINNED_TUNING, "if_gain_reduction_db", "lna_state")


def _target_frequencies(target: dict[str, Any]) -> list[float]:
    """Every frequency the Locate target is declared on, its own first."""
    return [
        float(target["frequency_hz"]),
        *(float(each) for each in target.get("further_frequencies_hz") or ()),
    ]


def _target_in_bin(info: dict[str, Any], target: dict[str, Any]) -> dict[str, Any]:
    """Whether one drive bin heard the Locate target, and how loud.

    The same nearest-within-tolerance match `materialise_emitter_measurements`
    makes later, on the observations the bin just wrote, so the HUD says what
    the solve will read. The level is excess S/N, the emitter default, with
    the Phase 7 `snr_db` as the fallback a run without it would also use.
    For an intermittent target "not heard" may only mean it was off, and the
    flag says so.

    A target on several frequencies is heard when any of them is, and its
    level is combined exactly as the measurement will combine it
    (`geo.emitters.combine_readings`).
    """
    frequencies = _target_frequencies(target)
    tolerance = float(target["tolerance_hz"])
    # An intermittent target's channel is also followed for bursts, and so
    # is every channel of a target on several frequencies; what that heard
    # counts as `build_emitter_run_measurements` will count it.
    follows = target.get("emission") == "intermittent" or len(frequencies) > 1
    readings: list[dict[str, Any]] = []
    followed: dict[float, dict[str, Any]] = {}
    for frequency in frequencies:
        best = None
        best_error = float("inf")
        for level in info.get("levels") or []:
            error = abs(float(level["frequency_hz"]) - frequency)
            if error <= tolerance and error < best_error:
                best, best_error = level, error
        burst = (
            burst_for_frequency(
                {"burst": info.get("burst"), "bursts": info.get("bursts")}, frequency, tolerance
            )
            if follows
            else None
        )
        if burst is not None:
            followed[frequency] = burst
        if (
            burst is not None and bool(burst.get("detected"))
            and burst.get("level_db") is not None
        ):
            readings.append({
                "frequency_hz": frequency,
                "level_db": float(burst["level_db"]),
                "level_bins": max(int(burst.get("level_bins") or 0), 1),
            })
        elif best is not None:
            readings.append({
                "frequency_hz": frequency,
                "level_db": float(
                    best["excess_snr_db"] if best.get("excess_snr_db") is not None
                    else best["snr_db"]
                ),
                "level_bins": 0,
            })
    combined = combine_readings(readings)
    heard = combined is not None
    status: dict[str, Any] = {
        "survey_run_id": info.get("survey_run_id"),
        "heard": heard,
        "level_db": round(combined["level_db"], 1) if combined is not None else None,
        "absence_is_evidence": heard or target.get("emission") != "intermittent",
    }
    if len(frequencies) > 1:
        # Which of the target's frequencies carried it here: the one the
        # level is read from first.
        status["heard_on_hz"] = (
            [combined["frequency_hz"]]
            + [each for each in combined["heard_hz"] if each != combined["frequency_hz"]]
            if combined is not None
            else []
        )
    # The pattern, as measured: nothing here was declared by anyone. Of the
    # frequency the level came from, or of the target's own when it was not
    # heard at all.
    burst = followed.get(combined["frequency_hz"] if combined is not None else frequencies[0])
    if burst is not None:
        status["burst"] = {
            key: burst.get(key)
            for key in (
                "on_fraction", "on_seconds", "listened_seconds", "bursts", "burst_ms_median",
                "burst_period_ms_median", "transmissions", "transmission_seconds_median",
                "transmission_seconds_max", "transmission_interval_seconds_median",
            )
        }
    return status


class FieldService:
    """Stateful glue between HTTP requests and the analysis pipeline."""

    def __init__(
        self,
        settings: FieldSettings,
        *,
        probe_runner: ProbeRunner | None = None,
    ) -> None:
        # Checked as the service is built, which is startup. A mistyped
        # campaign id must refuse to serve rather than wait and fail the
        # operator's first 90-second recording out in the field.
        settings.campaign_id = normalise_campaign_id(settings.campaign_id)
        self.settings = settings
        self.jobs = JobRegistry()
        # Guards the window between require_device_ready() succeeding and
        # JobRegistry.submit() actually claiming the job -- profile
        # resolution happens in between. A count, not a flag: two
        # overlapping start_capture()/start_live() attempts each hold their
        # own claim, and one finishing first must not clear it out from
        # under the other still mid-transition. Set BEFORE `self.devices` is
        # built: DeviceMonitor.__init__ probes immediately, which calls
        # _device_is_held() synchronously, before this constructor returns.
        self._device_claim_lock = threading.Lock()
        self._device_claim_count = 0
        # A real lock, separate from the counter above and never consulted
        # by _device_is_held(): held from BEFORE require_device_ready() is
        # even called through AFTER JobRegistry.submit(), by start_capture()
        # and start_live(), so a concurrent Rescan can never land in that
        # whole window -- not just the part of it after readiness succeeds,
        # which _device_claim_count alone left open (a Rescan arriving while
        # require_device_ready() had already got its answer and was merely
        # about to return could still slip a probe in). It must NOT be what
        # _device_is_held() checks: require_device_ready() calls
        # ensure_fresh() while holding this very lock, and ensure_fresh()
        # asking "is the device held" would then be asking about its own
        # caller, reporting itself busy on every single call.
        self._device_transition_lock = threading.Lock()
        # Device state is cached and probed out of process: reading it must
        # never touch the SDR, because a wedged SDRplay service would then
        # hang the request thread with no timeout and no log line.
        self.devices = DeviceMonitor(
            probe_runner if probe_runner is not None else default_probe_runner(),
            driver=settings.driver,
            device_held=self._device_is_held,
        )
        self._position_path = Path(settings.output_root).expanduser().resolve() / "position.json"
        # Live-drive state. Held in memory only: a fix is worth nothing a
        # minute later, and the measurements it produced are already in the
        # database by then.
        self._live_lock = threading.Lock()
        self._live_fix: Position | None = None
        self._live_fix_wall: str | None = None
        self._live_fix_count = 0
        self._live_trail: list[dict[str, Any]] = []
        self._live_bins: list[dict[str, Any]] = []
        self._live_pending_runs: list[str] = []
        self._live_stats: dict[str, Any] = {}
        self._live_job_id: str | None = None
        self._live_solving = False
        self._live_last_solve: dict[str, Any] | None = None
        # A pending "measure here" request, handed to the live session the
        # next time it starts a window, and the running session itself so the
        # status poll can read the hold's live state off it.
        self._live_hold_request: float | None = None
        self._live_session: LiveSession | None = None
        # Registry control channels, built once per drive, so a near-threshold
        # channel in a bin can be named as a site without a database hit on
        # every two-second poll from the phone.
        self._live_cc_index: list[tuple[float, str]] = []
        self._live_cc_tolerance_hz: float = 6_250.0
        # The Locate target the running (or last) drive measured, and how
        # many of its bins heard it. None for a drive without a target.
        self._live_target: dict[str, Any] | None = None
        self._live_target_counts: dict[str, int] = {"heard": 0, "not_heard": 0}
        # Which receiver the fix in `_live_fix` came from.
        self._live_fix_source: str | None = None
        # The Pi's own GNSS receiver, when one is configured. Started here so
        # it has a fix by the time the operator opens the Drive tab: a cold
        # u-blox 7 can take a minute or more to its first fix.
        # Where the gain in force came from, when it was changed in this
        # process. `None` is the startup resolution (`cli_web` prints that one).
        self.gain_origin: str | None = None
        self._last_calibration: dict[str, Any] | None = None
        # The Locate target this process is working on (Phase 8 field app),
        # as `geo.locate.describe_target` returned it when it was chosen.
        # None until one is chosen, and after every restart: the service then
        # writes into its startup campaign, exactly as before Locate existed.
        self._locate_active: dict[str, Any] | None = None
        # The last Locate solve of this process (regions, plan), and whether
        # one is running. Held in memory: the solution itself is stored in
        # `emitter_solutions`, and `locate_result` falls back to it.
        self._locate_result: dict[str, Any] | None = None
        self._locate_solving = False
        # The radio a calibration opens. A seam for tests, exactly like the
        # one `LiveSession` takes; in the field it is the real SDRplay.
        self.calibration_device_factory: Callable[[], IqDevice] = SoapyIqDevice
        # The map-tile proxy (web/tiles.py), when the tile source is one the
        # Pi can fetch. None means the phone fetches `tile_url` directly.
        self.tile_cache: TileCache | None = None
        if settings.tile_proxy and proxiable(settings.tile_url):
            self.tile_cache = TileCache(
                Path(settings.output_root).expanduser().resolve() / "tiles", settings.tile_url
            )
        self._gnss: GnssReader | None = None
        if settings.gnss_device:
            self._gnss = GnssReader(settings.gnss_device, self._accept_gnss_fix)
            self._gnss.start()

    # -- operator position -------------------------------------------------

    def get_position(self) -> dict[str, Any]:
        """The operator's current position, persisted across restarts.

        A field session survives the Pi rebooting or the browser being
        closed; losing the marked position at that point would silently
        attach the next recording to nowhere.
        """
        if self._position_path.is_file():
            try:
                return json.loads(self._position_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return {"latitude": None, "longitude": None, "source": "unavailable"}
        return {"latitude": None, "longitude": None, "source": "not_set"}

    def set_position(
        self, payload: dict[str, Any], view: ViewScope = CURRENT_VIEW
    ) -> dict[str, Any]:
        # Nothing in the database, but it is the coordinate the next
        # recording is filed under, and a position marked while reading
        # last month's map is the one mistake that quietly corrupts a
        # round. The page disables these controls; this is why it can.
        refuse_if_read_only(view, "marking a position", self.settings.capture_campaign_id)
        try:
            latitude = float(payload["latitude"])
            longitude = float(payload["longitude"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("latitude and longitude are required numbers") from exc
        if not -90.0 <= latitude <= 90.0 or not -180.0 <= longitude <= 180.0:
            raise ValueError("latitude or longitude is out of range")
        accuracy = payload.get("accuracy_m")
        record = {
            "latitude": latitude,
            "longitude": longitude,
            "accuracy_m": float(accuracy) if accuracy is not None else None,
            "altitude_m": (
                float(payload["altitude_m"]) if payload.get("altitude_m") is not None else None
            ),
            "label": str(payload.get("label") or "").strip(),
            "source": {
                "device": POSITION_SOURCE_BROWSER,
                "usb_gnss": POSITION_SOURCE_USB_GNSS,
            }.get(payload.get("source"), POSITION_SOURCE_MANUAL),
            "set_at": datetime.now(UTC).isoformat(),
        }
        self._position_path.parent.mkdir(parents=True, exist_ok=True)
        self._position_path.write_text(json.dumps(record, indent=2), encoding="utf-8")
        return record

    # -- read models -------------------------------------------------------

    def _device_is_held(self) -> bool:
        if self._device_claim_count > 0:
            return True
        active = self.jobs.active_job()
        return active is not None and active.kind in DEVICE_HOLDING_JOB_KINDS

    @contextlib.contextmanager
    def _claiming_device(self):
        """Marks the device as held from here until the block exits.

        Bridges the window between require_device_ready() succeeding and
        JobRegistry.submit() actually claiming the job: profile resolution
        happens inside that gap, and until this existed nothing stopped a
        concurrent Rescan (or another request's own readiness check) from
        probing the device in the middle of it -- right as this request is
        about to open it for real. Wrap everything from the moment the
        device is confirmed ready through submit() in this block; a `finally`
        that raises mid-transition (a bad profile, for instance) still
        releases the claim.
        """
        with self._device_claim_lock:
            self._device_claim_count += 1
        try:
            yield
        finally:
            with self._device_claim_lock:
                self._device_claim_count -= 1

    def device_probe(self) -> dict[str, Any]:
        """The last completed probe, plus its age. Never probes inline."""
        return self.devices.poll().to_dict()

    def rescan_device(self) -> dict[str, Any]:
        """Ask for a probe now, and answer immediately either way.

        Tries `_device_transition_lock` non-blocking, first. Whoever holds
        it -- a capture or drive between require_device_ready() succeeding
        and its job being submitted, or another Rescan already in its own
        try/finally below -- this must never wait for it: Rescan either
        proceeds immediately or is refused immediately, with a real reason
        either way. The reason names both possible holders rather than
        assuming a recording or drive: two Rescan taps in quick succession
        hit this same lock, not just a capture starting up.
        """
        if not self._device_transition_lock.acquire(blocking=False):
            return {
                "rescan_started": False,
                "rescan_declined_reason": (
                    "another SDR check or recording/drive startup is already in "
                    "progress; try again in a moment"
                ),
                "device": self.devices.snapshot().to_dict(),
            }
        try:
            declined = self.devices.refresh_declined_reason()
            started = self.devices.request_refresh(force=True) if declined is None else False
            if not started and not declined:
                # refresh_declined_reason() said go ahead, but
                # request_refresh() itself declined a moment later -- the
                # device became held, or a probe thread started, in
                # between. A refusal must never come back with no reason;
                # ask again, now, for what actually happened.
                declined = self.devices.refresh_declined_reason() or (
                    "the SDR check could not be started"
                )
            return {
                "rescan_started": started,
                "rescan_declined_reason": None if started else declined,
                "device": self.devices.snapshot().to_dict(),
            }
        finally:
            self._device_transition_lock.release()

    def _scope(self) -> CampaignScope:
        """The campaign this app is serving, as an analysis boundary.

        The field app records every stop under one campaign and then solves
        after each one, so its reads and its solves have to agree about which
        runs exist. Without this the app would solve across every round in
        the file and stamp the result with no campaign at all -- and the
        scoped readers, which refuse an unstamped solve precisely because it
        was computed from everything, would then report the Pi as having
        solved nothing.

        Unset -- the deployment that names no campaign -- is
        `WHOLE_DATABASE`, which is exactly what the app did before.

        This is the *capture* campaign's scope, and it stays that: every job,
        every rebuild and both mutation guards below are about the round
        being recorded, whatever the page happens to be showing. Reads go
        through `_read_scope` instead.
        """
        return CampaignScope(self.settings.capture_campaign_id)

    def resolve_view(self, raw: str | None) -> ViewScope:
        """Turn a `?scope=` value into a view, or refuse it in words."""
        return parse_view_scope(
            raw, capture_campaign_id=self.settings.capture_campaign_id
        )

    def _read_scope(self, view: ViewScope) -> CampaignScope:
        """The boundary one read looks through.

        `CURRENT_VIEW` -- the default everywhere, and what a client that has
        never heard of view scopes sends -- reduces to `_scope()` exactly, so
        an unscoped request produces byte-identical SQL to before.
        """
        return view.read_scope(self.settings.capture_campaign_id)

    def _hardware_profile(self) -> HardwareProfile | None:
        """The campaign's hardware profile, or `None` when none is named.

        Resolved per use rather than cached: it is read once per stop, and an
        operator who corrects the file mid-round should not have to restart
        the service for the next stop to record the corrected declaration.

        A profile that cannot be resolved is not fatal here -- startup
        already refused an unresolvable one, so reaching this is a file that
        moved while the app was running, and losing the receiver half of a
        declaration is better than losing the stop.
        """
        name = self.settings.hardware_profile
        if not name:
            return None
        try:
            return resolve_hardware_profile(
                name, base_dir=self.settings.profile_base_dir
            )
        except (ProfileError, FileNotFoundError, OSError):
            return None

    def sites_overview(self, view: ViewScope = CURRENT_VIEW) -> list[dict[str, Any]]:
        """Just the sites. `/api/sites` used to build the whole state
        payload -- SDR probe included -- and throw all but this away."""
        return site_overview(
            database_path=self.settings.database_path,
            scope=self._read_scope(view),
            group_by_campaign=view.groups_by_campaign,
        )

    def require_device_ready(self) -> None:
        """A fresh, time-bounded readiness check, or a clear refusal.

        Deliberately not the cached snapshot: this runs immediately before
        the SDR is opened for real, and a five-minute-old "available" is no
        evidence that the device is still there. Equally deliberately it is
        bounded -- a check that cannot finish is reported as one, so the
        operator gets a sentence they can act on rather than a job that
        starts and then hangs.

        Called only from `start_capture`/`start_live`, before the job is
        submitted -- never from inside the job itself. `JobRegistry.submit`
        claims the job atomically before that job's own thread starts
        (`jobs.py`), so by the time this runs the device can never already be
        held by the very job that is about to ask for it.
        """
        snapshot = self.devices.ensure_fresh(
            max_age=READINESS_MAX_AGE_SECONDS,
            wait=READINESS_WAIT_SECONDS,
        )
        if snapshot.available and (snapshot.age_seconds or 0.0) <= READINESS_MAX_AGE_SECONDS:
            return
        if snapshot.state == DEVICE_STATE_CHECKING or snapshot.available:
            raise RuntimeError(
                f"the SDR readiness check did not finish within {READINESS_WAIT_SECONDS:g} s, "
                "so the recording was not started. The SDRplay API service may be wedged; "
                "try Rescan SDR."
            )
        raise RuntimeError(snapshot.probe_error or "no SDR device available")

    def close(self) -> None:
        """Release background workers. Called when the server shuts down."""
        self.devices.close()
        if self._gnss is not None:
            self._gnss.stop()

    @contextlib.contextmanager
    def _reading(self, connection: sqlite3.Connection | None) -> Any:
        """Read through the caller's connection, or open one for the call.

        `/api/state` answers five questions about the same file, and opening
        a connection per question cost real time: `connect_geo_database`
        ensures the schema on every open, and twenty phones refreshing at
        once turned that into twenty handler threads queueing on SQLite.
        Sharing one connection across the state payload makes it cheaper than
        it was before the scope block was added, rather than dearer.

        Each method still opens its own when called on its own, so every
        existing caller is unchanged.
        """
        if connection is not None:
            yield connection
            return
        opened = connect_geo_database(Path(self.settings.database_path))
        try:
            yield opened
        finally:
            opened.close()

    def survey_runs(
        self,
        limit: int = 25,
        view: ViewScope = CURRENT_VIEW,
        connection: sqlite3.Connection | None = None,
    ) -> list[dict[str, Any]]:
        predicate, parameters = self._read_scope(view).where("r")
        with self._reading(connection) as reader:
            rows = reader.execute(
                """
                SELECT survey_run_id, site_id, capture_start_utc, coverage_status,
                       campaign_id,
                       gps_latitude, gps_longitude, gps_source, analyzed_seconds,
                       (SELECT COUNT(*) FROM rf_observations o
                        WHERE o.survey_run_id = r.survey_run_id) AS observation_count
                FROM survey_runs r
                """
                + (f"WHERE {predicate} " if predicate else "")
                + """
                ORDER BY COALESCE(capture_start_utc, imported_at) DESC
                LIMIT ?
                """,
                (*parameters, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def disk(self) -> dict[str, Any]:
        return disk_status(
            self.settings.recordings_dir,
            sample_rate_hz=self.settings.sample_rate_hz,
            duration_seconds=self.settings.duration_seconds,
            keep_recordings=self.settings.keep_recordings,
        ).to_dict()

    def purge(self, view: ViewScope = CURRENT_VIEW) -> dict[str, Any]:
        refuse_if_read_only(view, "purging recordings", self.settings.capture_campaign_id)
        return purge_recordings(self.settings.recordings_dir)

    def position_age_seconds(self) -> float | None:
        position = self.get_position()
        set_at = position.get("set_at")
        if not set_at:
            return None
        try:
            marked = datetime.fromisoformat(set_at)
        except ValueError:
            return None
        return max(0.0, (datetime.now(UTC) - marked).total_seconds())

    def campaign_census(
        self, connection: sqlite3.Connection | None = None
    ) -> list[dict[str, Any]]:
        """How many runs each campaign holds, unassigned included.

        One grouped scan of `survey_runs` and nothing else: it is what lets
        the page say "nothing in this campaign yet, but 51 rounds are filed
        under Legacy" instead of an empty map that reads as a broken app.
        Cheap enough to run on every `/api/state` -- the group is over a
        table with one row per stop, which is hundreds, not millions.

        Ordered unassigned-first, then by id, so the list reads the way the
        selector offers it.
        """
        with self._reading(connection) as reader:
            rows = reader.execute(
                """
                SELECT campaign_id, COUNT(*) AS runs
                FROM survey_runs
                GROUP BY campaign_id
                ORDER BY campaign_id IS NOT NULL, campaign_id
                """
            ).fetchall()
        return [
            {
                "campaign_id": row["campaign_id"],
                "view": LEGACY_VIEW.token if row["campaign_id"] is None
                else f"{CAMPAIGN_PREFIX}{row['campaign_id']}",
                "runs": int(row["runs"]),
            }
            for row in rows
        ]

    def scope_state(
        self,
        view: ViewScope,
        *,
        counts: dict[str, int],
        connection: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        """Everything the page needs to say where it is and what it may do.

        Additive: `settings.campaign_id` keeps meaning exactly what it meant,
        for any client that already reads it. This block is the one that
        distinguishes the two roles the single value used to play.
        """
        capture = self.settings.capture_campaign_id
        census = self.campaign_census(connection)
        return {
            "project_id": self.settings.project_id,
            "capture_campaign_id": capture,
            "hardware_profile": self.settings.hardware_profile,
            "view": view.token,
            "view_label": view.label(capture),
            "read_only": view.is_read_only,
            # Whether there is anything to go and look at, so the page can
            # offer Legacy honestly rather than advertising an empty view.
            # The Locate target that moved the write campaign here, if any, so
            # `fieldctl` can tell a deliberate switch from a stale restart.
            "locate_target": self._locate_target_for(capture),
            "has_legacy": any(entry["campaign_id"] is None for entry in census),
            "campaigns": census,
            "counts": counts,
        }

    def refuse_if_campaign_closed(self, action: str) -> None:
        """Stop a write into a round that has been finished.

        Read from the manifest on each attempt rather than remembered from
        startup, because closing a campaign is something that happens to a
        *running* service: `web serve` refuses to start on a closed campaign,
        but a campaign closed underneath it kept accepting stops until the
        next restart -- which then failed, at the side of a road.

        Only reachable for a project deployment, which is the only case where
        a manifest exists to consult. A manifest that cannot be read leaves
        the service exactly as it behaved before this check: refusing here on
        a missing file would take a working deployment down over a path that
        moved, and the startup resolution already proved the campaign was
        open when the service came up.
        """
        campaign = self.settings.capture_campaign_id
        root = self.settings.project_root
        if campaign is None or root is None:
            return
        try:
            manifest = load_campaign_manifest(
                Path(root) / CAMPAIGN_DIR_NAME / f"{campaign}.yaml",
                expect_campaign_id=campaign,
            )
        except (ProjectError, FileNotFoundError, OSError):
            return
        if manifest.is_closed:
            raise ReadOnlyViewError(
                f"{action} is refused: campaign {campaign!r} is closed, so it accepts no "
                "new stops. Its data stays readable and analysable. Switch this "
                "deployment to an open campaign (`fieldctl campaign use <id>`) before "
                "recording again"
            )

    def state(self, view: ViewScope = CURRENT_VIEW) -> dict[str, Any]:
        # One connection for the four questions this asks of the database.
        # Twenty phones refreshing at once is a real field state -- one
        # operator reloading while another watches -- and a connection per
        # question is what turned that into handler threads queueing on
        # SQLite's schema-ensure path.
        with self._reading(None) as reader:
            runs = self.survey_runs(view=view, connection=reader)
            stops = self.stops(view, reader)
            plan = self.plan(view, reader)
            scope = self.scope_state(
                view,
                counts={"runs": len(runs), "stops": len(stops)},
                connection=reader,
            )
        sites = self.sites_overview(view)
        scope["counts"]["sites"] = len(sites)
        return {
            "settings": self.settings.to_public_dict(),
            "position": self.get_position(),
            "position_age_seconds": self.position_age_seconds(),
            "device": self.device_probe(),
            "disk": self.disk(),
            "sites": sites,
            "runs": runs,
            "stops": stops,
            "plan": plan,
            "jobs": self.jobs.list(),
            "live": self.live_status(),
            "scope": scope,
            "geolocation": {
                "maturity": GEOLOCATION_MATURITY,
                "validation_note": VALIDATION_NOTE,
            },
            "gain_origin": self.gain_origin,
            "tiles_via_pi": self.tile_cache is not None,
            "calibration": self.last_calibration(),
            "gnss": self.gnss_status(),
            "locate": self.locate_state(),
        }

    def geojson(self, view: ViewScope = CURRENT_VIEW) -> dict[str, Any]:
        collection = build_map_geojson(
            database_path=self.settings.database_path,
            scope=self._read_scope(view),
            group_by_campaign=view.groups_by_campaign,
        )
        plan = self.plan(view)
        collection["features"].extend(plan.get("geojson", {}).get("features", []))
        return collection

    def plan(
        self,
        view: ViewScope = CURRENT_VIEW,
        connection: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        """The latest next-stop plan, or an explicit note that there is none."""
        empty = {
            "status": "none",
            "campaign_id": None,
            "unscoped_solve": False,
            "analysis_label": None,
            # Always present, so a client never has to infer "why is this
            # empty" from the absence of a field.
            "analysis_status": ANALYSIS_CURRENT,
            "superseded_at": None,
            "plan": {},
            "geojson": {"type": "FeatureCollection", "features": []},
        }
        # A next-stop plan is one round's advice about where to drive next,
        # computed from that round's evidence alone. Across rounds there is no
        # such thing, and offering the newest one would be exactly the shared
        # aggregation an overview must not do -- on a real file that meant the
        # last campaign to solve supplied "the" plan for everything before it.
        # Said, rather than left as an empty panel to be read as "no solve".
        if view.groups_by_campaign:
            return {
                **empty,
                "reason": (
                    "an overview of every round has no next-stop plan: a plan is "
                    "computed from one round's evidence and only means anything "
                    "inside it. Switch to a single campaign to see its plan"
                ),
            }
        scope = self._read_scope(view)
        with self._reading(connection) as reader:
            stored = latest_plan(reader, scope=scope)
            mark = (
                superseded_analysis(reader, scope.campaign_id)
                if scope.campaign_id is not None
                else None
            )
        if stored is None:
            if mark is not None:
                # Not "no solve has run": one has, and its conclusions were
                # withdrawn when the round's membership changed. Saying the
                # former would send the operator looking for a solve button
                # they have already pressed.
                return {
                    **empty,
                    "analysis_status": ANALYSIS_SUPERSEDED,
                    "superseded_at": mark.superseded_at,
                    "reason": (
                        "this round's stored plan was drawn before its membership "
                        f"changed ({mark.reason}), so it is no longer offered as its "
                        "next stop. Re-solve the campaign to draw one from the stops "
                        "it holds now"
                    ),
                }
            return {**empty, "reason": "no solve has run yet"}
        return {
            "analysis_status": ANALYSIS_CURRENT,
            "superseded_at": None,
            "status": stored["status"],
            "reason": stored["reason"],
            "solve_batch_id": stored["solve_batch_id"],
            # Which boundary the solve behind this plan was computed under.
            # `NULL` there means it read the WHOLE database -- every round in
            # the file at the time, not just the runs this view lists. Under
            # the legacy view that is exactly what the historical solves are,
            # and the difference has to be sayable rather than implied.
            "campaign_id": stored["campaign_id"],
            "unscoped_solve": stored["campaign_id"] is None,
            "analysis_label": stored_analysis_label(stored["campaign_id"]),
            "plan": json.loads(stored["plan_json"] or "{}"),
            "geojson": json.loads(stored["geojson"] or "{}"),
        }

    def site_history(self, site_key: str, view: ViewScope = CURRENT_VIEW) -> dict[str, Any]:
        """How one site's region changed as sessions accumulated."""
        connection = connect_geo_database(Path(self.settings.database_path))
        try:
            row = connection.execute(
                "SELECT p25_site_id FROM p25_sites WHERE site_key = ?", (site_key,)
            ).fetchone()
            if row is None:
                raise ValueError(f"unknown site key: {site_key}")
            history = solution_history(
                connection, int(row["p25_site_id"]), scope=self._read_scope(view)
            )
        finally:
            connection.close()
        return {"site_key": site_key, "history": history}

    def stops(
        self,
        view: ViewScope = CURRENT_VIEW,
        connection: sqlite3.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Every stop the current view covers, with whether it is
        contributing and why not.

        Two different scopes meet here, and they are deliberately not the
        same one. What is *listed* follows the view, so an operator can read
        back a round recorded before campaigns existed. What may be
        *changed* follows the capture campaign -- `set_stop_excluded` and
        `delete_stop` narrow against `_scope()`, never against the view --
        so widening what is visible never widens what is destroyable.
        """
        predicate, parameters = self._read_scope(view).where("r")
        with self._reading(connection) as reader:
            rows = reader.execute(
                """
                SELECT r.survey_run_id, r.site_id, r.capture_start_utc, r.coverage_status,
                       r.campaign_id,
                       r.gps_latitude, r.gps_longitude, r.analyzed_seconds, s.gain,
                       (SELECT COUNT(*) FROM rf_observations o
                        WHERE o.survey_run_id = r.survey_run_id) AS observation_count,
                       (SELECT COUNT(*) FROM geo_measurements m
                        WHERE m.survey_run_id = r.survey_run_id AND m.usability = 'usable'
                          AND m.detected = 1) AS detections,
                       (SELECT COUNT(*) FROM geo_measurements m
                        WHERE m.survey_run_id = r.survey_run_id AND m.usability = 'usable'
                          AND m.detected = 0) AS non_detections,
                       (SELECT reason FROM geo_run_exclusions e
                        WHERE e.survey_run_id = r.survey_run_id) AS exclusion_reason
                FROM survey_runs r LEFT JOIN sites s ON s.site_id = r.site_id
                """
                + (f"WHERE {predicate} " if predicate else "")
                + """
                ORDER BY COALESCE(r.capture_start_utc, r.imported_at) DESC
                """,
                parameters,
            ).fetchall()
        return [dict(row) for row in rows]

    def set_stop_excluded(
        self,
        run_id: str,
        *,
        excluded: bool,
        reason: str = "",
        view: ViewScope = CURRENT_VIEW,
    ) -> dict[str, Any]:
        """Take a stop out of the geolocation, or put it back.

        Excluding keeps the recording's observations and says why they do not
        count; it is the reversible option, and the right one when a stop is
        merely suspect.

        Refused outright from a historical view, before the database is even
        opened. The campaign narrowing below would already refuse most of
        these, but not all: under `all` the stop being looked at may well be
        in the capture campaign, and an operator reading last month's map has
        no reason to expect a tap to land on this morning's evidence.
        """
        refuse_if_read_only(
            view,
            "changing whether a stop counts",
            self.settings.capture_campaign_id,
        )
        self.refuse_if_campaign_closed("changing whether a stop counts")
        connection = connect_geo_database(Path(self.settings.database_path))
        try:
            if connection.execute(
                "SELECT COUNT(*) AS n FROM survey_runs WHERE survey_run_id = ?", (run_id,)
            ).fetchone()["n"] == 0:
                raise ValueError(f"unknown stop: {run_id}")
            # Checked before either write below: a stop outside this app's
            # campaign is refused, not silently excluded/included then
            # reported as a failure after the exclusion already landed.
            self._scope().narrow(connection, [run_id])
            if excluded:
                exclude_run(
                    connection, run_id, reason or "excluded by the operator in the field"
                )
            else:
                clear_run_exclusion(connection, run_id)
            current = run_exclusion(connection, run_id)
        finally:
            connection.close()
        materialise_measurements(
            database_path=self.settings.database_path,
            run_ids=[run_id],
            scope=self._scope(),
        )
        return {"survey_run_id": run_id, "excluded": current is not None, "reason": current or ""}

    def delete_stop(self, run_id: str, view: ViewScope = CURRENT_VIEW) -> dict[str, Any]:
        """Remove a stop entirely, including its observations.

        `delete_survey_run` itself has no notion of a campaign, so the check
        has to happen here: a session serving one campaign must not be able
        to delete another campaign's evidence through this endpoint. The
        view check is the outer one, and it is the stricter of the two --
        the only screen from which evidence may be destroyed is the one
        showing the round that is being recorded.
        """
        refuse_if_read_only(view, "deleting a stop", self.settings.capture_campaign_id)
        self.refuse_if_campaign_closed("deleting a stop")
        connection = connect_geo_database(Path(self.settings.database_path))
        try:
            if connection.execute(
                "SELECT COUNT(*) AS n FROM survey_runs WHERE survey_run_id = ?", (run_id,)
            ).fetchone()["n"] == 0:
                raise ValueError(f"unknown stop: {run_id}")
            self._scope().narrow(connection, [run_id])
            result = delete_survey_run(connection, run_id)
        finally:
            connection.close()
        if not result["existed"]:
            raise ValueError(f"unknown stop: {run_id}")
        return result

    def export(
        self, export_format: str, view: ViewScope = CURRENT_VIEW
    ) -> tuple[str, str, str]:
        """(body, content type, filename) for a downloadable export."""
        chosen = (export_format or "geojson").lower()
        collection = self.geojson(view)
        if chosen == "kml":
            return to_kml(collection), "application/vnd.google-earth.kml+xml", "p25_survey.kml"
        if chosen == "gpx":
            plan = self.plan(view).get("plan", {})
            visited = [
                {
                    "survey_run_id": stop["survey_run_id"],
                    "latitude": stop["gps_latitude"],
                    "longitude": stop["gps_longitude"],
                }
                for stop in self.stops(view)
            ]
            return to_gpx(plan, visited=visited), "application/gpx+xml", "p25_survey.gpx"
        if chosen in ("geojson", "json"):
            return json.dumps(collection, indent=2), "application/geo+json", "p25_survey.geojson"
        raise ValueError(f"unsupported export format: {export_format}")

    # -- jobs --------------------------------------------------------------

    def start_capture(
        self, payload: dict[str, Any], view: ViewScope = CURRENT_VIEW
    ) -> Job:
        refuse_if_read_only(view, "recording a stop", self.settings.capture_campaign_id)
        self.refuse_if_campaign_closed("recording a stop")
        self._refuse_locate_override(payload, "recording a stop", _LOCATE_PINNED_ALL)
        if not self.settings.allow_capture:
            raise RuntimeError("captures are disabled on this server (--no-capture)")

        # Checked FIRST, ahead of the SDR probe below. A second request while a
        # capture is running would otherwise reach that probe, which enumerates
        # a device the running capture already holds and reports it as missing
        # -- so a duplicate tap on the Record button was answered with an SDR
        # fault, sending the operator to diagnose hardware that was working.
        # JobRegistry.submit() keeps its own check: that one is atomic and is
        # what actually makes two concurrent captures impossible. This one only
        # makes the answer honest and cheap.
        running = self.jobs.active_job()
        if running is not None:
            raise RuntimeError(
                f"a {running.kind} job is already running "
                f"({running.stage or 'starting'}: {running.message or 'no detail yet'}); "
                "wait for it to finish or cancel it first"
            )

        position = self.get_position()
        if position.get("latitude") is None:
            raise ValueError(
                "mark your position on the map before recording; a recording with no "
                "position cannot contribute to geolocation"
            )
        # A stop recorded against the previous stop's coordinates is the one
        # mistake that silently corrupts a whole campaign: everything looks
        # fine and the posterior is simply wrong. So a position older than the
        # staleness window has to be confirmed before it is used again.
        age = self.position_age_seconds()
        if (
            age is not None
            and age > self.settings.position_stale_after_seconds
            and not payload.get("confirm_position")
        ):
            raise PositionStale(
                f"the marked position is {age / 60:.0f} minutes old "
                f"({position.get('label') or 'unnamed'}); confirm it is still where you are"
            )


        moment = datetime.now(UTC)
        label = str(payload.get("label") or position.get("label") or "").strip()
        stop_id = slugify(label, f"stop_{moment.strftime('%Y%m%d_%H%M%S')}")
        run_id = f"{moment.strftime('%Y%m%d_%H%M%S')}_{stop_id}"
        capture = CaptureSettings(
            center_frequency_hz=float(
                payload.get("center_frequency_hz", self.settings.center_frequency_hz)
            ),
            sample_rate_hz=float(payload.get("sample_rate_hz", self.settings.sample_rate_hz)),
            duration_seconds=float(
                payload.get("duration_seconds", self.settings.duration_seconds)
            ),
            if_gain_reduction_db=float(
                payload.get("if_gain_reduction_db", self.settings.if_gain_reduction_db)
            ),
            lna_state=int(payload.get("lna_state", self.settings.lna_state)),
            agc=False,
            driver=self.settings.driver,
        )
        capture.validate()

        # Storage is checked BEFORE the SDR is opened. Filling the medium
        # mid-capture costs the stop and can leave the recording unreadable.
        space = disk_status(
            self.settings.recordings_dir,
            sample_rate_hz=capture.sample_rate_hz,
            duration_seconds=capture.duration_seconds,
            keep_recordings=self.settings.keep_recordings,
        )
        if not space.ready:
            raise RuntimeError(space.reason)

        # Checked after the cheap preconditions, so a full card is reported as
        # a full card rather than being masked by an SDR message, and before
        # the job is accepted, so a missing or busy device is an immediate
        # answer rather than a job that starts and then fails. The check is
        # forced fresh -- the cached state behind /api/state may be minutes
        # old -- and bounded, so a wedged device cannot hang this request.
        # The transition lock is held from here -- BEFORE
        # require_device_ready() is even called -- through submit() below,
        # so a concurrent Rescan can never land between the readiness check
        # succeeding and this job actually claiming the device, including
        # the narrow moment where require_device_ready() has already got
        # its answer and is merely about to return.
        with self._device_transition_lock:
            self.require_device_ready()

            # From here until the job is claimed below, the device also
            # counts as held for display purposes (state["device"] reports
            # "busy" rather than a stale reading): profile resolution is the
            # only thing standing between "confirmed ready" and "about to
            # open".
            with self._claiming_device():
                # Profiles are resolved NOW, not inside the job: a typo or a
                # wrong working directory would otherwise surface only after
                # the full capture had already been paid for.
                band = str(payload.get("band") or self.settings.band)
                try:
                    resolve_band_profile(band, base_dir=self.settings.profile_base_dir)
                    site_profile = resolve_site_profile(
                        self.settings.site_profile, base_dir=self.settings.profile_base_dir
                    )
                except (ProfileError, FileNotFoundError, OSError) as exc:
                    raise ValueError(f"profile could not be resolved: {exc}") from exc

                # Record the gain actually applied at this stop, not the
                # profile's placeholder. Cross-stop comparability is the
                # method's foundation, so the number it depends on has to be
                # stored per stop to be checkable.
                #
                # The untouched profile is kept and handed to `run_survey`
                # separately: these overwritten fields hold what the radio
                # was ASKED for, and filing them as the operator's
                # declaration would make the declaration a second copy of
                # the request rather than an independent claim.
                declared_profile = site_profile
                site_profile = replace(
                    site_profile,
                    gain=capture.if_gain_reduction_db,
                    gain_mode="agc" if capture.agc else "manual",
                    lna_state=capture.lna_state,
                )
                solve = bool(payload.get("solve", self.settings.solve_after_capture))

                def work(job: Job) -> dict[str, Any]:
                    return self._capture_and_analyse(
                        job,
                        capture=capture,
                        band=band,
                        site_profile=site_profile,
                        run_id=run_id,
                        stop_id=stop_id,
                        label=label,
                        position=position,
                        solve=solve,
                        declared_profile=declared_profile,
                    )

                return self.jobs.submit(
                    kind="capture",
                    label=(
                        f"{capture.duration_seconds:.0f}s at "
                        f"{capture.center_frequency_hz / 1e6:.4f} MHz"
                    ),
                    work=work,
                )

    def _capture_and_analyse(
        self,
        job: Job,
        *,
        capture: CaptureSettings,
        band: str,
        site_profile: SiteProfile,
        run_id: str,
        stop_id: str,
        label: str,
        position: dict[str, Any],
        solve: bool,
        declared_profile: SiteProfile | None = None,
    ) -> dict[str, Any]:
        # start_capture() already ran a fresh, bounded readiness check
        # immediately before submitting this job (JobRegistry claims the job
        # atomically before this thread starts, so nothing else could have
        # taken the device in between). Re-checking here would only ever be
        # asking whether *this job itself* still holds what it is about to
        # open -- not a real second opinion on the hardware.
        job.emit("device", "opening the SDR", progress=0.01)

        recordings = Path(self.settings.recordings_dir).expanduser().resolve()
        started = time.time()

        def emit_capture_progress(frames: int, target: int, elapsed: float) -> None:
            fraction = frames / target if target else 0.0
            # Capture is the long pole, so it owns most of the bar; the
            # analysis stages that follow are quick by comparison.
            job.emit(
                "capture",
                f"recording {fraction * 100:.0f}% ({elapsed:.0f}s of "
                f"{capture.duration_seconds:.0f}s)",
                progress=0.02 + 0.58 * fraction,
                extra={"frames": frames, "target_frames": target},
            )

        throttled_emit = throttle_capture_progress(emit_capture_progress)

        def on_progress(frames: int, target: int, elapsed: float) -> None:
            # Cancellation must stay responsive on every chunk; only the
            # expensive part (job.emit -- see throttle_capture_progress) is
            # throttled.
            job.check_cancelled()
            throttled_emit(frames, target, elapsed)

        job.emit("capture", "recording", progress=0.02)
        manifest = run_capture(
            recordings, settings=capture, on_progress=on_progress, filename=f"{run_id}.wav"
        )
        job.check_cancelled()
        if manifest["timed_out"]:
            job.emit(
                "capture",
                "the device delivered samples slower than real time; the recording is short",
            )
        if manifest["overflow_count"]:
            job.emit(
                "capture",
                f"{manifest['overflow_count']} driver overflow(s): the recording has gaps",
            )

        job.emit("survey", "discovering RF observations", progress=0.62)
        survey = run_survey(
            manifest["wav_path"],
            Path(self.settings.output_root).expanduser().resolve() / run_id,
            band=band,
            site=site_profile,
            run_id=run_id,
            database_path=self.settings.database_path,
            profile_base_dir=self.settings.profile_base_dir,
            gps_latitude=position["latitude"],
            gps_longitude=position["longitude"],
            gps_accuracy_m=position.get("accuracy_m"),
            gps_source=position.get("source", "user"),
            gps_fetched_at_utc=position.get("set_at"),
            site_id_override=stop_id,
            site_label_override=label or stop_id,
            campaign_id=self.settings.capture_campaign_id,
            # Every stop through this app shares one site profile, so the
            # `sites` row cannot hold what each stop was recorded at --
            # `upsert_site` rewrites it. The capture report can, and it
            # carries the radio's read-back rather than the request.
            hardware=hardware_from_capture_manifest(manifest),
            declared_site=declared_profile,
            declared_hardware=self._hardware_profile(),
            drive_view=(
                DriveViewSettings(
                    fft_size=self.settings.live_fft_size,
                    frames_per_window=self.settings.live_frames_per_window,
                    window_seconds=self.settings.live_window_seconds,
                )
                if self.settings.drive_view_for_stops
                else None
            ),
        )
        job.check_cancelled()
        view = survey.get("drive_view")
        job.emit(
            "survey",
            f"{survey['observation_count']} observation(s), coverage {survey['coverage_status']}"
            + (
                f"; drive view heard {view['observation_count']} over {view['windows']} window(s)"
                if view
                else ""
            ),
            progress=0.82,
        )

        # A materially short capture cannot be allowed to contribute. Weak
        # signals it never had time to detect would arrive as non-detections,
        # and a non-detection actively pushes a site away from this stop.
        completeness = (
            manifest["actual_duration_seconds"] / capture.duration_seconds
            if capture.duration_seconds
            else 0.0
        )
        # Gaps are judged by how much time they cost, not by how many times
        # the driver dropped its FIFO. Those are very different numbers: one
        # overflow in a 30 s capture discards a buffer measured in
        # milliseconds. Counting events instead of duration threw away a
        # whole field stop -- with the new position the campaign most needed
        # -- over a single overflow, treating it exactly like a recording
        # with twenty-seven.
        coverage = float(manifest.get("time_coverage", 1.0))
        gap_seconds = float(manifest.get("gap_seconds", 0.0))
        integrity_reason = ""
        if completeness < self.settings.min_capture_completeness:
            integrity_reason = (
                f"capture delivered {completeness * 100:.0f}% of the requested "
                f"{capture.duration_seconds:.0f} s; too short to trust a non-detection"
            )
        elif coverage < self.settings.min_time_coverage:
            integrity_reason = (
                f"{gap_seconds:.1f} s of the recorded span is missing "
                f"({coverage * 100:.1f}% covered, {manifest['overflow_count']} driver "
                "overflow(s)); a signal absent from this stop may simply have been in a gap"
            )
        if integrity_reason:
            connection = connect_geo_database(Path(self.settings.database_path))
            try:
                # Scoped to non-detections. Both reasons above are about gaps
                # in the recording, and a gap can hide a signal but cannot
                # invent one -- so what was heard here is still evidence.
                # Barring the whole run instead cost two real field stops:
                # 90 s and 60 s over the full band, 25 and 19 observations,
                # discarded entirely for 23 and 27 overflows.
                exclude_run(
                    connection,
                    run_id,
                    integrity_reason,
                    scope=EXCLUSION_SCOPE_NON_DETECTIONS,
                )
            finally:
                connection.close()
            job.emit(
                "measurements",
                "non-detections from this stop excluded from geolocation: " + integrity_reason,
            )

        job.emit("measurements", "matching observations against the site registry", progress=0.85)
        measurements = materialise_measurements(
            database_path=self.settings.database_path,
            run_ids=[run_id],
            settings=MeasurementSettings(),
            scope=self._scope(),
        )
        summary = measurements["summary"]
        job.emit(
            "measurements",
            f"{summary['detections']} detection(s), {summary['non_detections']} non-detection(s), "
            f"{summary['not_covered']} outside the measured passband",
            progress=0.88,
        )

        # The recording has done its job: the observations are in SQLite. Only
        # now, and only after a SUCCESSFUL survey, is it eligible for deletion.
        retention = enforce_retention(
            self.settings.recordings_dir,
            keep=self.settings.keep_recordings,
            reason=f"survey {run_id} completed",
        )
        if retention["deleted_count"]:
            job.emit(
                "measurements",
                f"freed {retention['freed_gib']:.2f} GiB by discarding "
                f"{retention['deleted_count']} analysed recording(s)",
            )

        solve_report: dict[str, Any] | None = None
        if solve:
            job.check_cancelled()
            job.emit("solve", "re-solving every site with the new evidence", progress=0.90)
            solve_report = self._solve(
                job, progress_from=0.90, progress_to=0.99, settings=self.field_solve_settings()
            )

        return {
            "run_id": run_id,
            "recording": manifest["wav_path"],
            "capture": {
                "complete": manifest["complete"],
                "timed_out": manifest["timed_out"],
                "overflow_count": manifest["overflow_count"],
                "actual_duration_seconds": manifest["actual_duration_seconds"],
            },
            "survey": survey,
            "measurements": summary,
            "excluded_from_geolocation": integrity_reason or None,
            "retention": retention,
            "disk": self.disk(),
            "solve": (
                {
                    "solve_batch_id": solve_report["solve_batch_id"],
                    "solutions": solve_report["solutions"],
                }
                if solve_report
                else None
            ),
            "elapsed_seconds": time.time() - started,
        }

    def start_analysis(
        self, payload: dict[str, Any], view: ViewScope = CURRENT_VIEW
    ) -> Job:
        """Run the survey and geolocation chain on a recording already on disk.

        Also the way the whole chain can be exercised without an SDR
        attached, which matters because the field app must be verifiable
        before anyone drives anywhere with it.
        """
        refuse_if_read_only(view, "analysing a recording", self.settings.capture_campaign_id)
        self.refuse_if_campaign_closed("analysing a recording")
        recording = Path(str(payload.get("recording", ""))).expanduser()
        if not recording.is_file():
            raise ValueError(f"no such recording: {recording}")
        position = self.get_position()
        if position.get("latitude") is None:
            raise ValueError("mark your position on the map before analysing a recording")
        moment = datetime.now(UTC)
        label = str(payload.get("label") or position.get("label") or "").strip()
        stop_id = slugify(label, f"stop_{moment.strftime('%Y%m%d_%H%M%S')}")
        run_id = str(payload.get("run_id") or f"{moment.strftime('%Y%m%d_%H%M%S')}_{stop_id}")
        band = str(payload.get("band") or self.settings.band)
        solve = bool(payload.get("solve", self.settings.solve_after_capture))

        def work(job: Job) -> dict[str, Any]:
            job.emit("survey", "discovering RF observations", progress=0.1)
            survey = run_survey(
                recording,
                Path(self.settings.output_root).expanduser().resolve() / run_id,
                band=band,
                site=self.settings.site_profile,
                run_id=run_id,
                database_path=self.settings.database_path,
                profile_base_dir=self.settings.profile_base_dir,
                gps_latitude=position["latitude"],
                gps_longitude=position["longitude"],
                gps_accuracy_m=position.get("accuracy_m"),
                gps_source=position.get("source", "user"),
                gps_fetched_at_utc=position.get("set_at"),
                site_id_override=stop_id,
                site_label_override=label or stop_id,
                campaign_id=self.settings.capture_campaign_id,
                # `hardware` is left unset on purpose: `run_survey` looks
                # for this recording's own capture report itself, so a
                # file analysed here and the same file analysed by
                # `survey run` get one answer rather than two.
            )
            job.check_cancelled()
            job.emit("measurements", "matching against the site registry", progress=0.7)
            measurements = materialise_measurements(
                database_path=self.settings.database_path,
                run_ids=[run_id],
                scope=self._scope(),
            )
            solve_report = None
            if solve:
                job.emit("solve", "re-solving every site", progress=0.8)
                solve_report = self._solve(
                    job, progress_from=0.8, progress_to=0.99, settings=self.field_solve_settings()
                )
            return {
                "run_id": run_id,
                "survey": survey,
                "measurements": measurements["summary"],
                "solve": (
                    {
                        "solve_batch_id": solve_report["solve_batch_id"],
                        "solutions": solve_report["solutions"],
                    }
                    if solve_report
                    else None
                ),
            }

        return self.jobs.submit(kind="analyse", label=f"analyse {recording.name}", work=work)

    # -- live (moving) survey ---------------------------------------------

    def push_live_position(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Accept one fix from the phone's GPS.

        Held in memory rather than written to `position.json`: fixes arrive
        about once a second, and the marked position is a deliberate act the
        operator performs for a stationary stop. Conflating the two would
        overwrite that mark hundreds of times a drive.

        The timestamp is taken HERE, on the receiving side, from the same
        monotonic clock the live session reads. A phone's own clock can be
        wrong by hours, and staleness -- the one check that stops a
        measurement being placed where the receiver used to be -- has to be
        measured against something that cannot jump.

        What the phone CAN say reliably is how old the fix already was when
        it sent it: `fix_age_s`, the difference between two readings of the
        phone's own clock (now, and the fix's timestamp), which cancels any
        offset that clock has. The fix is backdated by that age on arrival
        (Phase 8, Stage 3.2). Without it, a location provider that repeats
        its last fix -- common on Android and iOS when no new one is ready --
        looked fresh on every POST, and a drive kept placing measurements at
        a spot it had left. A repeated fix now ages as it should and goes
        stale on the same clock as everything else. A phone that does not
        send the field is treated as before.
        """
        try:
            latitude = float(payload["latitude"])
            longitude = float(payload["longitude"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("latitude and longitude are required numbers") from exc
        if not -90.0 <= latitude <= 90.0 or not -180.0 <= longitude <= 180.0:
            raise ValueError("latitude or longitude is out of range")
        if self._gnss_has_fresh_fix():
            # The Pi's own receiver is in charge while it has a fix. Answered,
            # not refused: the phone keeps posting harmlessly, and takes over
            # by itself if the USB receiver loses its fix.
            with self._live_lock:
                running = self._live_job_id
                bins = len(self._live_bins)
            return {"accepted": False, "ignored": "usb_gnss_in_use",
                    "fix_count": self._live_fix_count,
                    "drive_running": running is not None, "bins": bins}
        accuracy = payload.get("accuracy_m")
        speed = payload.get("speed_mps")
        return self._store_live_fix(
            latitude,
            longitude,
            accuracy_m=float(accuracy) if accuracy is not None else None,
            speed_mps=float(speed) if speed is not None else None,
            source="phone",
            fix_age_s=_fix_age_seconds(payload.get("fix_age_s")),
        )

    def _store_live_fix(
        self,
        latitude: float,
        longitude: float,
        *,
        accuracy_m: float | None,
        speed_mps: float | None,
        source: str,
        fix_age_s: float | None = None,
    ) -> dict[str, Any]:
        age = fix_age_s or 0.0
        fix = Position(
            latitude=latitude,
            longitude=longitude,
            accuracy_m=accuracy_m,
            at=time.monotonic() - age,
        )
        point = {
            "latitude": latitude,
            "longitude": longitude,
            "accuracy_m": fix.accuracy_m,
            "speed_mps": speed_mps,
            "source": source,
            "at": datetime.now(UTC).isoformat(),
            # None means the sender did not say, which is not the same as 0.
            "fix_age_s": fix_age_s,
        }
        with self._live_lock:
            self._live_fix = fix
            self._live_fix_source = source
            self._live_fix_wall = point["at"]
            self._live_fix_count += 1
            self._live_trail.append(point)
            if len(self._live_trail) > _LIVE_TRAIL_LIMIT:
                del self._live_trail[: len(self._live_trail) - _LIVE_TRAIL_LIMIT]
            running = self._live_job_id
            bins = len(self._live_bins)
        stale = age > self.settings.live_max_position_age_seconds
        return {"accepted": True, "fix_count": self._live_fix_count,
                "drive_running": running is not None, "bins": bins,
                "fix_age_s": fix_age_s, "stale": stale}

    def _accept_gnss_fix(self, fix: GnssFix) -> None:
        """A fix from the Pi's own receiver, on the reader's thread.

        Timestamped on arrival by `_store_live_fix`, on this machine's
        monotonic clock -- the GNSS time-of-day is correct but is not the
        clock the live session measures staleness against.
        """
        if not (-90.0 <= fix.latitude <= 90.0 and -180.0 <= fix.longitude <= 180.0):
            return
        self._store_live_fix(
            fix.latitude,
            fix.longitude,
            accuracy_m=fix.accuracy_m,
            speed_mps=fix.speed_mps,
            source=GNSS_SOURCE_USB,
        )

    def _gnss_has_fresh_fix(self) -> bool:
        if self._gnss is None:
            return False
        with self._live_lock:
            fix, source = self._live_fix, self._live_fix_source
        if fix is None or source != GNSS_SOURCE_USB:
            return False
        return time.monotonic() - fix.at <= self.settings.live_max_position_age_seconds

    def gnss_status(self) -> dict[str, Any] | None:
        """The Pi's GNSS receiver as the operator needs to see it, or None."""
        return self._gnss.status() if self._gnss is not None else None

    def _live_position(self) -> Position | None:
        with self._live_lock:
            return self._live_fix

    def live_position_age_seconds(self) -> float | None:
        with self._live_lock:
            fix = self._live_fix
        return None if fix is None else max(0.0, time.monotonic() - fix.at)

    def live_settings(self, payload: dict[str, Any] | None = None) -> LiveSettings:
        """The live configuration actually in force, overrides applied."""
        given = payload or {}
        anchor = self.settings.live_anchor or self.settings.map_center
        settings = LiveSettings(
            band=str(given.get("band") or self.settings.band),
            site_id=self.settings.site_profile,
            campaign_id=self.settings.capture_campaign_id,
            center_frequency_hz=float(
                given.get("center_frequency_hz", self.settings.center_frequency_hz)
            ),
            sample_rate_hz=float(given.get("sample_rate_hz", self.settings.sample_rate_hz)),
            if_gain_reduction_db=float(
                given.get("if_gain_reduction_db", self.settings.if_gain_reduction_db)
            ),
            lna_state=int(given.get("lna_state", self.settings.lna_state)),
            driver=self.settings.driver,
            window_seconds=float(given.get("window_seconds", self.settings.live_window_seconds)),
            bin_size_m=float(given.get("bin_size_m", self.settings.live_bin_size_m)),
            grid_anchor_latitude=float(given.get("anchor_latitude", anchor[0])),
            grid_anchor_longitude=float(given.get("anchor_longitude", anchor[1])),
            min_windows_per_bin=int(
                given.get("min_windows_per_bin", self.settings.live_min_windows_per_bin)
            ),
            max_windows_per_bin=int(
                given.get("max_windows_per_bin", self.settings.live_max_windows_per_bin)
            ),
            max_position_age_seconds=float(
                given.get("max_position_age_seconds", self.settings.live_max_position_age_seconds)
            ),
            adaptive_bin_size=bool(
                given.get("adaptive_bin_size", self.settings.live_adaptive_bins)
            ),
            # A Locate drive spreads its windows over each bin's span, as
            # Phase 8 Stage 3.3 recommends for field drives; every other
            # drive keeps the configured default.
            spread_windows_over_bin=bool(
                given.get(
                    "spread_windows_over_bin",
                    True if self.locate_active() is not None
                    else self.settings.live_spread_windows_over_bin,
                )
            ),
            fft_size=int(given.get("fft_size", self.settings.live_fft_size)),
            frames_per_window=int(
                given.get("frames_per_window", self.settings.live_frames_per_window)
            ),
        )
        # A Locate target declared intermittent is also followed sample by
        # sample (`survey.burst`): the drive then hears bursts the spectrum's
        # frames miss, reads the level while the target is on, and learns the
        # pattern instead of being told it. Every other drive is unchanged.
        #
        # So is every frequency of a target declared on several (a trunked
        # site's repeaters), however it is declared: each of them is bursty
        # on its own, whatever the site is as a whole.
        target = self.locate_active()
        further = (
            [float(each) for each in target.get("further_frequencies_hz") or ()]
            if target is not None else []
        )
        if target is not None and (target.get("emission") == "intermittent" or further):
            settings.burst_frequency_hz = float(target["frequency_hz"])
            settings.burst_bandwidth_hz = float(target.get("channel_bandwidth_hz") or 12_500.0)
            settings.burst_further_frequencies_hz = tuple(further)
        settings.validate()
        return settings

    def live_status(self) -> dict[str, Any]:
        job = self.jobs.get(self._live_job_id) if self._live_job_id else None
        if job is None or job.is_terminal():
            # The registry, not the remembered id, is the authority on what is
            # running. The id is recorded after `submit` has already started
            # the thread, so the first bin of a drive can land before it is
            # set -- and the phone would be told, for that moment, that the
            # drive it just started is not running.
            active = self.jobs.active_job()
            if active is not None and active.kind == "live":
                job = active
                self._live_job_id = active.job_id
        running = job is not None and not job.is_terminal()
        with self._live_lock:
            payload = {
                "running": running,
                "job_id": self._live_job_id,
                "stats": dict(self._live_stats),
                "bins": list(self._live_bins[-_LIVE_BIN_LIMIT:]),
                "bin_count": len(self._live_bins),
                "trail": list(self._live_trail[-_LIVE_TRAIL_LIMIT:]),
                "fix_count": self._live_fix_count,
                "last_fix_utc": self._live_fix_wall,
                "solving": self._live_solving,
                "last_solve": self._live_last_solve,
            }
            session = self._live_session if running else None
            payload["hold"] = {
                "active": bool(session is not None and session.stats.hold_active),
                "seconds_left": round(session.stats.hold_seconds_left, 1) if session else 0.0,
                "requested": self._live_hold_request is not None,
                "holds_written": session.stats.holds_written if session else 0,
            }
            payload["pull_over"] = self._pull_over_hint(running)
            payload["target"] = self._live_target_status()
        payload["position_age_seconds"] = self.live_position_age_seconds()
        with self._live_lock:
            payload["position_source"] = self._live_fix_source
        payload["gnss"] = self.gnss_status()
        payload["job"] = job.snapshot() if job is not None else None
        return payload

    def _live_target_status(self) -> dict[str, Any] | None:
        """The Locate target's line on the drive HUD. Caller holds `_live_lock`."""
        target = self._live_target
        if target is None:
            return None
        last = next(
            (entry.get("target") for entry in reversed(self._live_bins) if "target" in entry),
            None,
        )
        return {**target, **self._live_target_counts, "last_bin": last}

    def _pull_over_hint(self, running: bool) -> dict[str, Any]:
        """Whether the last bin suggests a longer, stationary measurement here.

        A drive bin integrates for ten seconds; a stop can integrate for
        sixty. A channel that missed the detection gate by a little in most
        of a bin's windows is one that a stop would probably turn into a
        detection -- and if that channel is a registry site's control channel,
        the stop is worth making. Said as a hint, never acted on: the operator
        decides whether this is a place a car can stop.
        """
        empty = {"suggest": False, "sites": [], "channels": 0, "bin": None, "reason": ""}
        if not running or not self._live_bins:
            return empty
        latest = self._live_bins[-1]
        if latest.get("kind") == "hold" or (self._live_session and self._live_session.stats.hold_active):
            return {**empty, "reason": "a stationary measurement was just taken here"}
        near = latest.get("near_threshold") or []
        if not near:
            return empty
        sites: dict[str, float] = {}
        target = self._live_target
        for entry in near:
            frequency = float(entry["frequency_hz"])
            for cc_hz, site_key in self._live_cc_index:
                if abs(cc_hz - frequency) <= self._live_cc_tolerance_hz:
                    sites[site_key] = max(sites.get(site_key, -99.0), float(entry["p95_snr_db"]))
            # The Locate target counts like a registry control channel: it is
            # the one channel this drive exists to measure. Not when the bin
            # already heard it -- a followed channel's bursts can be heard
            # while the averaged spectrum sits just under its gate, and
            # "stop here to hear it" would then be said of something heard.
            if (latest.get("target") or {}).get("heard"):
                continue
            if target is not None and any(
                abs(each - frequency) <= target["tolerance_hz"]
                for each in _target_frequencies(target)
            ):
                key = str(target["emitter_key"])
                sites[key] = max(sites.get(key, -99.0), float(entry["p95_snr_db"]))
        if not sites:
            return {**empty, "channels": len(near),
                    "reason": f"{len(near)} channel(s) near threshold, none a registry control channel"}
        return {
            "suggest": True,
            "sites": [{"site_key": key, "p95_snr_db": db} for key, db in sorted(sites.items())],
            "channels": len(near),
            "bin": latest.get("survey_run_id"),
            "reason": (
                f"{len(sites)} registry site(s) sat just under the detection gate in the last bin; "
                "a 60 s stationary measurement here would probably hear them"
            ),
        }

    def request_live_hold(
        self, payload: dict[str, Any], view: ViewScope = CURRENT_VIEW
    ) -> dict[str, Any]:
        """Ask the running drive to stop binning and integrate here.

        Bounded to 10-300 s: shorter than ten is no better than the drive bin
        it replaces, longer than five minutes is a stationary stop that should
        be recorded as one. Takes effect at the next window boundary, so it is
        never more than a second late.
        """
        # A hold is not a pause: it routes through the same close path a
        # drive bin does and writes a `survey_runs` row, its observations
        # and its levels, under the campaign the drive is recording into.
        refuse_if_read_only(
            view, "holding for a stationary measurement", self.settings.capture_campaign_id
        )
        self.refuse_if_campaign_closed("holding for a stationary measurement")
        job = self.jobs.active_job()
        if job is None or job.kind != "live":
            raise ValueError("no drive is running; a hold only makes sense mid-drive")
        seconds = float(payload.get("seconds", 60.0) or 60.0)
        seconds = max(10.0, min(300.0, seconds))
        with self._live_lock:
            session = self._live_session
            if session is not None and session.stats.hold_active:
                return {"accepted": False, "seconds": seconds, "reason": "a hold is already running"}
            self._live_hold_request = seconds
        return {"accepted": True, "seconds": seconds, "reason": ""}

    def _take_hold_request(self) -> float | None:
        with self._live_lock:
            wanted, self._live_hold_request = self._live_hold_request, None
        return wanted

    def start_live(
        self, payload: dict[str, Any], view: ViewScope = CURRENT_VIEW
    ) -> Job:
        """Begin a moving survey. Nothing is recorded; bins are written as
        they complete, so an interrupted drive has already contributed
        everything it measured."""
        refuse_if_read_only(view, "starting a drive", self.settings.capture_campaign_id)
        self.refuse_if_campaign_closed("starting a drive")
        self._refuse_locate_override(payload, "starting a drive", _LOCATE_PINNED_ALL)
        if not self.settings.allow_capture:
            raise RuntimeError("captures are disabled on this server (--no-capture)")
        running = self.jobs.active_job()
        if running is not None:
            raise RuntimeError(
                f"a {running.kind} job is already running "
                f"({running.stage or 'starting'}: {running.message or 'no detail yet'}); "
                "wait for it to finish or cancel it first"
            )

        # A drive with no GPS is not a degraded drive, it is no drive at all:
        # every window would be dropped for want of a position. Refused here,
        # before the SDR is opened, rather than discovered as a session that
        # ran for ten minutes and wrote nothing.
        age = self.live_position_age_seconds()
        limit = self.settings.live_max_position_age_seconds
        if age is None:
            if self._gnss is not None:
                gnss = self._gnss.status()
                raise ValueError(
                    f"no GPS fix has arrived yet: the USB GPS is {gnss['state']}"
                    + (f" ({gnss['error']})" if gnss["error"] else "")
                    + "; give it a clear view of the sky, or share the phone's location"
                )
            raise ValueError(
                "no GPS fix has arrived yet; start location sharing in the browser first "
                "(it needs HTTPS -- run the app with --tls)"
            )
        if age > limit * 2:
            raise ValueError(
                f"the last GPS fix is {age:.0f} s old, older than the {limit:.0f} s a window "
                "may be tagged with; check location sharing is still on"
            )

        live = self.live_settings(payload)
        # Same transition lock as start_capture(): held from before
        # require_device_ready() is even called through submit() below, so
        # a concurrent Rescan can never land between the readiness check
        # succeeding and this drive actually claiming the device.
        with self._device_transition_lock:
            self.require_device_ready()
            # From here, the device also counts as held for display
            # purposes: profile resolution and the registry read below sit
            # between "confirmed ready" and the drive actually claiming it.
            with self._claiming_device():
                try:
                    band = resolve_band_profile(live.band, base_dir=self.settings.profile_base_dir)
                    site_profile = resolve_site_profile(
                        self.settings.site_profile, base_dir=self.settings.profile_base_dir
                    )
                except (ProfileError, FileNotFoundError, OSError) as exc:
                    raise ValueError(f"profile could not be resolved: {exc}") from exc

                max_seconds = float(payload.get("max_seconds") or self.settings.live_max_seconds)
                # Zero means "only when asked". Kept as zero rather than
                # clamped to one, or the default would silently become
                # "solve after every bin".
                solve_every = max(0, int(
                    payload.get("solve_every_bins", self.settings.live_solve_every_bins) or 0
                ))
                session_id = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")

                # Cleared BEFORE the job is submitted, because submitting
                # starts the thread: clearing afterwards could wipe the
                # first bins of the drive that is already running.
                # Registry control channels for naming near-threshold
                # hints. Read once here: the registry does not change
                # mid-drive and the phone polls status every couple of
                # seconds.
                registry = connect_geo_database(Path(self.settings.database_path))
                try:
                    cc_index = [
                        (float(channel["frequency_hz"]), str(site_row["site_key"]))
                        for site_row in list_sites(registry)
                        for channel in site_row.get("channels", [])
                    ]
                finally:
                    registry.close()

                with self._live_lock:
                    self._live_bins = []
                    self._live_pending_runs = []
                    self._live_stats = {}
                    self._live_last_solve = None
                    self._live_hold_request = None
                    self._live_cc_index = cc_index
                    self._live_cc_tolerance_hz = float(band.comparison.frequency_tolerance_hz)
                    # The Locate target this drive measures for, fixed for the
                    # drive: the target cannot change while a job runs.
                    target = self._locate_active
                    self._live_target = (
                        None if target is None else {
                            "emitter_key": target["emitter_key"],
                            "frequency_hz": float(target["frequency_hz"]),
                            "further_frequencies_hz": [
                                float(each)
                                for each in target.get("further_frequencies_hz") or ()
                            ],
                            "tolerance_hz": float(target["tolerance_hz"]),
                            "emission": target["emission"],
                        }
                    )
                    self._live_target_counts = {"heard": 0, "not_heard": 0}

                def work(job: Job) -> dict[str, Any]:
                    return self._run_live(
                        job,
                        live=live,
                        band=band,
                        site_profile=site_profile,
                        session_id=session_id,
                        max_seconds=max_seconds,
                        solve_every=solve_every,
                    )

                job = self.jobs.submit(
                    kind="live",
                    label=(
                        f"live drive at {live.center_frequency_hz / 1e6:.4f} MHz, "
                        f"{live.bin_size_m:.0f} m bins"
                    ),
                    work=work,
                )
                self._live_job_id = job.job_id
                return job

    def _run_live(
        self,
        job: Job,
        *,
        live: LiveSettings,
        band: Any,
        site_profile: SiteProfile,
        session_id: str,
        max_seconds: float,
        solve_every: int,
    ) -> dict[str, Any]:
        started = time.monotonic()
        job.emit(
            "live",
            f"streaming at {live.sample_rate_hz / 1e6:.2f} MS/s; drive on, "
            f"{live.bin_size_m:.0f} m bins",
            progress=0.02,
        )

        def on_bin(info: dict[str, Any]) -> None:
            with self._live_lock:
                target = self._live_target
                if target is not None:
                    info["target"] = _target_in_bin(info, target)
                    counts = self._live_target_counts
                    counts["heard" if info["target"]["heard"] else "not_heard"] += 1
                self._live_bins.append(info)
                self._live_pending_runs.append(info["survey_run_id"])
                written = len(self._live_bins)
            job.emit(
                "bin",
                f"bin {written} written at {info['latitude']:.5f}, {info['longitude']:.5f} "
                f"({info['observations']} observation(s))",
                progress=min(0.95, 0.02 + written / 200.0),
                extra={"bin": info},
            )
            if solve_every and written % solve_every == 0:
                self._start_live_solve(job)

        def stop() -> bool:
            if job.cancelled:
                return True
            return time.monotonic() - started >= max_seconds

        connection = connect_geo_database(Path(self.settings.database_path))
        # A background solve holds the write lock for short bursts while the
        # drive keeps writing bins. Five seconds -- the sqlite3 default --
        # is enough for that in principle and not enough to be sure; losing
        # the whole drive to one collision is not a trade worth taking.
        connection.execute("PRAGMA busy_timeout = 30000")
        session = LiveSession(
            session_id=session_id,
            settings=live,
            band=band,
            site=site_profile,
            database_path=self.settings.database_path,
            position_provider=self._live_position,
            on_bin=on_bin,
            hold_provider=self._take_hold_request,
        )
        with self._live_lock:
            self._live_session = session
        try:
            stats = session.run(stop=stop, connection=connection)
        finally:
            connection.close()
            with self._live_lock:
                self._live_session = None

        with self._live_lock:
            self._live_stats = stats.to_dict()
        job.emit(
            "live",
            f"drive finished: {stats.bins_written} bin(s) from "
            f"{stats.windows_recorded} window(s)",
            progress=0.96,
        )
        # The final solve runs in the job, not on a side thread: the stream
        # has stopped, so there is nothing left to starve, and the operator
        # is waiting to see the regions the drive just bought.
        pending = self._take_pending_runs()
        if pending:
            materialise_measurements(
                database_path=self.settings.database_path,
                run_ids=pending,
                scope=self._scope(),
            )
        with self._live_lock:
            locate_drive = self._live_target is not None
        if locate_drive:
            # A Locate drive is solved as an emitter, when the operator asks
            # (`request_locate_solve`). A Phase 7 site solve here would only
            # cost the Pi minutes for a map the Locate screen does not show.
            return {
                "session_id": session_id,
                "live": stats.to_dict(),
                "settings": live.to_dict(),
                "elapsed_seconds": round(time.monotonic() - started, 1),
                "solutions": 0,
            }
        report = self._solve(
            job, progress_from=0.96, progress_to=0.99,
            settings=self.field_solve_settings(),
        )
        return {
            "session_id": session_id,
            "live": stats.to_dict(),
            "settings": live.to_dict(),
            "elapsed_seconds": round(time.monotonic() - started, 1),
            "solutions": len(report["solutions"]),
        }

    # -- gain calibration --------------------------------------------------

    def calibration_targets(self, center_hz: float, sample_rate_hz: float) -> list[float]:
        """Registry frequencies this tuning can actually see.

        Reference data used only to say *which* channel's SNR to compare
        settings by -- it changes nothing about what the detector looks for.
        Kept inside the inner 80% of the capture, where `measure_block`
        reads, and off the DC spike at the tuned centre.
        """
        registry = connect_geo_database(Path(self.settings.database_path))
        try:
            frequencies = {
                float(channel["frequency_hz"])
                for site_row in list_sites(registry)
                for channel in site_row.get("channels", [])
                if channel.get("frequency_hz") is not None
            }
        finally:
            registry.close()
        half = 0.4 * sample_rate_hz
        return sorted(
            value for value in frequencies
            if 12_500.0 <= abs(value - center_hz) <= half
        )

    def start_gain_calibration(
        self, payload: dict[str, Any], view: ViewScope = CURRENT_VIEW
    ) -> Job:
        """Step the receiver through a gain ladder and choose a fixed gain.

        Writes no survey run and no measurement. What it may change is the
        gain this server hands to the next stop or drive -- and only where
        that cannot mix two gains inside one campaign (`_apply_calibration`).
        """
        refuse_if_read_only(view, "calibrating gain", self.settings.capture_campaign_id)
        # The gain ladder starts from whatever LNA state it is given; only the
        # tuning is pinned here.
        self._refuse_locate_override(payload, "calibrating gain", _LOCATE_PINNED_TUNING)
        if not self.settings.allow_capture:
            raise RuntimeError("captures are disabled on this server (--no-capture)")
        running = self.jobs.active_job()
        if running is not None:
            raise RuntimeError(
                f"a {running.kind} job is already running "
                f"({running.stage or 'starting'}: {running.message or 'no detail yet'}); "
                "wait for it to finish or cancel it first"
            )
        center = float(payload.get("center_frequency_hz") or self.settings.center_frequency_hz)
        rate = float(payload.get("sample_rate_hz") or self.settings.sample_rate_hz)
        lna = payload.get("lna_state")
        current_lna = int(lna) if lna is not None else int(self.settings.lna_state)
        given = payload.get("target_frequencies_hz")
        if given:
            targets = [float(value) for value in given]
        else:
            targets = self._locate_calibration_targets(center, rate)
            if not targets:
                targets = self.calibration_targets(center, rate)

        with self._device_transition_lock:
            self.require_device_ready()
            with self._claiming_device():

                def work(job: Job) -> dict[str, Any]:
                    return self._run_gain_calibration(
                        job, center_hz=center, sample_rate_hz=rate,
                        targets=targets, current_lna=current_lna,
                    )

                return self.jobs.submit(
                    kind="calibration",
                    label=f"gain calibration at {center / 1e6:.4f} MHz",
                    work=work,
                )

    def _run_gain_calibration(
        self,
        job: Job,
        *,
        center_hz: float,
        sample_rate_hz: float,
        targets: list[float],
        current_lna: int,
    ) -> dict[str, Any]:
        settings = CalibrationSettings()
        job.emit(
            "calibrate",
            "stay still: stepping the receiver through "
            f"{len(settings.ladder(current_lna))} gain settings"
            + (f", judging by {len(targets)} target channel(s)" if targets else
               ", judging by the noise floor (no target channel in this tuning)"),
            progress=0.01,
        )

        def progress(done: int, total: int, step: StepMeasurement) -> None:
            if step.error:
                detail = f"skipped ({step.error})"
            else:
                snr = step.best_target_snr_db()
                detail = (
                    f"peak {step.peak_dbfs:.1f} dBFS"
                    + (" CLIPPING" if step.clip_fraction else "")
                    + f", floor {step.noise_floor_db:.1f} dB"
                    + (f", target SNR {snr:.1f} dB" if snr is not None else "")
                )
            job.emit(
                "calibrate",
                f"step {done}/{total}: LNA {step.lna_state}, IFGR "
                f"{step.if_gain_reduction_db:g} dB -- {detail}",
                progress=0.02 + 0.93 * done / total,
                extra={"step": step.to_dict()},
            )

        base = DeviceSettings(
            driver=self.settings.driver,
            sample_rate_hz=sample_rate_hz,
            center_frequency_hz=center_hz,
            if_gain_reduction_db=float(self.settings.if_gain_reduction_db),
            lna_state=current_lna,
        )
        try:
            result = run_calibration(
                self.calibration_device_factory(),
                base,
                targets_hz=targets,
                current_lna_state=current_lna,
                settings=settings,
                progress=progress,
                cancelled=lambda: job.cancelled,
            )
        except CalibrationCancelled as exc:
            raise JobCancelled("gain calibration cancelled; the gain was not changed") from exc

        report = result.to_dict()
        applied, apply_reason = self._apply_calibration(result.status, result.recommended)
        report["applied"] = applied
        report["apply_reason"] = apply_reason
        report["campaign_id"] = self.settings.capture_campaign_id
        report["in_force"] = {
            "if_gain_reduction_db": self.settings.if_gain_reduction_db,
            "lna_state": self.settings.lna_state,
            "origin": self.gain_origin,
        }
        recommended = result.recommended
        usable = recommended is not None and result.status == CALIBRATION_OK
        report["site_profile_yaml"] = (
            f"gain_mode: manual\ngain: {recommended.if_gain_reduction_db:g}\n"
            f"lna_state: {recommended.lna_state}\n"
            if usable else None
        )
        # Where the gain has to be written to survive a restart. A hardware
        # profile outranks the site profile at startup (cli_web), so when the
        # campaign names one, editing the site profile would change nothing
        # and the next restart would quietly bring the old gain back.
        hardware = self.settings.hardware_profile
        report["persist_to"] = (
            {"kind": "hardware_profile", "profile": hardware,
             "yaml": (f"gain_mode: manual\nif_gain_reduction_db: "
                      f"{recommended.if_gain_reduction_db:g}\nlna_state: {recommended.lna_state}\n")}
            if usable and hardware else
            {"kind": "site_profile", "profile": self.settings.site_profile,
             "yaml": report["site_profile_yaml"]}
            if usable else None
        )
        directory = Path(self.settings.output_root).expanduser().resolve() / "calibration"
        directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        path = directory / f"gain_{stamp}.json"
        path.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
        report["report_path"] = str(path)
        if applied and usable:
            report["locate_target"] = self._remember_locate_gain(str(path))
        with self._live_lock:
            self._last_calibration = report
        if recommended is not None:
            job.emit(
                "calibrate",
                f"recommended IF gain reduction {recommended.if_gain_reduction_db:g} dB, "
                f"LNA state {recommended.lna_state} -- "
                + ("applied" if applied else "NOT applied")
                + f": {apply_reason}",
                progress=0.99,
            )
        return report

    def _apply_calibration(self, status: str, recommended: Any) -> tuple[bool, str]:
        """Put a calibrated gain in force, unless that would mix gains.

        The method compares levels between places, so a campaign is only
        meaningful at one gain. Changing it is therefore allowed only while
        the campaign being written holds no runs yet; otherwise the result is
        kept as a recommendation and the operator decides (a new campaign, or
        the site profile edited by hand).
        """
        if status != CALIBRATION_OK or recommended is None:
            return False, "the calibration did not produce a usable setting"
        current = (float(self.settings.if_gain_reduction_db), int(self.settings.lna_state))
        wanted = (float(recommended.if_gain_reduction_db), int(recommended.lna_state))
        if current == wanted:
            return True, "the gain in force is already this setting"
        campaign = self.settings.capture_campaign_id
        with self._reading(None) as reader:
            if campaign is None:
                row = reader.execute(
                    "SELECT COUNT(*) AS n FROM survey_runs WHERE campaign_id IS NULL"
                ).fetchone()
            else:
                row = reader.execute(
                    "SELECT COUNT(*) AS n FROM survey_runs WHERE campaign_id = ?", (campaign,)
                ).fetchone()
        runs = int(row["n"]) if row is not None else 0
        if runs:
            where = f"campaign {campaign!r}" if campaign else "the unassigned runs"
            return False, (
                f"{where} already holds {runs} run(s) at IF gain reduction {current[0]:g} dB, "
                f"LNA state {current[1]}; measuring the rest at another gain would make their "
                "levels incomparable. Start a new campaign to use this setting"
            )
        self.settings.if_gain_reduction_db = wanted[0]
        self.settings.lna_state = wanted[1]
        self.gain_origin = f"calibration {datetime.now(UTC).isoformat(timespec='seconds')}"
        return True, "the campaign has no runs yet, so the new gain applies to everything in it"

    def last_calibration(self) -> dict[str, Any] | None:
        with self._live_lock:
            return self._last_calibration

    # -- Locate (Phase 8 field app) ---------------------------------------
    #
    # A frequency becomes a target with its own tuning, band profile, campaign
    # and gain (geo/locate.py). Choosing one points every later write of this
    # process at that campaign; everything else -- captures, drives, solves --
    # runs through the same code as before, reading the settings it always
    # read. See docs/phase8-field-app-locate.md, section 4.

    @contextlib.contextmanager
    def _locate_connection(self) -> Any:
        connection = connect_locate_database(Path(self.settings.database_path))
        try:
            yield connection
        finally:
            connection.close()

    def locate_active(self) -> dict[str, Any] | None:
        with self._live_lock:
            return dict(self._locate_active) if self._locate_active else None

    def locate_targets(self) -> dict[str, Any]:
        """Recent targets, most recently chosen first, and the one in force.

        The active target is re-read rather than returned as it was when it
        was chosen: its run count (which locks its tuning) and its calibration
        move while it is in force.
        """
        active = self.locate_active()
        with self._locate_connection() as connection:
            targets = list_targets(connection)
            if active is not None:
                fresh = next(
                    (row for row in targets if row["campaign_id"] == active["campaign_id"]),
                    None,
                )
                if fresh is None:
                    try:
                        fresh = describe_target(connection, active["campaign_id"])
                    except LocateError:
                        # Its emitter was removed from the command line; the
                        # listing must still answer. Choosing the frequency
                        # again declares it afresh and resumes the campaign.
                        fresh = None
                active = fresh
        if active is not None:
            with self._live_lock:
                if self._locate_active and self._locate_active["campaign_id"] == active[
                    "campaign_id"
                ]:
                    self._locate_active = active
        return {"active": active, "targets": targets}

    def select_locate_target(
        self, payload: dict[str, Any], view: ViewScope = CURRENT_VIEW
    ) -> dict[str, Any]:
        """Choose the frequency to locate, and switch this process to its campaign.

        The write campaign is otherwise fixed for the life of the process, on
        purpose, so the switch is held to the moments it cannot split a
        measurement: no job may be running, and it happens under the same
        device-transition lock a capture or drive start takes, so neither can
        start halfway through it. A drive or capture started afterwards reads
        the new campaign, tuning, band profile and gain from the settings, as
        it always has.

        A deployment bound to a project works the same way. Its database
        binding is untouched -- the process still opens only the claimed file
        -- but a Locate campaign has no manifest under the project: the
        service cannot write one (`/etc` is read-only to it, ProtectSystem),
        and it does not need one, because `locate_targets` pins exactly what a
        manifest would (tuning, band profile, gain, bandwidth). `/api/state`
        names the target in `scope.locate_target`, and `fieldctl` explains the
        switch rather than calling it a missed restart.
        """
        refuse_if_read_only(view, "choosing a target", self.settings.capture_campaign_id)
        if payload.get("frequency_hz") is not None:
            frequency_hz = float(payload["frequency_hz"])
        elif payload.get("frequency_mhz") is not None:
            frequency_hz = float(payload["frequency_mhz"]) * 1e6
        else:
            raise ValueError("give the frequency to locate as frequency_mhz")

        with self._device_transition_lock:
            running = self.jobs.active_job()
            if running is not None:
                raise RuntimeError(
                    f"a {running.kind} job is running ({running.stage or 'starting'}); the "
                    "target can only change between measurements -- stop it first"
                )
            with self._locate_connection() as connection:
                target = prepare_target(
                    connection,
                    frequency_hz=frequency_hz,
                    output_root=self.settings.output_root,
                    gain_in_force=(
                        float(self.settings.if_gain_reduction_db), int(self.settings.lna_state)
                    ),
                    payload=payload,
                )
            self._apply_locate_target(target)
        return {"active": self.locate_active()}

    def _apply_locate_target(self, target: dict[str, Any]) -> None:
        """Point the settings every later write reads at this target."""
        tuning, gain = target["tuning"], target["gain"]
        self.settings.campaign_id = target["campaign_id"]
        self.settings.band = target["band_profile_path"]
        self.settings.center_frequency_hz = float(tuning["center_frequency_hz"])
        self.settings.sample_rate_hz = float(tuning["sample_rate_hz"])
        self.settings.if_gain_reduction_db = float(gain["if_gain_reduction_db"])
        self.settings.lna_state = int(gain["lna_state"])
        self.gain_origin = (
            f"Locate target {target['emitter_key']}: "
            + (f"calibrated {gain['calibrated_at_utc']}" if gain["calibrated_at_utc"]
               else "the gain in force when its campaign was opened")
        )
        with self._live_lock:
            self._locate_active = target
            # What the map draws for a drive belongs to the campaign it was
            # measured in; the database keeps all of it.
            self._live_bins = []
            self._live_pending_runs = []
            self._live_stats = {}
            self._live_last_solve = None
            self._live_target = None
            self._live_target_counts = {"heard": 0, "not_heard": 0}
            self._locate_result = None

    def _locate_target_for(self, campaign_id: str | None) -> str | None:
        with self._live_lock:
            active = self._locate_active
        if active is None or campaign_id is None or active["campaign_id"] != campaign_id:
            return None
        return str(active["emitter_key"])

    def locate_state(self) -> dict[str, Any]:
        """The small Locate block of `/api/state`; the regions are on `/api/locate/result`."""
        with self._live_lock:
            result = self._locate_result
            return {
                "active": dict(self._locate_active) if self._locate_active else None,
                "solving": self._locate_solving,
                "solved_at_utc": result["solved_at_utc"] if result else None,
            }

    def _locate_solve_settings(self) -> SolveSettings:
        """The field grid, with the emitter default for shared shadowing."""
        return replace(
            self.field_solve_settings(), shadowing_correlation_m=EMITTER_SHADOWING_CORRELATION_M
        )

    def request_locate_solve(self, view: ViewScope = CURRENT_VIEW) -> dict[str, Any]:
        """Solve the active target now, on the operator's word.

        During a drive it runs on a side thread, exactly as `request_live_solve`
        does, so the SDR keeps being read; otherwise it is an ordinary job.
        Either way it is `solve_emitters` for this one target and its campaign,
        with the plan, and nothing else.
        """
        refuse_if_read_only(view, "solving", self.settings.capture_campaign_id)
        active = self.locate_active()
        if active is None:
            raise ValueError("choose a frequency to locate first")
        with self._live_lock:
            if self._locate_solving:
                return {"started": False, "reason": "a solve is already running"}
            self._locate_solving = True
        try:
            running = self.jobs.active_job()
            if running is not None and running.kind == "live":
                threading.Thread(
                    target=self._locate_solve, args=(active, None),
                    name="locate-solve", daemon=True,
                ).start()
                return {"started": True, "during_drive": True, "job_id": None, "reason": ""}
            job = self.jobs.submit(
                kind="solve",
                label=f"locate {active['frequency_hz'] / 1e6:.6f} MHz",
                work=lambda job: self._locate_solve(active, job),
            )
        except BaseException:
            with self._live_lock:
                self._locate_solving = False
            raise
        return {"started": True, "during_drive": False, "job_id": job.job_id, "reason": ""}

    def _locate_solve(self, active: dict[str, Any], job: Job | None) -> dict[str, Any]:
        try:
            if job is not None:
                job.emit("solve", f"solving {active['emitter_key']}", progress=0.05)
            report = solve_emitters(
                database_path=self.settings.database_path,
                output_root=Path(self.settings.output_root).expanduser().resolve() / "emitters",
                emitter_keys=[active["emitter_key"]],
                scope=CampaignScope(active["campaign_id"]),
                settings=self._locate_solve_settings(),
                plan=True,
            )
            result = self._locate_result_from(active, report)
            with self._live_lock:
                self._locate_result = result
            if job is not None:
                job.emit("solve", f"status {result['solution']['status']}", progress=0.99)
            return result
        except Exception as exc:
            # Recorded either way: a failed solve must not leave the previous
            # region on screen as if it were this one.
            with self._live_lock:
                self._locate_result = {
                    "emitter_key": active["emitter_key"],
                    "campaign_id": active["campaign_id"],
                    "solved_at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
                    "error": f"{type(exc).__name__}: {exc}",
                    "solution": None, "regions": None, "plan": None,
                }
            if job is not None:
                raise
            # A side-thread solve has no job to fail; the drive must go on.
            return {}
        finally:
            with self._live_lock:
                self._locate_solving = False

    def _locate_result_from(
        self, active: dict[str, Any], report: dict[str, Any]
    ) -> dict[str, Any]:
        solution = report["solutions"][0]
        with self._locate_connection() as connection:
            stored = connection.execute(
                """
                SELECT s.geojson FROM emitter_solutions s
                JOIN emitter_targets t ON t.emitter_id = s.emitter_id
                WHERE s.solve_batch_id = ? AND t.emitter_key = ?
                """,
                (report["solve_batch_id"], active["emitter_key"]),
            ).fetchone()
        plan = report.get("plan") or {}
        mode = (solution.get("mode_latitude"), solution.get("mode_longitude"))
        stops = []
        for stop in plan.get("top_stops", []):
            entry = dict(stop)
            if mode[0] is not None and mode[1] is not None:
                # For a sentence like "measure north-east of the area": where
                # the stop lies as seen from the most likely cell.
                entry["bearing_from_mode_deg"] = round(
                    bearing_deg(mode[0], mode[1], stop["latitude"], stop["longitude"]), 1
                )
                entry["distance_from_mode_m"] = round(
                    haversine_m(mode[0], mode[1], stop["latitude"], stop["longitude"])
                )
            stops.append(entry)
        return {
            "emitter_key": active["emitter_key"],
            "campaign_id": active["campaign_id"],
            "solve_batch_id": report["solve_batch_id"],
            "solved_at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
            "error": None,
            "solution": solution,
            "regions": json.loads(stored["geojson"]) if stored is not None else None,
            "plan": {
                "status": plan.get("status"),
                "reason": plan.get("reason", ""),
                "top_stops": stops,
                "geojson": plan.get("geojson"),
            },
            "report_dir": report.get("output_dir"),
        }

    def locate_result(self) -> dict[str, Any]:
        """The last solve of the active target, or the last one stored for its campaign.

        After a restart there is no plan in memory, but the solution and its
        regions are in `emitter_solutions`, so the map is not empty.
        """
        active = self.locate_active()
        with self._live_lock:
            result = self._locate_result
            solving = self._locate_solving
        if active is None:
            return {"active": None, "solving": solving, "result": None}
        if result is None or result.get("campaign_id") != active["campaign_id"]:
            result = None
            with self._locate_connection() as connection:
                row = connection.execute(
                    """
                    SELECT s.* FROM emitter_solutions s
                    JOIN emitter_targets t ON t.emitter_id = s.emitter_id
                    WHERE t.emitter_key = ? AND s.campaign_id = ?
                    ORDER BY s.emitter_solution_id DESC LIMIT 1
                    """,
                    (active["emitter_key"], active["campaign_id"]),
                ).fetchone()
            if row is not None:
                stored = dict(row)
                result = {
                    "emitter_key": active["emitter_key"],
                    "campaign_id": active["campaign_id"],
                    "solve_batch_id": stored["solve_batch_id"],
                    "solved_at_utc": stored["solved_at"],
                    "error": None,
                    "solution": {
                        key: value for key, value in stored.items() if key != "geojson"
                    },
                    "regions": json.loads(stored["geojson"] or "{}") or None,
                    "plan": None,
                    "report_dir": None,
                }
        return {"active": active, "solving": solving, "result": result}

    def _refuse_locate_override(
        self, payload: dict[str, Any], action: str, keys: tuple[str, ...]
    ) -> None:
        """Refuse a request that names another tuning or gain than the target's.

        A Locate campaign is measured at one tuning and one gain; that is what
        makes its levels comparable. Every write reads them from the settings,
        but the classic page sends its own Record-tab values with each stop,
        drive and calibration -- and a classic page loaded before the target
        was chosen still holds the previous ones. Without this, one tap there
        would add measurements at another gain to the target's campaign.
        A request that names the same values, or none, is unaffected.
        """
        if self.locate_active() is None:
            return
        # The band profile is the target's too: detections under another
        # profile's thresholds are not comparable with the campaign's.
        band = payload.get("band")
        # (Captures and drives take a band; a calibration measures no channel.)
        if keys == _LOCATE_PINNED_ALL and band and str(band) != str(self.settings.band):
            raise ValueError(
                f"{action} is refused: the Locate target in force pins the band profile "
                f"{self.settings.band} for its campaign, and this request asked for {band}. "
                "The page was probably opened before the target was chosen; reload it"
            )
        current = {
            "center_frequency_hz": float(self.settings.center_frequency_hz),
            "sample_rate_hz": float(self.settings.sample_rate_hz),
            "if_gain_reduction_db": float(self.settings.if_gain_reduction_db),
            "lna_state": float(self.settings.lna_state),
        }
        for key in keys:
            if payload.get(key) is None:
                continue
            try:
                asked = float(payload[key])
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{key} must be a number") from exc
            # Hertz from a page multiply MHz by 1e6 in floating point.
            if abs(asked - current[key]) > (1.0 if key.endswith("_hz") else 1e-6):
                raise ValueError(
                    f"{action} is refused: the Locate target in force pins {key} at "
                    f"{current[key]:g} for its campaign, and this request asked for "
                    f"{asked:g}. The page was probably opened before the target was "
                    "chosen; reload it"
                )

    def _locate_calibration_targets(self, center_hz: float, sample_rate_hz: float) -> list[float]:
        """The active target, when this tuning can see it; else nothing."""
        active = self.locate_active()
        if active is None:
            return []
        return [
            frequency
            for frequency in _target_frequencies(active)
            if 12_500.0 <= abs(frequency - center_hz) <= 0.4 * sample_rate_hz
        ]

    def _remember_locate_gain(self, calibration_path: str) -> dict[str, Any] | None:
        """Store a gain just put in force against the active target's campaign.

        Only when the campaign being written is still that target's: a
        calibration started before a switch cannot land on another target.
        """
        active = self.locate_active()
        if active is None or active["campaign_id"] != self.settings.capture_campaign_id:
            return None
        with self._locate_connection() as connection:
            record_target_gain(
                connection,
                active["campaign_id"],
                if_gain_reduction_db=float(self.settings.if_gain_reduction_db),
                lna_state=int(self.settings.lna_state),
                calibration_path=calibration_path,
            )
            refreshed = prepare_target(
                connection,
                frequency_hz=float(active["frequency_hz"]),
                output_root=self.settings.output_root,
                gain_in_force=(
                    float(self.settings.if_gain_reduction_db), int(self.settings.lna_state)
                ),
            )
        with self._live_lock:
            self._locate_active = refreshed
        return refreshed

    def _take_pending_runs(self) -> list[str]:
        with self._live_lock:
            pending, self._live_pending_runs = self._live_pending_runs, []
        return pending

    def request_live_solve(self, view: ViewScope = CURRENT_VIEW) -> dict[str, Any]:
        """Solve now, on the operator's word, while the drive keeps running.

        The counterpart to `live_solve_every_bins = 0`: bins are written
        continuously whatever happens here, and this only decides when the
        map catches up with them.
        """
        refuse_if_read_only(view, "solving", self.settings.capture_campaign_id)
        job = self.jobs.active_job()
        if job is None or job.kind != "live":
            raise ValueError(
                "no drive is running; use the ordinary re-solve, which reads the same "
                "measurements"
            )
        with self._live_lock:
            already = self._live_solving
        if already:
            return {"started": False, "reason": "a solve is already running"}
        self._start_live_solve(job)
        return {"started": True, "reason": ""}

    def _start_live_solve(self, job: Job) -> None:
        """Re-solve on a side thread while the drive keeps streaming.

        Not inline: a field solve across a campaign's sites is seconds to
        minutes, and the SDR is not being read for any of it. A drive that
        paused to solve would lose that stretch of road outright. Overflows
        during the solve cost windows instead, which the binning absorbs --
        and a window stretched past its travel limit is dropped rather than
        smeared, so the failure mode is fewer bins, never misplaced ones.
        """
        with self._live_lock:
            if self._live_solving:
                # A solve slower than the interval must not stack; skipping
                # is right because the next one will include these bins too.
                return
            self._live_solving = True
        pending = self._take_pending_runs()

        def run() -> None:
            try:
                if pending:
                    materialise_measurements(
                        database_path=self.settings.database_path,
                        run_ids=pending,
                        scope=self._scope(),
                    )
                report = solve_all_sites(
                    database_path=self.settings.database_path,
                    output_root=self.settings.output_root,
                    settings=self.field_solve_settings(),
                    scope=self._scope(),
                )
                solved = sum(1 for row in report["solutions"] if row["status"] == "ok")
                with self._live_lock:
                    self._live_last_solve = {
                        "at": datetime.now(UTC).isoformat(),
                        "solved": solved,
                        "sites": len(report["solutions"]),
                    }
                job.emit(
                    "solve",
                    f"{solved} of {len(report['solutions'])} site(s) bounded",
                    extra={"live_solve": True},
                )
            except Exception as exc:  # noqa: BLE001 - a failed solve must not end the drive
                # The drive is the irreplaceable part: it is happening on a
                # road the operator is on now. A solve can be repeated at any
                # time from the same database, so its failure is reported and
                # the streaming continues.
                job.emit(
                    "solve",
                    f"background solve failed ({type(exc).__name__}: {exc}); "
                    "the drive continues and the bins are kept",
                    extra={"live_solve": True, "failed": True},
                )
            finally:
                with self._live_lock:
                    self._live_solving = False

        threading.Thread(target=run, name="live-solve", daemon=True).start()

    def field_solve_settings(self) -> SolveSettings:
        """Solve settings for the in-field pass: same model, coarser grid."""
        return SolveSettings(
            resolution_m=self.settings.solve_resolution_m,
            coarse_resolution_m=max(self.settings.solve_resolution_m * 3.0, 750.0),
            max_coarse_cells=self.settings.solve_max_cells,
            max_fine_cells=self.settings.solve_max_cells,
            target_fine_cells=max(self.settings.solve_max_cells // 3, 2_000),
        )

    def start_solve(
        self, payload: dict[str, Any], view: ViewScope = CURRENT_VIEW
    ) -> Job:
        refuse_if_read_only(view, "solving", self.settings.capture_campaign_id)
        rebuild = bool(payload.get("rebuild_measurements", False))
        # Read defaults off an instance, not the class: this dataclass uses
        # slots, so the class attributes are slot descriptors rather than
        # the default values.
        base = self.field_solve_settings() if payload.get("field", True) else SolveSettings()
        settings = SolveSettings(
            sigma_db=float(payload.get("sigma_db") or base.sigma_db),
            min_detections=int(payload.get("min_detections") or base.min_detections),
            resolution_m=base.resolution_m,
            coarse_resolution_m=base.coarse_resolution_m,
            max_coarse_cells=base.max_coarse_cells,
            max_fine_cells=base.max_fine_cells,
            target_fine_cells=base.target_fine_cells,
        )

        def work(job: Job) -> dict[str, Any]:
            if rebuild:
                job.emit("measurements", "rebuilding every run's measurements", progress=0.05)
                materialise_measurements(
                    database_path=self.settings.database_path, scope=self._scope()
                )
            return self._solve(job, progress_from=0.1, progress_to=0.99, settings=settings)

        return self.jobs.submit(kind="solve", label="re-solve all sites", work=work)

    def _solve(
        self,
        job: Job,
        *,
        progress_from: float,
        progress_to: float,
        settings: SolveSettings | None = None,
    ) -> dict[str, Any]:
        span = progress_to - progress_from

        def on_progress(site_key: str, index: int, total: int) -> None:
            job.check_cancelled()
            job.emit(
                "solve",
                f"solving {site_key} ({index + 1} of {total})",
                progress=progress_from + span * (index / max(total, 1)),
            )

        report = solve_all_sites(
            database_path=self.settings.database_path,
            output_root=self.settings.output_root,
            settings=settings,
            on_progress=on_progress,
            scope=self._scope(),
        )
        solved = sum(1 for row in report["solutions"] if row["status"] == "ok")
        job.emit(
            "solve",
            f"{solved} of {len(report['solutions'])} site(s) produced a bounded region",
            progress=progress_to,
        )
        return report


__all__ = [
    "FieldService",
    "FieldSettings",
    "PositionStale",
    "slugify",
    "throttle_capture_progress",
]
