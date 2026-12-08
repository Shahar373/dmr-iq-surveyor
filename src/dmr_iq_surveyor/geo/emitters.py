"""Fixed-frequency emitter targets (Phase 8, Stage 1).

Phase 7 attaches every measurement to a P25 site, which needs a WACN, a
System ID, an RFSS and a Site number. A fixed-frequency carrier has none of
those, and inventing them would put false facts into a table whose meaning
must not change. So an emitter is its own kind of target -- "whatever is on
the air on frequency f" -- with its own tables beside the P25 ones, and the
same estimator, contouring, run exclusions and drift checks behind it.

Discovery before reference still holds. `survey run` measures the band with
no target list in hand; an emitter is matched to observations that were
already stored, only when measurements are materialised here.

See `docs/phase8-fixed-emitter-geolocation.md`.
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dmr_iq_surveyor import __version__
from dmr_iq_surveyor.geo.calibration import truth_check
from dmr_iq_surveyor.geo.commonmode import CommonModeSettings, estimate_offsets
from dmr_iq_surveyor.geo.commonmode import residuals_by_run as _residuals_by_run
from dmr_iq_surveyor.geo.commonmode import summarise as summarise_common_mode
from dmr_iq_surveyor.geo.contours import credible_regions, regions_to_geojson
from dmr_iq_surveyor.geo.measurements import (
    FLAG_LEVEL_DERIVED,
    LEVEL_METRIC_EXCESS_SNR,
    USABILITY_AMBIGUOUS,
    USABILITY_LEVEL_UNRELIABLE,
    USABILITY_NO_POSITION,
    USABILITY_NOT_COVERED,
    USABILITY_RECEIVER_ARTIFACT,
    USABILITY_RUN_EXCLUDED,
    USABILITY_USABLE,
    MeasurementSettings,
    _covered,
    _nearest_observation,
    _resolve_position,
    censor_level_for,
    observation_level,
)
from dmr_iq_surveyor.geo.model import SolveSettings
from dmr_iq_surveyor.geo.pipeline import (
    METHOD,
    _as_gain,
    _build_plan,
    _campaign_gain_readings,
    _campaign_noise_floors,
    _flag_gain_drift,
    _flag_noise_floor_shift,
    _median_noise_floor,
    _modal_gain,
    _to_geo_measurements,
)
from dmr_iq_surveyor.geo.planning import PlanSettings, plan_to_geojson
from dmr_iq_surveyor.geo.solver import (
    FIT_NOT_FITTED,
    GEOLOCATION_MATURITY,
    SOURCE_MODEL,
    solve_site,
)
from dmr_iq_surveyor.geo.store import connect_geo_database
from dmr_iq_surveyor.inspection import write_json
from dmr_iq_surveyor.survey.burst import burst_for_frequency
from dmr_iq_surveyor.survey.pipeline import DEFAULT_DATABASE_PATH
from dmr_iq_surveyor.survey.scope import WHOLE_DATABASE, CampaignScope

EMISSION_CONTINUOUS = "continuous"
EMISSION_INTERMITTENT = "intermittent"
EMISSIONS = (EMISSION_CONTINUOUS, EMISSION_INTERMITTENT)

ATTRIBUTION_FREQUENCY_MATCH = "frequency_match"
# Quality flags of a measurement taken from a run that followed the emitter's
# channel for bursts (`survey.burst`).
FLAG_LEVEL_WHILE_ON = "level_while_on"
FLAG_HEARD_BY_ENVELOPE_ONLY = "heard_by_envelope_only"
FLAG_LEVEL_WINDOW_AVERAGE = "level_window_average"
# ... and of one whose emitter is declared on several frequencies (a trunked
# site's repeaters): which of them the measurement comes from.
FLAG_HEARD_ON_FURTHER_FREQUENCY = "heard_on_further_frequency"
FLAG_HEARD_ON_SEVERAL_FREQUENCIES = "heard_on_several_frequencies"
# The most frequencies one emitter may be declared on. A Capacity Plus site
# is at most eight trunked repeaters and a few data ones; each frequency is
# another channel a drive follows sample by sample.
MAX_EMITTER_FREQUENCIES = 12
ATTRIBUTION_AMBIGUOUS_NEIGHBOUR = "ambiguous_neighbour"

# An intermittent emitter that was not heard at a stop may simply not have
# been transmitting then. For a continuous carrier "looked and heard nothing"
# bounds the level from above; for this one it bounds nothing, so the row is
# kept with its reason and the solver never sees it.
USABILITY_ABSENCE_NOT_EVIDENCE = "absence_not_evidence"

STATUS_NO_MEASUREMENTS = "no_measurements"

DEFAULT_TOLERANCE_HZ = 6250.0

# Shadowing decorrelation distance the emitter solver assumes by default
# (Phase 8, Stage 4). Phase 7's `geo solve` keeps 0 (independent stops) so its
# results do not change. Chosen from `geo calibrate`: assuming at least the
# true decorrelation distance restored honest 90% coverage on dense drive
# data, while costing almost nothing on stops spread kilometres apart, whose
# weights stay near 1. See docs/phase8-fixed-emitter-geolocation.md 5.
EMITTER_SHADOWING_CORRELATION_M = 500.0

# The level emitters are solved on by default (Phase 8, Stage 3): excess S/N,
# median across windows. Phase 7's P25 workflow keeps `snr_db`.
EMITTER_LEVEL_METRIC = LEVEL_METRIC_EXCESS_SNR


def _default_measurement_settings() -> MeasurementSettings:
    return MeasurementSettings(level_metric=EMITTER_LEVEL_METRIC)

EMITTER_SCHEMA = """
CREATE TABLE IF NOT EXISTS emitter_targets (
    emitter_id INTEGER PRIMARY KEY AUTOINCREMENT,
    emitter_key TEXT NOT NULL UNIQUE,
    label TEXT NOT NULL DEFAULT '',
    frequency_hz REAL NOT NULL,
    tolerance_hz REAL NOT NULL,
    emission TEXT NOT NULL DEFAULT 'continuous',
    truth_latitude REAL,
    truth_longitude REAL,
    truth_source TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS emitter_measurements (
    emitter_measurement_id INTEGER PRIMARY KEY AUTOINCREMENT,
    survey_run_id TEXT NOT NULL REFERENCES survey_runs(survey_run_id) ON DELETE CASCADE,
    emitter_id INTEGER NOT NULL REFERENCES emitter_targets(emitter_id) ON DELETE CASCADE,
    frequency_hz REAL NOT NULL,
    latitude REAL,
    longitude REAL,
    position_source TEXT NOT NULL,
    position_accuracy_m REAL,
    position_sigma_m REAL,
    detected INTEGER NOT NULL,
    level_db REAL,
    level_metric TEXT NOT NULL,
    censor_level_db REAL NOT NULL,
    power_unit TEXT NOT NULL,
    calibrated INTEGER NOT NULL,
    attribution TEXT NOT NULL,
    attribution_detail TEXT NOT NULL DEFAULT '',
    usability TEXT NOT NULL,
    exclusion_reason TEXT NOT NULL DEFAULT '',
    quality_flags_json TEXT NOT NULL DEFAULT '[]',
    measured_center_hz REAL,
    frequency_error_hz REAL,
    occupancy_pct REAL,
    persistence REAL,
    capture_start_utc TEXT,
    site_id TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(survey_run_id, emitter_id)
);
CREATE INDEX IF NOT EXISTS idx_emitter_measurements_emitter
    ON emitter_measurements(emitter_id);
CREATE TABLE IF NOT EXISTS emitter_solutions (
    emitter_solution_id INTEGER PRIMARY KEY AUTOINCREMENT,
    solve_batch_id TEXT NOT NULL,
    emitter_id INTEGER NOT NULL REFERENCES emitter_targets(emitter_id) ON DELETE CASCADE,
    solved_at TEXT NOT NULL,
    method TEXT NOT NULL,
    source_model TEXT NOT NULL,
    status TEXT NOT NULL,
    status_reason TEXT NOT NULL DEFAULT '',
    detection_count INTEGER NOT NULL,
    non_detection_count INTEGER NOT NULL,
    excluded_count INTEGER NOT NULL,
    mode_latitude REAL,
    mode_longitude REAL,
    mean_latitude REAL,
    mean_longitude REAL,
    area_km2_50 REAL,
    area_km2_90 REAL,
    path_loss_exponent REAL,
    reference_level_db REAL,
    level_metric TEXT NOT NULL,
    residual_rms_db REAL,
    fit_status TEXT NOT NULL DEFAULT 'unknown',
    azimuth_span_deg REAL,
    warnings_json TEXT NOT NULL DEFAULT '[]',
    settings_json TEXT NOT NULL DEFAULT '{}',
    diagnostics_json TEXT NOT NULL DEFAULT '{}',
    residuals_json TEXT NOT NULL DEFAULT '[]',
    geojson TEXT NOT NULL DEFAULT '{}',
    input_run_ids_json TEXT NOT NULL DEFAULT '[]',
    truth_json TEXT NOT NULL DEFAULT '{}',
    tool_version TEXT NOT NULL,
    campaign_id TEXT,
    UNIQUE(solve_batch_id, emitter_id)
);
CREATE INDEX IF NOT EXISTS idx_emitter_solutions_emitter
    ON emitter_solutions(emitter_id, emitter_solution_id);
CREATE TABLE IF NOT EXISTS emitter_frequencies (
    emitter_id INTEGER NOT NULL REFERENCES emitter_targets(emitter_id) ON DELETE CASCADE,
    frequency_hz REAL NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(emitter_id, frequency_hz)
);
"""


class EmitterError(ValueError):
    """A declared emitter that cannot be stored as given."""


def _database(path: str | Path | None) -> Path:
    return Path(path).expanduser().resolve() if path else DEFAULT_DATABASE_PATH.resolve()


def connect_emitter_database(path: str | Path) -> sqlite3.Connection:
    """Open a database with the full Phase 7 schema plus the emitter tables."""
    connection = connect_geo_database(path)
    connection.executescript(EMITTER_SCHEMA)
    columns = {row[1] for row in connection.execute("PRAGMA table_info(emitter_measurements)")}
    if "position_sigma_m" not in columns:
        connection.execute("ALTER TABLE emitter_measurements ADD COLUMN position_sigma_m REAL")
    if "heard_frequencies_json" not in columns:
        connection.execute(
            "ALTER TABLE emitter_measurements ADD COLUMN heard_frequencies_json TEXT NOT NULL "
            "DEFAULT '[]'"
        )
    connection.commit()
    return connection


# --- registry ---------------------------------------------------------------


def upsert_emitter(
    connection: sqlite3.Connection,
    *,
    emitter_key: str,
    frequency_hz: float,
    label: str = "",
    tolerance_hz: float = DEFAULT_TOLERANCE_HZ,
    emission: str = EMISSION_CONTINUOUS,
    truth_latitude: float | None = None,
    truth_longitude: float | None = None,
    truth_source: str = "",
    notes: str = "",
) -> dict[str, Any]:
    """Declare an emitter, or replace the declaration stored under its key."""
    key = emitter_key.strip()
    if not key:
        raise EmitterError("an emitter needs a non-empty key")
    if not math.isfinite(frequency_hz) or frequency_hz <= 0:
        raise EmitterError(f"{key}: frequency must be a positive number of Hz")
    if not math.isfinite(tolerance_hz) or tolerance_hz < 0:
        raise EmitterError(f"{key}: tolerance must be a non-negative number of Hz")
    if emission not in EMISSIONS:
        raise EmitterError(f"{key}: emission must be one of {list(EMISSIONS)}, got {emission!r}")
    if (truth_latitude is None) != (truth_longitude is None):
        raise EmitterError(f"{key}: a known position needs both latitude and longitude")
    if truth_latitude is not None and truth_longitude is not None:
        if not -90.0 <= truth_latitude <= 90.0 or not -180.0 <= truth_longitude <= 180.0:
            raise EmitterError(f"{key}: known position is out of range")
        if not truth_source.strip():
            # A position with no provenance cannot be weighed against the
            # result it is supposed to check.
            raise EmitterError(f"{key}: a known position needs a --truth-source")
    now = datetime.now(UTC).isoformat()
    connection.execute(
        """
        INSERT INTO emitter_targets(
            emitter_key, label, frequency_hz, tolerance_hz, emission, truth_latitude,
            truth_longitude, truth_source, notes, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(emitter_key) DO UPDATE SET
            label = excluded.label,
            frequency_hz = excluded.frequency_hz,
            tolerance_hz = excluded.tolerance_hz,
            emission = excluded.emission,
            truth_latitude = excluded.truth_latitude,
            truth_longitude = excluded.truth_longitude,
            truth_source = excluded.truth_source,
            notes = excluded.notes,
            updated_at = excluded.updated_at
        """,
        (
            key,
            label,
            float(frequency_hz),
            float(tolerance_hz),
            emission,
            truth_latitude,
            truth_longitude,
            truth_source.strip(),
            notes,
            now,
            now,
        ),
    )
    connection.commit()
    return get_emitter(connection, key)


def _with_frequencies(connection: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    emitter = dict(row)
    emitter["further_frequencies_hz"] = [
        float(item[0])
        for item in connection.execute(
            "SELECT frequency_hz FROM emitter_frequencies WHERE emitter_id = ? "
            "ORDER BY frequency_hz",
            (emitter["emitter_id"],),
        )
    ]
    return emitter


def get_emitter(connection: sqlite3.Connection, emitter_key: str) -> dict[str, Any]:
    row = connection.execute(
        "SELECT * FROM emitter_targets WHERE emitter_key = ?", (emitter_key,)
    ).fetchone()
    if row is None:
        raise EmitterError(f"unknown emitter: {emitter_key}")
    return _with_frequencies(connection, row)


def list_emitters(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    return [
        _with_frequencies(connection, row)
        for row in connection.execute(
            "SELECT * FROM emitter_targets ORDER BY frequency_hz, emitter_key"
        ).fetchall()
    ]


def emitter_frequencies(emitter: dict[str, Any]) -> list[float]:
    """Every frequency an emitter is declared on: its own first, then the further ones."""
    return [
        float(emitter["frequency_hz"]),
        *(float(value) for value in emitter.get("further_frequencies_hz") or ()),
    ]


def set_further_frequencies(
    connection: sqlite3.Connection, emitter_key: str, frequencies_hz: Sequence[float]
) -> dict[str, Any]:
    """Declare the further frequencies of an emitter, replacing those stored.

    One emitter on several frequencies is one transmitting *place*: a trunked
    site whose repeaters each have a frequency and take turns being on the
    air. A measurement of it is heard when any of the frequencies is. Nothing
    changes about what the detector looks for; only which observations are
    read as this emitter. An empty list makes it a single-frequency emitter
    again, which is what every emitter was before.

    Refused, before anything is written: a frequency within tolerance of the
    emitter's own or of another of the list (it would be the same channel
    twice), and one within tolerance of another declared emitter (every
    observation between them would be ambiguous).
    """
    emitter = get_emitter(connection, emitter_key)
    key = str(emitter["emitter_key"])
    accepted = check_further_frequencies(
        connection,
        emitter_key=key,
        frequency_hz=float(emitter["frequency_hz"]),
        tolerance_hz=float(emitter["tolerance_hz"]),
        frequencies_hz=frequencies_hz,
    )
    now = datetime.now(UTC).isoformat()
    connection.execute(
        "DELETE FROM emitter_frequencies WHERE emitter_id = ?", (emitter["emitter_id"],)
    )
    connection.executemany(
        "INSERT INTO emitter_frequencies(emitter_id, frequency_hz, created_at) VALUES (?, ?, ?)",
        [(emitter["emitter_id"], frequency, now) for frequency in accepted],
    )
    connection.execute(
        "UPDATE emitter_targets SET updated_at = ? WHERE emitter_id = ?",
        (now, emitter["emitter_id"]),
    )
    connection.commit()
    return get_emitter(connection, key)


def check_further_frequencies(
    connection: sqlite3.Connection,
    *,
    emitter_key: str,
    frequency_hz: float,
    tolerance_hz: float,
    frequencies_hz: Sequence[float],
) -> list[float]:
    """The further frequencies as they would be stored, or the reason they cannot be.

    Writes nothing, so a caller can refuse before it has changed anything.
    The emitter need not exist yet: it is told apart from the others by its
    key.
    """
    key = emitter_key
    tolerance = float(tolerance_hz)
    primary = float(frequency_hz)
    accepted: list[float] = []
    for value in frequencies_hz:
        try:
            frequency = float(value)
        except (TypeError, ValueError) as exc:
            raise EmitterError(f"{key}: a further frequency must be a number of Hz") from exc
        if not math.isfinite(frequency) or frequency <= 0:
            raise EmitterError(f"{key}: a further frequency must be a positive number of Hz")
        if any(abs(frequency - other) <= 1.0 for other in (primary, *accepted)):
            continue  # the same frequency given twice
        for other in (primary, *accepted):
            if abs(frequency - other) <= tolerance:
                raise EmitterError(
                    f"{key}: {frequency / 1e6:.6f} MHz is within {tolerance:g} Hz of "
                    f"{other / 1e6:.6f} MHz, which this emitter already has; they would be "
                    "one channel counted twice"
                )
        accepted.append(frequency)
    if len(accepted) + 1 > MAX_EMITTER_FREQUENCIES:
        raise EmitterError(
            f"{key}: an emitter may be declared on at most {MAX_EMITTER_FREQUENCIES} "
            f"frequencies, got {len(accepted) + 1}"
        )
    for other in list_emitters(connection):
        if other["emitter_key"] == key:
            continue
        reach = max(tolerance, float(other["tolerance_hz"]))
        for theirs in emitter_frequencies(other):
            for frequency in accepted:
                if abs(frequency - theirs) <= reach:
                    raise EmitterError(
                        f"{key}: {frequency / 1e6:.6f} MHz is within {reach:g} Hz of "
                        f"{theirs / 1e6:.6f} MHz, declared for emitter "
                        f"{other['emitter_key']!r}; every observation between them would be "
                        "ambiguous"
                    )
    return sorted(accepted)


def remove_emitter(connection: sqlite3.Connection, emitter_key: str) -> None:
    emitter = get_emitter(connection, emitter_key)
    # Explicit rather than relying on ON DELETE CASCADE, which SQLite only
    # honours when foreign keys are switched on for the connection.
    connection.execute(
        "DELETE FROM emitter_measurements WHERE emitter_id = ?", (emitter["emitter_id"],)
    )
    connection.execute(
        "DELETE FROM emitter_solutions WHERE emitter_id = ?", (emitter["emitter_id"],)
    )
    connection.execute(
        "DELETE FROM emitter_frequencies WHERE emitter_id = ?", (emitter["emitter_id"],)
    )
    connection.execute(
        "DELETE FROM emitter_targets WHERE emitter_id = ?", (emitter["emitter_id"],)
    )
    connection.commit()


def _neighbours(emitters: list[dict[str, Any]]) -> dict[int, list[str]]:
    """Other emitters close enough that one observation could be either."""
    found: dict[int, list[str]] = {int(emitter["emitter_id"]): [] for emitter in emitters}
    for emitter in emitters:
        for other in emitters:
            if other["emitter_id"] == emitter["emitter_id"]:
                continue
            reach = max(float(emitter["tolerance_hz"]), float(other["tolerance_hz"]))
            if any(
                abs(ours - theirs) <= reach
                for ours in emitter_frequencies(emitter)
                for theirs in emitter_frequencies(other)
            ):
                found[int(emitter["emitter_id"])].append(str(other["emitter_key"]))
    return found


# --- one emitter on several frequencies -------------------------------------


def combine_readings(readings: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """One level for an emitter heard on one or more of its frequencies.

    Each reading is `{"frequency_hz", "level_db", "level_bins"}`; `level_bins`
    is how many envelope bins the level was read from, or 0 for a level taken
    from the averaged spectrum.

    Levels read while on (`level_bins` > 0) are pooled, each weighted by the
    time it was read over: that is the site's power while it was on the air,
    whichever repeater carried it. The strongest is not taken instead,
    because the largest of several noisy readings reads high, by more the
    more frequencies happened to be heard. Only when no frequency was heard
    by its envelope is a window-average level used, and then the strongest:
    an average over silences reads low, so the highest is the least wrong.

    One reading comes back as it is, which is every measurement of an
    emitter with one frequency.
    """
    if not readings:
        return None
    gated = [item for item in readings if int(item.get("level_bins") or 0) > 0]
    if gated:
        chosen = max(gated, key=lambda item: int(item["level_bins"]))
        if len(gated) == 1:
            level = float(chosen["level_db"])
        else:
            weight = sum(int(item["level_bins"]) for item in gated)
            level = 10.0 * math.log10(
                sum(
                    int(item["level_bins"]) * 10.0 ** (float(item["level_db"]) / 10.0)
                    for item in gated
                )
                / weight
            )
    else:
        chosen = max(readings, key=lambda item: float(item["level_db"]))
        level = float(chosen["level_db"])
    return {
        "level_db": level,
        "while_on": bool(gated),
        "frequency_hz": float(chosen["frequency_hz"]),
        "heard_hz": sorted(float(item["frequency_hz"]) for item in readings),
    }


# --- position uncertainty ---------------------------------------------------

# A browser's `coords.accuracy` is a 95 % radius. For a 2-D Gaussian that is
# about 2.45 standard deviations per axis.
_ACCURACY_95_TO_SIGMA = 1.0 / 2.45


def position_sigma_m(accuracy_m: Any, spread_m: Any) -> float | None:
    """One-sigma uncertainty of where a measurement was taken (Phase 8, Stage 3.2).

    Two sources, combined in quadrature:

    * the GPS's own reported accuracy (a 95 % radius, converted to sigma);
    * for a drive bin, the stretch of road its windows were averaged over --
      the level belongs to that stretch, not to its centroid. `spread` is the
      furthest window from the centroid, so half of it stands in for sigma.

    None when neither is known, which the solver treats as an exact position:
    the behaviour every measurement had before.
    """
    parts = []
    for value, scale in ((accuracy_m, _ACCURACY_95_TO_SIGMA), (spread_m, 0.5)):
        if value is None:
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number) and number > 0:
            parts.append(number * scale)
    if not parts:
        return None
    return math.sqrt(sum(part * part for part in parts))


# --- measurements -----------------------------------------------------------


def build_emitter_run_measurements(
    connection: sqlite3.Connection,
    survey_run_id: str,
    settings: MeasurementSettings | None = None,
) -> list[dict[str, Any]]:
    """One measurement row per declared emitter for one survey run.

    The Phase 7 usability rules apply unchanged; see
    `geo.measurements.build_run_measurements` for the reasoning behind each.
    The two differences are attribution (frequency proximity between
    declared emitters, not a registry of sites) and intermittent emitters,
    whose non-detections are recorded but are not evidence.
    """
    resolved = settings or _default_measurement_settings()
    resolved.validate()

    run_row = connection.execute(
        "SELECT * FROM survey_runs WHERE survey_run_id = ?", (survey_run_id,)
    ).fetchone()
    if run_row is None:
        raise ValueError(f"Unknown survey run: {survey_run_id}")
    run = dict(run_row)
    site_row = connection.execute(
        "SELECT * FROM sites WHERE site_id = ?", (run["site_id"],)
    ).fetchone()
    site = dict(site_row) if site_row is not None else None
    run_excluded = connection.execute(
        "SELECT reason, scope FROM geo_run_exclusions WHERE survey_run_id = ?", (survey_run_id,)
    ).fetchone()
    excludes_detections = run_excluded is not None and str(run_excluded["scope"]) != (
        "non_detections"
    )

    latitude, longitude, position_source, accuracy = _resolve_position(run, site)
    run_settings = json.loads(run.get("settings_json") or "{}")
    position_sigma = position_sigma_m(accuracy, run_settings.get("position_spread_m"))
    detection_settings = json.loads(run["detection_settings_json"] or "{}")
    censor_level = censor_level_for(detection_settings, resolved.level_metric)
    observations = [
        dict(row)
        for row in connection.execute(
            "SELECT * FROM rf_observations WHERE survey_run_id = ?", (survey_run_id,)
        )
    ]
    emitters = list_emitters(connection)
    neighbours = _neighbours(emitters)

    base_flags: list[str] = []
    if site is not None and site.get("gain") is None:
        base_flags.append("not_gain_comparable")
    if run.get("coverage_status") == "partial":
        base_flags.append("partial_coverage")
    if run.get("capture_time_source") == "unknown":
        base_flags.append("capture_time_unknown")
    if position_source == "site_profile":
        base_flags.append("position_from_site_profile")

    rows: list[dict[str, Any]] = []
    for emitter in emitters:
        emitter_id = int(emitter["emitter_id"])
        frequency_hz = float(emitter["frequency_hz"])
        tolerance_hz = float(emitter["tolerance_hz"])
        flags = list(base_flags)
        close = neighbours[emitter_id]
        if close:
            attribution = ATTRIBUTION_AMBIGUOUS_NEIGHBOUR
            attribution_detail = (
                f"declared emitter(s) {', '.join(sorted(close))} lie within tolerance of "
                f"{frequency_hz / 1e6:.6f} MHz; one observation could belong to either"
            )
        else:
            attribution = ATTRIBUTION_FREQUENCY_MATCH
            attribution_detail = (
                "attributed by frequency: one transmitter per frequency is assumed in the "
                "analysed area"
            )

        # Each frequency the emitter is declared on is read on its own, and
        # the emitter is heard when any of them is. One frequency, which is
        # what every emitter had before, takes the same path with one entry.
        #
        # A drive that followed a channel sample by sample (`survey.burst`)
        # says more than the averaged spectrum can: it hears bursts the
        # spectrum's few frames miss, and its level is the level while the
        # emitter was on. Read for an emitter declared intermittent and for
        # one on several frequencies -- a site whose repeaters take turns is
        # bursty on each of them however it is declared -- and only from a
        # run that carries it, so every other measurement is derived exactly
        # as before.
        frequencies = emitter_frequencies(emitter)
        follows = emitter["emission"] == EMISSION_INTERMITTENT or len(frequencies) > 1
        found: dict[float, tuple[dict[str, Any] | None, bool]] = {}
        readings: list[dict[str, Any]] = []
        run_carries_burst = False
        for each in frequencies:
            seen = _nearest_observation(observations, each, tolerance_hz)
            followed = burst_for_frequency(run_settings, each, tolerance_hz) if follows else None
            run_carries_burst = run_carries_burst or followed is not None
            on_air = (
                followed is not None
                and bool(followed.get("detected"))
                and followed.get("level_db") is not None
            )
            found[each] = (seen, on_air)
            if on_air:
                readings.append({
                    "frequency_hz": each,
                    "level_db": float(followed["level_db"]),
                    "level_bins": max(int(followed.get("level_bins") or 0), 1),
                })
            elif seen is not None:
                readings.append({
                    "frequency_hz": each,
                    "level_db": observation_level(seen, resolved.level_metric)[0],
                    "level_bins": 0,
                })
        covered_by = {
            each: _covered(run, each, resolved.passband_guard_hz) for each in frequencies
        }
        # A level from inside the measured passband is preferred to one from
        # its roll-off; only when nothing else was heard is that one used,
        # and then it is said to be unreliable below.
        inside = [item for item in readings if covered_by[item["frequency_hz"]]]
        combined = combine_readings(inside or readings)
        detected = combined is not None
        heard_hz = sorted(item["frequency_hz"] for item in readings)
        if combined is not None:
            observation = found[combined["frequency_hz"]][0]
            burst_heard = bool(combined["while_on"])
            covered = covered_by[combined["frequency_hz"]]
        else:
            observation, burst_heard = None, False
            # Not heard: that is only "looked and heard nothing" if every
            # frequency the emitter could have been on was looked at.
            covered = all(covered_by.values())
        if len(frequencies) > 1:
            attribution_detail += (
                f"; declared on {len(frequencies)} frequencies as one transmitting place"
                + (
                    ", heard on " + ", ".join(f"{each / 1e6:.6f}" for each in heard_hz) + " MHz"
                    if heard_hz
                    else ""
                )
            )

        if run_excluded is not None and (excludes_detections or not detected):
            usability = USABILITY_RUN_EXCLUDED
            exclusion = str(run_excluded["reason"])
        elif attribution == ATTRIBUTION_AMBIGUOUS_NEIGHBOUR:
            usability = USABILITY_AMBIGUOUS
            exclusion = "another declared emitter is within frequency tolerance"
        elif latitude is None:
            usability = USABILITY_NO_POSITION
            exclusion = "the survey run has no coordinates, so this cannot be placed on a map"
        elif not covered and not detected:
            usability = USABILITY_NOT_COVERED
            exclusion = (
                "outside the run's measured usable passband; nothing was looked at here, "
                "which is not the same as having looked and heard nothing"
            )
            if len(frequencies) > 1:
                missed = [each for each in frequencies if not covered_by[each]]
                exclusion = (
                    f"{len(missed)} of the emitter's {len(frequencies)} frequencies lie outside "
                    "the run's measured usable passband; it may have been on one of them, so "
                    "hearing nothing on the others bounds nothing"
                )
        elif not detected and emitter["emission"] == EMISSION_INTERMITTENT:
            usability = USABILITY_ABSENCE_NOT_EVIDENCE
            exclusion = (
                "declared intermittent: not hearing it here may only mean it was not "
                "transmitting during this stop, so the absence bounds nothing"
            )
        elif not covered and detected:
            usability = USABILITY_LEVEL_UNRELIABLE
            exclusion = (
                "detected outside the run's measured usable passband, where the receiver "
                "roll-off understates the level by an unknown amount"
            )
            flags.append("detected_outside_measured_passband")
        else:
            usability = USABILITY_USABLE
            exclusion = ""

        if run_excluded is not None and detected and not excludes_detections:
            flags.append("detection_from_excluded_run")
        if run_settings.get("under_spanned"):
            flags.append("under_spanned_bin")
        if burst_heard:
            flags.append(FLAG_LEVEL_WHILE_ON)
            if observation is None:
                flags.append(FLAG_HEARD_BY_ENVELOPE_ONLY)
        elif run_carries_burst and observation is not None:
            # The spectrum found it and the envelope did not: a weak, steady
            # signal. Its level is the window average, which for a carrier is
            # the level; said so that the two kinds can be told apart.
            flags.append(FLAG_LEVEL_WINDOW_AVERAGE)
        if combined is not None and len(frequencies) > 1:
            if abs(combined["frequency_hz"] - frequency_hz) > 1.0:
                flags.append(FLAG_HEARD_ON_FURTHER_FREQUENCY)
            if len(heard_hz) > 1:
                flags.append(FLAG_HEARD_ON_SEVERAL_FREQUENCIES)
        if (
            not burst_heard
            and observation is not None
            and observation_level(observation, resolved.level_metric)[1]
        ):
            flags.append(FLAG_LEVEL_DERIVED)
        if observation is not None:
            if observation.get("edge_warning"):
                flags.append("edge_warning")
            if observation.get("dc_warning"):
                flags.append("dc_warning")
            if usability == USABILITY_USABLE and observation.get("dc_warning"):
                usability = USABILITY_RECEIVER_ARTIFACT
                exclusion = (
                    "this detection sits on the receiver's own DC/LO artifact, whose level is a "
                    "property of the radio rather than of any transmitter"
                )

        rows.append(
            {
                "emitter_id": emitter_id,
                "emitter_key": emitter["emitter_key"],
                "frequency_hz": frequency_hz,
                "latitude": latitude,
                "longitude": longitude,
                "position_source": position_source,
                "position_accuracy_m": accuracy,
                "position_sigma_m": position_sigma,
                "detected": detected,
                "level_db": combined["level_db"] if combined is not None else None,
                "level_metric": resolved.level_metric,
                "censor_level_db": censor_level,
                "power_unit": (
                    observation["power_unit"] if observation is not None else "dbfs_per_hz"
                ),
                "calibrated": bool(observation["calibrated"]) if observation is not None else False,
                "attribution": attribution,
                "attribution_detail": attribution_detail,
                "usability": usability,
                "exclusion_reason": exclusion,
                "quality_flags": flags,
                "measured_center_hz": (
                    float(observation["measured_center_hz"]) if observation is not None else None
                ),
                "frequency_error_hz": (
                    float(observation["measured_center_hz"]) - combined["frequency_hz"]
                    if observation is not None and combined is not None
                    else None
                ),
                "occupancy_pct": (
                    float(observation["occupancy_pct"]) if observation is not None else None
                ),
                "persistence": (
                    float(observation["persistence"]) if observation is not None else None
                ),
                "capture_start_utc": run.get("capture_start_utc"),
                "site_id": run.get("site_id"),
                # The frequency the level comes from first, then the others
                # the emitter was heard on. One entry for a single frequency.
                "heard_frequencies": (
                    [combined["frequency_hz"]]
                    + [each for each in heard_hz if each != combined["frequency_hz"]]
                    if combined is not None
                    else []
                ),
            }
        )
    return rows


def write_emitter_run_measurements(
    connection: sqlite3.Connection, survey_run_id: str, rows: list[dict[str, Any]]
) -> int:
    connection.execute(
        "DELETE FROM emitter_measurements WHERE survey_run_id = ?", (survey_run_id,)
    )
    created = datetime.now(UTC).isoformat()
    for row in rows:
        connection.execute(
            """
            INSERT INTO emitter_measurements(
                survey_run_id, emitter_id, frequency_hz, latitude, longitude,
                position_source, position_accuracy_m, position_sigma_m, detected, level_db,
                level_metric,
                censor_level_db, power_unit, calibrated, attribution, attribution_detail,
                usability, exclusion_reason, quality_flags_json, measured_center_hz,
                frequency_error_hz, occupancy_pct, persistence, capture_start_utc,
                site_id, created_at, heard_frequencies_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                      ?, ?)
            """,
            (
                survey_run_id,
                row["emitter_id"],
                row["frequency_hz"],
                row["latitude"],
                row["longitude"],
                row["position_source"],
                row["position_accuracy_m"],
                row.get("position_sigma_m"),
                int(row["detected"]),
                row["level_db"],
                row["level_metric"],
                row["censor_level_db"],
                row["power_unit"],
                int(row["calibrated"]),
                row["attribution"],
                row["attribution_detail"],
                row["usability"],
                row["exclusion_reason"],
                json.dumps(row["quality_flags"]),
                row["measured_center_hz"],
                row["frequency_error_hz"],
                row["occupancy_pct"],
                row["persistence"],
                row["capture_start_utc"],
                row["site_id"],
                created,
                json.dumps(row.get("heard_frequencies") or []),
            ),
        )
    return len(rows)


def fetch_emitter_measurements(
    connection: sqlite3.Connection,
    emitter_id: int,
    *,
    usable_only: bool = True,
    scope: CampaignScope = WHOLE_DATABASE,
) -> list[dict[str, Any]]:
    predicate, parameters = scope.where("r")
    query = """
        SELECT m.*
        FROM emitter_measurements m
        JOIN survey_runs r ON r.survey_run_id = m.survey_run_id
        WHERE m.emitter_id = ?
    """
    if usable_only:
        query += " AND m.usability = 'usable'"
    if predicate:
        query += f" AND {predicate}"
    query += " ORDER BY COALESCE(m.capture_start_utc, m.created_at) ASC"
    return [dict(row) for row in connection.execute(query, (emitter_id, *parameters))]


def summarise_emitter_measurements(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_usability: dict[str, int] = {}
    for row in rows:
        by_usability[row["usability"]] = by_usability.get(row["usability"], 0) + 1
    usable = [row for row in rows if row["usability"] == USABILITY_USABLE]
    return {
        "total": len(rows),
        "usable": len(usable),
        "detections": sum(1 for row in usable if row["detected"]),
        "non_detections": sum(1 for row in usable if not row["detected"]),
        "by_usability": dict(sorted(by_usability.items())),
    }


def materialise_emitter_measurements(
    *,
    database_path: str | Path | None = None,
    run_ids: Sequence[str] | None = None,
    settings: MeasurementSettings | None = None,
    scope: CampaignScope = WHOLE_DATABASE,
) -> dict[str, Any]:
    """Rebuild emitter measurements for the given runs (every run in scope by default).

    Gain drift and noise-floor shifts are flagged against the campaign's
    reference, exactly as Phase 7's `materialise_within` does.
    """
    resolved = settings or _default_measurement_settings()
    resolved.validate()
    connection = connect_emitter_database(_database(database_path))
    try:
        predicate, parameters = scope.where("survey_runs")
        every_run = [
            str(row["survey_run_id"])
            for row in connection.execute(
                "SELECT survey_run_id FROM survey_runs"
                + (f" WHERE {predicate}" if predicate else "")
                + " ORDER BY COALESCE(capture_start_utc, imported_at) ASC",
                parameters,
            )
        ]
        selected = scope.narrow(connection, run_ids)
        if selected is None:
            selected = every_run
        readings = _campaign_gain_readings(connection, every_run)
        gains = {run_id: _as_gain(reading.value) for run_id, reading in readings.items()}
        reference_gain = _modal_gain(gains)
        noise = _campaign_noise_floors(connection, every_run)
        reference_noise = _median_noise_floor(noise)
        per_run: list[dict[str, Any]] = []
        total: list[dict[str, Any]] = []
        for run_id in selected:
            rows = build_emitter_run_measurements(connection, run_id, resolved)
            _flag_gain_drift(rows, gains.get(run_id), reference_gain)
            _flag_noise_floor_shift(rows, noise.get(run_id), reference_noise)
            write_emitter_run_measurements(connection, run_id, rows)
            per_run.append({"survey_run_id": run_id, **summarise_emitter_measurements(rows)})
            total.extend(rows)
        connection.commit()
    finally:
        connection.close()
    return {
        "runs": per_run,
        "run_count": len(per_run),
        "summary": summarise_emitter_measurements(total),
        "settings": resolved.to_dict(),
        "scope": scope.label,
        "reference_gain": reference_gain,
        "reference_noise_floor_dbfs_per_hz": reference_noise,
    }


# --- solving ----------------------------------------------------------------


def _residuals_by_frequency(
    emitter: dict[str, Any], usable: list[dict[str, Any]], residuals: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """How each of an emitter's frequencies sits against the fitted model.

    Repeaters at one site may differ by a few dB in power and combiner loss.
    The solve treats them as one transmitter, so that difference shows up as
    a residual that depends on which frequency a measurement was heard on.
    Reported, not corrected: with a handful of measurements per frequency a
    fitted offset would mostly be shadowing. Empty for a single frequency.
    """
    frequencies = emitter_frequencies(emitter)
    if len(frequencies) < 2:
        return []
    heard_on: dict[str, float] = {}
    for item in usable:
        heard = json.loads(item.get("heard_frequencies_json") or "[]")
        if heard:
            heard_on[str(item["survey_run_id"])] = float(heard[0])
    grouped: dict[float, list[float]] = {each: [] for each in frequencies}
    for entry in residuals:
        frequency = heard_on.get(str(entry.get("survey_run_id")))
        if frequency in grouped and "residual_db" in entry:
            grouped[frequency].append(float(entry["residual_db"]))
    summary = []
    for each in frequencies:
        values = sorted(grouped[each])
        middle = len(values) // 2
        median = (
            None if not values
            else values[middle] if len(values) % 2
            else (values[middle - 1] + values[middle]) / 2.0
        )
        summary.append({
            "frequency_hz": each,
            "detections": len(values),
            "residual_median_db": None if median is None else round(median, 2),
        })
    return summary


def _solve_emitter(
    *,
    emitter: dict[str, Any],
    usable: list[dict[str, Any]],
    excluded: int,
    settings: SolveSettings,
    level_metric: str,
    offsets: dict[str, float],
    model_position_uncertainty: bool = False,
) -> tuple[dict[str, Any], Any]:
    row: dict[str, Any] = {
        "emitter_id": int(emitter["emitter_id"]),
        "emitter_key": emitter["emitter_key"],
        "label": emitter["label"],
        "frequency_hz": float(emitter["frequency_hz"]),
        "frequencies_hz": emitter_frequencies(emitter),
        "emission": emitter["emission"],
        "solved_at": datetime.now(UTC).isoformat(),
        "method": METHOD,
        "source_model": SOURCE_MODEL,
        "level_metric": level_metric,
        "excluded_count": excluded,
        "tool_version": __version__,
        "settings": settings.to_dict(),
        "input_run_ids": sorted({str(item["survey_run_id"]) for item in usable}),
        "warnings": [],
        "mode_latitude": None,
        "mode_longitude": None,
        "mean_latitude": None,
        "mean_longitude": None,
        "path_loss_exponent": None,
        "fit_status": FIT_NOT_FITTED,
        "reference_level_db": None,
        "residual_rms_db": None,
        "azimuth_span_deg": None,
        "area_km2_50": None,
        "area_km2_90": None,
        "detection_count": 0,
        "non_detection_count": 0,
        "residuals": [],
        "diagnostics": {},
        "truth": {},
    }
    if not usable:
        row.update(
            status=STATUS_NO_MEASUREMENTS,
            status_reason=(
                f"{excluded} measurement slot(s) exist for this emitter but none is usable "
                "(ambiguous frequency, no run position, excluded stop, outside every measured "
                "passband, or an intermittent emitter's absence)"
            ),
        )
        return row, None

    inputs = (
        usable
        if model_position_uncertainty
        # Stored either way; only handed to the solver on request. Measured
        # (docs/phase8-fixed-emitter-geolocation.md 3.2): up to 250 m of
        # position error left coverage honest without it, and modelling it
        # gave no consistent gain for ~35 % more solve time.
        else [{**item, "position_sigma_m": None} for item in usable]
    )
    result = solve_site(_to_geo_measurements(inputs, offsets), settings)
    row.update(
        status=result.status,
        status_reason=result.status_reason,
        detection_count=result.detection_count,
        non_detection_count=result.non_detection_count,
        mode_latitude=result.mode_latitude,
        mode_longitude=result.mode_longitude,
        mean_latitude=result.mean_latitude,
        mean_longitude=result.mean_longitude,
        path_loss_exponent=result.path_loss_exponent,
        fit_status=result.fit_status,
        reference_level_db=result.reference_level_db,
        residual_rms_db=result.residual_rms_db,
        azimuth_span_deg=result.azimuth_span_deg,
        warnings=list(result.warnings),
        diagnostics=result.diagnostics,
        residuals=result.residuals,
    )
    by_frequency = _residuals_by_frequency(emitter, usable, result.residuals)
    if by_frequency:
        row["diagnostics"] = {**row["diagnostics"], "by_frequency": by_frequency}
        offsets_seen = [
            entry["residual_median_db"] for entry in by_frequency
            if entry["residual_median_db"] is not None and entry["detections"] >= 3
        ]
        if len(offsets_seen) > 1 and max(offsets_seen) - min(offsets_seen) >= 3.0:
            row["warnings"].append(
                "the emitter's frequencies disagree by "
                f"{max(offsets_seen) - min(offsets_seen):.1f} dB in their median residual; "
                "transmitters at one place that differ this much in power widen the region"
            )
    flags: dict[str, int] = {}
    for measurement in usable:
        for flag in json.loads(measurement["quality_flags_json"] or "[]"):
            flags[flag] = flags.get(flag, 0) + 1
    for flag, count in sorted(flags.items()):
        row["warnings"].append(
            f"{count} of {len(usable)} contributing measurement(s) carry {flag!r}"
        )
    if result.surface is not None:
        regions = credible_regions(result.surface, settings.credible_levels)
        by_level = {region["level"]: region for region in regions}
        row["area_km2_50"] = (by_level.get(0.5) or {}).get("area_km2")
        row["area_km2_90"] = (by_level.get(0.9) or {}).get("area_km2")
        row["geojson"] = regions_to_geojson(
            regions,
            {
                "emitter_key": emitter["emitter_key"],
                "status": result.status,
                "kind": "credible_region",
            },
        )
    # Truth is read only here, after the solve, and only to score it.
    if emitter.get("truth_latitude") is not None and emitter.get("truth_longitude") is not None:
        row["truth"] = {
            **truth_check(
                result,
                float(emitter["truth_latitude"]),
                float(emitter["truth_longitude"]),
                tuple(settings.credible_levels),
            ),
            "truth_source": emitter.get("truth_source", ""),
        }
    return row, result


def _store_emitter_solution(
    connection: sqlite3.Connection, *, solve_batch_id: str, row: dict[str, Any]
) -> None:
    connection.execute(
        "DELETE FROM emitter_solutions WHERE solve_batch_id = ? AND emitter_id = ?",
        (solve_batch_id, row["emitter_id"]),
    )
    connection.execute(
        """
        INSERT INTO emitter_solutions(
            solve_batch_id, emitter_id, solved_at, method, source_model, status, status_reason,
            detection_count, non_detection_count, excluded_count, mode_latitude, mode_longitude,
            mean_latitude, mean_longitude, area_km2_50, area_km2_90, path_loss_exponent,
            reference_level_db, level_metric, residual_rms_db, fit_status, azimuth_span_deg,
            warnings_json, settings_json, diagnostics_json, residuals_json, geojson,
            input_run_ids_json, truth_json, tool_version, campaign_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                  ?, ?, ?, ?)
        """,
        (
            solve_batch_id,
            row["emitter_id"],
            row["solved_at"],
            row["method"],
            row["source_model"],
            row["status"],
            row.get("status_reason", ""),
            row["detection_count"],
            row["non_detection_count"],
            row["excluded_count"],
            row["mode_latitude"],
            row["mode_longitude"],
            row["mean_latitude"],
            row["mean_longitude"],
            row["area_km2_50"],
            row["area_km2_90"],
            row["path_loss_exponent"],
            row["reference_level_db"],
            row["level_metric"],
            row["residual_rms_db"],
            row["fit_status"],
            row["azimuth_span_deg"],
            json.dumps(row["warnings"]),
            json.dumps(row["settings"]),
            json.dumps(row["diagnostics"]),
            json.dumps(row["residuals"]),
            json.dumps(row.get("geojson") or {}),
            json.dumps(row["input_run_ids"]),
            json.dumps(row["truth"]),
            row["tool_version"],
            row.get("campaign_id"),
        ),
    )


def solve_emitters(
    *,
    database_path: str | Path | None = None,
    output_root: str | Path | None = None,
    emitter_keys: Sequence[str] | None = None,
    solve_batch_id: str | None = None,
    settings: SolveSettings | None = None,
    measurement_settings: MeasurementSettings | None = None,
    common_mode: CommonModeSettings | None = None,
    model_position_uncertainty: bool = False,
    scope: CampaignScope = WHOLE_DATABASE,
    plan: bool = False,
    plan_settings: PlanSettings | None = None,
) -> dict[str, Any]:
    """Rebuild the scope's emitter measurements, then solve every declared emitter.

    With `plan`, the report also carries where a next stop would teach the
    most (`report["plan"]`), computed from the final posteriors by the same
    `_build_plan` Phase 7 uses for sites -- including its refusal to plan from
    a fit that was never identified. Off by default, so `geo emitter solve`
    is unchanged.

    The rebuild is pure SQL over stored observations and costs little, and it
    means a run excluded or re-imported since the last solve can never be read
    stale. The common-mode correction runs exactly as in Phase 7: a first pass
    per emitter, then a second pass for the emitters a shifted stop touched.
    """
    resolved = settings or SolveSettings(shadowing_correlation_m=EMITTER_SHADOWING_CORRELATION_M)
    resolved.validate()
    common = common_mode or CommonModeSettings()
    common.validate()
    measurement = measurement_settings or _default_measurement_settings()
    measurement.validate()
    stored_campaign_id = scope.stored_campaign_id()
    batch = solve_batch_id or "_".join(
        part
        for part in ("emitters", datetime.now(UTC).strftime("%Y%m%d_%H%M%S"), stored_campaign_id)
        if part
    )
    refreshed = materialise_emitter_measurements(
        database_path=database_path, settings=measurement, scope=scope
    )

    connection = connect_emitter_database(_database(database_path))
    try:
        emitters = list_emitters(connection)
        if emitter_keys is not None:
            wanted = set(emitter_keys)
            missing = sorted(wanted - {emitter["emitter_key"] for emitter in emitters})
            if missing:
                raise EmitterError(f"unknown emitter(s): {', '.join(missing)}")
            emitters = [emitter for emitter in emitters if emitter["emitter_key"] in wanted]

        usable_by: dict[str, list[dict[str, Any]]] = {}
        excluded_by: dict[str, int] = {}
        for emitter in emitters:
            emitter_id = int(emitter["emitter_id"])
            usable = fetch_emitter_measurements(connection, emitter_id, scope=scope)
            everything = fetch_emitter_measurements(
                connection, emitter_id, usable_only=False, scope=scope
            )
            usable_by[emitter["emitter_key"]] = usable
            excluded_by[emitter["emitter_key"]] = len(everything) - len(usable)

        results: dict[str, Any] = {}

        def solve(emitter: dict[str, Any], offsets: dict[str, float]) -> dict[str, Any]:
            row, result = _solve_emitter(
                emitter=emitter,
                usable=usable_by[emitter["emitter_key"]],
                excluded=excluded_by[emitter["emitter_key"]],
                settings=resolved,
                level_metric=measurement.level_metric,
                offsets=offsets,
                model_position_uncertainty=model_position_uncertainty,
            )
            results[emitter["emitter_key"]] = result
            return row

        rows = {emitter["emitter_key"]: solve(emitter, {}) for emitter in emitters}
        offsets = estimate_offsets(_residuals_by_run(list(rows.values())), common)
        applied = {
            run_id: offset.offset_db for run_id, offset in offsets.items() if offset.applied
        }
        if applied:
            for emitter in emitters:
                key = emitter["emitter_key"]
                if not any(str(item["survey_run_id"]) in applied for item in usable_by[key]):
                    continue
                row = solve(emitter, applied)
                row["warnings"].append(
                    "levels were corrected for a per-stop common-mode offset at "
                    + ", ".join(
                        f"{run_id} ({applied[run_id]:+.1f} dB)" for run_id in sorted(applied)
                    )
                )
                rows[key] = row

        ordered = [rows[emitter["emitter_key"]] for emitter in emitters]
        for row in ordered:
            row["campaign_id"] = stored_campaign_id
            _store_emitter_solution(connection, solve_batch_id=batch, row=row)
        connection.commit()
    finally:
        connection.close()

    report = {
        "tool": "dmr-iq-surveyor",
        "tool_version": __version__,
        "solve_batch_id": batch,
        "campaign_id": stored_campaign_id,
        "scope": scope.label,
        "method": METHOD,
        "source_model": SOURCE_MODEL,
        "geolocation_maturity": GEOLOCATION_MATURITY,
        "generated_at": datetime.now(UTC).isoformat(),
        "measurement_summary": refreshed["summary"],
        "settings": resolved.to_dict(),
        "common_mode": summarise_common_mode(offsets),
        "solutions": [
            {key: value for key, value in row.items() if key != "geojson"} for row in ordered
        ],
    }
    if plan:
        built = _build_plan(
            # The planner names what it ranks by `site_key`; here that is the emitter.
            rows=[{**row, "site_key": row["emitter_key"]} for row in ordered],
            results=results,
            usable_by_site=usable_by,
            settings=resolved,
            plan_settings=plan_settings or PlanSettings(),
        )
        built["geojson"] = plan_to_geojson(built)
        report["plan"] = built
    if output_root is not None:
        destination = Path(output_root).expanduser().resolve()
        (destination / "reports").mkdir(parents=True, exist_ok=True)
        write_json(destination / "reports" / f"emitters_{batch}.json", report)
        write_json(
            destination / "reports" / f"emitters_{batch}.geojson",
            {
                "type": "FeatureCollection",
                "features": [
                    feature
                    for row in ordered
                    for feature in (row.get("geojson") or {}).get("features", [])
                ],
            },
        )
        report["output_dir"] = str(destination)
    return report


def latest_emitter_solutions(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    """The most recent stored solution per emitter, by insertion order."""
    return [
        dict(row)
        for row in connection.execute(
            """
            SELECT s.*, t.emitter_key
            FROM emitter_solutions s
            JOIN emitter_targets t ON t.emitter_id = s.emitter_id
            WHERE s.emitter_solution_id IN (
                SELECT MAX(emitter_solution_id) FROM emitter_solutions GROUP BY emitter_id
            )
            ORDER BY t.frequency_hz, t.emitter_key
            """
        )
    ]


__all__ = [
    "ATTRIBUTION_AMBIGUOUS_NEIGHBOUR",
    "ATTRIBUTION_FREQUENCY_MATCH",
    "DEFAULT_TOLERANCE_HZ",
    "EMITTER_LEVEL_METRIC",
    "EMITTER_SHADOWING_CORRELATION_M",
    "EMISSIONS",
    "EMISSION_CONTINUOUS",
    "EMISSION_INTERMITTENT",
    "FLAG_HEARD_ON_FURTHER_FREQUENCY",
    "FLAG_HEARD_ON_SEVERAL_FREQUENCIES",
    "MAX_EMITTER_FREQUENCIES",
    "STATUS_NO_MEASUREMENTS",
    "USABILITY_ABSENCE_NOT_EVIDENCE",
    "EmitterError",
    "build_emitter_run_measurements",
    "check_further_frequencies",
    "combine_readings",
    "connect_emitter_database",
    "emitter_frequencies",
    "fetch_emitter_measurements",
    "get_emitter",
    "latest_emitter_solutions",
    "list_emitters",
    "position_sigma_m",
    "materialise_emitter_measurements",
    "remove_emitter",
    "set_further_frequencies",
    "solve_emitters",
    "summarise_emitter_measurements",
    "upsert_emitter",
    "write_emitter_run_measurements",
]
