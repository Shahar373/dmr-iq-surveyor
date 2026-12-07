"""One emitter on several frequencies: a transmitting place whose transmitters take turns.

Pinned here: an emitter with no further frequency is measured exactly as it
was; one with further frequencies is heard when any of them is, at the level
read while on, and says which; a silence only counts when every frequency was
looked at; a live drive follows all of them and a Locate target is tuned,
profiled and pinned for the whole set.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import numpy as np
import pytest
from fixtures.device_probe import StubProbeRunner, present
from fixtures.geo_scenario import build_database
from typer.testing import CliRunner

from dmr_iq_surveyor.capture.device import DeviceSettings
from dmr_iq_surveyor.cli_app import app
from dmr_iq_surveyor.geo.emitters import (
    EMISSION_INTERMITTENT,
    FLAG_HEARD_BY_ENVELOPE_ONLY,
    FLAG_HEARD_ON_FURTHER_FREQUENCY,
    FLAG_HEARD_ON_SEVERAL_FREQUENCIES,
    FLAG_LEVEL_WHILE_ON,
    MAX_EMITTER_FREQUENCIES,
    USABILITY_ABSENCE_NOT_EVIDENCE,
    EmitterError,
    _residuals_by_frequency,
    build_emitter_run_measurements,
    combine_readings,
    connect_emitter_database,
    emitter_frequencies,
    get_emitter,
    list_emitters,
    remove_emitter,
    set_further_frequencies,
    upsert_emitter,
)
from dmr_iq_surveyor.geo.locate import (
    LocateError,
    auto_tuning,
    band_profile_mapping,
    check_tuning,
    connect_locate_database,
    prepare_target,
    profile_name,
)
from dmr_iq_surveyor.geo.measurements import (
    USABILITY_AMBIGUOUS,
    USABILITY_NOT_COVERED,
    USABILITY_USABLE,
    MeasurementSettings,
)
from dmr_iq_surveyor.live.session import LiveSession, LiveSettings, Position
from dmr_iq_surveyor.survey.burst import burst_for_frequency, reference_frequencies
from dmr_iq_surveyor.survey.profiles import BandProfile, SiteProfile
from dmr_iq_surveyor.web.service import FieldService, FieldSettings, _target_in_bin

RATE = 200_000.0
TARGET = 867_762_500.0
CENTER = TARGET - 70_000.0
# Another repeater of the same site, three channels below the target.
SITE_B = TARGET - 37_500.0


# ---------------------------------------------------------------- declaring


def _emitters(tmp_path: Path) -> sqlite3.Connection:
    return connect_emitter_database(tmp_path / "emitters.sqlite3")


def test_an_emitter_has_one_frequency_until_told_otherwise(tmp_path: Path) -> None:
    connection = _emitters(tmp_path)
    emitter = upsert_emitter(connection, emitter_key="site", frequency_hz=469.35e6)
    assert emitter["further_frequencies_hz"] == []
    assert emitter_frequencies(emitter) == [469.35e6]

    emitter = set_further_frequencies(connection, "site", [469.5e6, 469.3625e6, 469.35e6])
    # Sorted, and the emitter's own frequency is not repeated among them.
    assert emitter["further_frequencies_hz"] == [469.3625e6, 469.5e6]
    assert emitter_frequencies(emitter) == [469.35e6, 469.3625e6, 469.5e6]
    assert list_emitters(connection)[0]["further_frequencies_hz"] == [469.3625e6, 469.5e6]

    # Re-declaring the emitter keeps them; an empty list takes them away.
    upsert_emitter(connection, emitter_key="site", frequency_hz=469.35e6, label="renamed")
    assert get_emitter(connection, "site")["further_frequencies_hz"] == [469.3625e6, 469.5e6]
    assert set_further_frequencies(connection, "site", [])["further_frequencies_hz"] == []
    connection.close()


def test_frequencies_that_would_be_ambiguous_are_refused_and_nothing_is_written(
    tmp_path: Path,
) -> None:
    connection = _emitters(tmp_path)
    upsert_emitter(connection, emitter_key="site", frequency_hz=469.35e6)
    upsert_emitter(connection, emitter_key="other", frequency_hz=469.5e6)
    set_further_frequencies(connection, "site", [469.4e6])
    with pytest.raises(EmitterError, match="one channel counted twice"):
        set_further_frequencies(connection, "site", [469.353e6])
    with pytest.raises(EmitterError, match="declared for emitter 'other'"):
        set_further_frequencies(connection, "site", [469.4e6, 469.503e6])
    with pytest.raises(EmitterError, match="positive number"):
        set_further_frequencies(connection, "site", [0.0])
    with pytest.raises(EmitterError, match=f"at most {MAX_EMITTER_FREQUENCIES}"):
        set_further_frequencies(
            connection, "site", [470e6 + 25_000.0 * index for index in range(12)]
        )
    with pytest.raises(EmitterError, match="unknown emitter"):
        set_further_frequencies(connection, "nobody", [469.4e6])
    assert get_emitter(connection, "site")["further_frequencies_hz"] == [469.4e6]

    remove_emitter(connection, "site")
    assert connection.execute("SELECT COUNT(*) FROM emitter_frequencies").fetchone()[0] == 0
    connection.close()


def test_an_existing_database_gains_the_table_and_column_in_place(tmp_path: Path) -> None:
    path = tmp_path / "old.sqlite3"
    connection = connect_emitter_database(path)
    upsert_emitter(connection, emitter_key="kept", frequency_hz=469.35e6)
    connection.execute("DROP TABLE emitter_frequencies")
    connection.execute("ALTER TABLE emitter_measurements DROP COLUMN heard_frequencies_json")
    connection.commit()
    connection.close()

    connection = connect_emitter_database(path)
    assert get_emitter(connection, "kept")["further_frequencies_hz"] == []
    columns = {row[1] for row in connection.execute("PRAGMA table_info(emitter_measurements)")}
    assert "heard_frequencies_json" in columns
    connection.close()


# ---------------------------------------------------------------- combining


def test_one_reading_comes_back_as_it_is() -> None:
    only = combine_readings([{"frequency_hz": 1e8, "level_db": 12.34, "level_bins": 0}])
    assert only == {
        "level_db": 12.34, "while_on": False, "frequency_hz": 1e8, "heard_hz": [1e8]
    }
    assert combine_readings([]) is None


def test_levels_read_while_on_are_pooled_by_the_time_they_were_read_over() -> None:
    pooled = combine_readings([
        {"frequency_hz": 1e8, "level_db": 10.0, "level_bins": 30},
        {"frequency_hz": 2e8, "level_db": 20.0, "level_bins": 10},
        # A window average on a third frequency does not enter a level read while on.
        {"frequency_hz": 3e8, "level_db": 30.0, "level_bins": 0},
    ])
    assert pooled["while_on"] is True
    assert pooled["level_db"] == pytest.approx(10 * np.log10((30 * 10 + 10 * 100) / 40))
    assert pooled["frequency_hz"] == 1e8, "the one read over the longest"
    assert pooled["heard_hz"] == [1e8, 2e8, 3e8]
    # Not the strongest: two equal readings give that level, not more.
    same = combine_readings([
        {"frequency_hz": 1e8, "level_db": 14.0, "level_bins": 5},
        {"frequency_hz": 2e8, "level_db": 14.0, "level_bins": 50},
    ])
    assert same["level_db"] == pytest.approx(14.0)


def test_window_averages_alone_give_the_strongest() -> None:
    strongest = combine_readings([
        {"frequency_hz": 1e8, "level_db": 6.0, "level_bins": 0},
        {"frequency_hz": 2e8, "level_db": 11.0, "level_bins": 0},
    ])
    assert strongest["level_db"] == 11.0
    assert strongest["frequency_hz"] == 2e8
    assert strongest["while_on"] is False


def test_reference_channels_keep_clear_of_the_sites_other_frequencies() -> None:
    plain = reference_frequencies(
        TARGET, sample_rate_hz=2e6, center_frequency_hz=TARGET - 100e3, bandwidth_hz=12_500.0
    )
    other = plain[0]
    avoiding = reference_frequencies(
        TARGET, sample_rate_hz=2e6, center_frequency_hz=TARGET - 100e3, bandwidth_hz=12_500.0,
        avoid_hz=[other + 6_250.0],
    )
    assert other not in avoiding
    assert len(avoiding) == len(plain)
    assert all(abs(each - (other + 6_250.0)) >= 18_750.0 for each in avoiding)


def test_a_run_carries_a_burst_measurement_for_each_followed_frequency() -> None:
    first = {"schema": 1, "frequency_hz": TARGET, "detected": False}
    second = {"schema": 1, "frequency_hz": SITE_B, "detected": True, "level_db": 9.0}
    settings = {"burst": first, "bursts": [first, second]}
    assert burst_for_frequency(settings, TARGET, 6_250.0) is first
    assert burst_for_frequency(settings, SITE_B + 1_000.0, 6_250.0) is second
    assert burst_for_frequency(settings, SITE_B + 20_000.0, 6_250.0) is None
    assert burst_for_frequency({"burst": first}, SITE_B, 6_250.0) is None


# ---------------------------------------------------------------- a live drive


def _band() -> BandProfile:
    return BandProfile(
        name="site_test",
        label="site",
        start_frequency_hz=CENTER - 90_000.0,
        stop_frequency_hz=CENTER + 90_000.0,
        raster_spacings_hz=[12500.0, 6250.0],
        detection_overrides={
            "scan_step_hz": 6250.0,
            "integration_width_hz": 12500.0,
            "min_p95_channel_snr_db": 9.0,
            "min_average_channel_snr_db": 4.0,
            "merge_tolerance_hz": 4000.0,
        },
        segment_seconds=1.0,
        segment_stride_seconds=1.0,
        max_segments=40,
    )


class _ParkedAtASite:
    """A parked receiver beside a site that beacons 30 ms every two seconds on
    one of its frequencies -- not the one the target was first declared on."""

    def __init__(self, beacon_hz: float | None) -> None:
        self.beacon_hz = beacon_hz
        self.now = 0.0
        self._phase = 0
        self._rng = np.random.default_rng(11)

    def position(self) -> Position:
        return Position(latitude=32.0700, longitude=34.8000, at=self.now)

    def clock(self) -> float:
        return self.now

    def open(self, settings: DeviceSettings) -> None:
        settings.validate()

    def read_stream_chunk(self, max_frames: int) -> np.ndarray:
        self.now += max_frames / RATE
        when = np.arange(self._phase, self._phase + max_frames) / RATE
        self._phase += max_frames
        out = self._rng.normal(scale=0.02, size=max_frames) + 1j * self._rng.normal(
            scale=0.02, size=max_frames
        )
        if self.beacon_hz is not None:
            keyed = np.mod(when + 0.3, 2.0) < 0.030
            out = out + 0.05 * np.exp(2j * np.pi * (self.beacon_hz - CENTER) * when) * keyed
        return out.astype(np.complex64)

    def close(self) -> None:
        pass


def _drive(database: Path, beacon_hz: float | None, **settings) -> tuple[object, list[dict]]:
    connection = build_database(database)
    device = _ParkedAtASite(beacon_hz)
    bins: list[dict] = []
    session = LiveSession(
        session_id="s",
        settings=LiveSettings(
            center_frequency_hz=CENTER,
            sample_rate_hz=RATE,
            window_seconds=1.0,
            min_windows_per_bin=2,
            max_windows_per_bin=8,
            fft_size=4096,
            frames_per_window=8,
            chunk_frames=200_000,
            if_gain_reduction_db=26.0,
            lna_state=8,
            grid_anchor_latitude=32.0700,
            grid_anchor_longitude=34.8000,
            **settings,
        ),
        band=_band(),
        site=SiteProfile(site_id="mobile", label="mobile"),
        database_path=database,
        position_provider=device.position,
        device=device,
        clock=device.clock,
        on_bin=bins.append,
    )
    stats = session.run(stop=lambda: device.now >= 12.0, connection=connection)
    connection.close()
    return stats, bins


def _only_run(database: Path) -> tuple[str, dict]:
    connection = connect_emitter_database(database)
    try:
        (row,) = connection.execute(
            "SELECT survey_run_id, settings_json FROM survey_runs "
            "WHERE survey_run_id LIKE 'live_%'"
        ).fetchall()
        return row["survey_run_id"], json.loads(row["settings_json"] or "{}")
    finally:
        connection.close()


def test_a_drive_following_a_sites_frequencies_hears_it_wherever_it_is(tmp_path: Path) -> None:
    """The site sits on its second frequency for the whole bin. Followed on the
    first alone it is silent; followed on both it is heard, on the second."""
    database = tmp_path / "site.sqlite3"
    stats, bins = _drive(
        database, SITE_B, burst_frequency_hz=TARGET, burst_further_frequencies_hz=(SITE_B,)
    )
    assert stats.bins_written == 1
    assert stats.burst_windows == 8

    run_id, settings = _only_run(database)
    assert settings["burst"]["frequency_hz"] == TARGET
    assert settings["burst"]["detected"] is False
    assert [item["frequency_hz"] for item in settings["bursts"]] == [TARGET, SITE_B]
    heard_on_b = settings["bursts"][1]
    assert heard_on_b["detected"] is True
    assert heard_on_b["transmissions"] == 4
    assert bins[0]["bursts"] == settings["bursts"]

    connection = connect_emitter_database(database)
    upsert_emitter(
        connection, emitter_key="site", frequency_hz=TARGET, emission=EMISSION_INTERMITTENT
    )
    # Declared on the one frequency: silent, and for an intermittent emitter
    # that says nothing.
    (alone,) = build_emitter_run_measurements(connection, run_id)
    assert alone["detected"] is False
    assert alone["usability"] == USABILITY_ABSENCE_NOT_EVIDENCE
    assert alone["heard_frequencies"] == []

    set_further_frequencies(connection, "site", [SITE_B])
    (row,) = build_emitter_run_measurements(connection, run_id)
    assert row["detected"] is True
    assert row["usability"] == USABILITY_USABLE
    assert row["level_db"] == pytest.approx(heard_on_b["level_db"])
    assert row["frequency_hz"] == TARGET, "the emitter is still named by its own frequency"
    assert row["heard_frequencies"] == [SITE_B]
    assert {FLAG_LEVEL_WHILE_ON, FLAG_HEARD_BY_ENVELOPE_ONLY, FLAG_HEARD_ON_FURTHER_FREQUENCY} <= (
        set(row["quality_flags"])
    )
    assert FLAG_HEARD_ON_SEVERAL_FREQUENCIES not in row["quality_flags"]
    assert "declared on 2 frequencies" in row["attribution_detail"]
    assert f"{SITE_B / 1e6:.6f}" in row["attribution_detail"]

    # Declared continuous, the site is still read from its envelopes: each
    # of its frequencies is bursty whatever the site is as a whole.
    upsert_emitter(connection, emitter_key="site", frequency_hz=TARGET)
    (steady,) = build_emitter_run_measurements(connection, run_id)
    assert steady["detected"] is True
    assert steady["level_db"] == pytest.approx(heard_on_b["level_db"])
    connection.close()

    # What the HUD says of this bin is what the measurement says.
    target = {
        "frequency_hz": TARGET, "further_frequencies_hz": [SITE_B], "tolerance_hz": 6_250.0,
        "emission": "intermittent",
    }
    status = _target_in_bin(bins[0], target)
    assert status["heard"] is True
    assert status["heard_on_hz"] == [SITE_B]
    assert status["level_db"] == pytest.approx(heard_on_b["level_db"], abs=0.06)
    assert status["burst"]["burst_ms_median"] == heard_on_b["burst_ms_median"]
    alone_status = _target_in_bin(bins[0], {**target, "further_frequencies_hz": []})
    assert alone_status["heard"] is False
    assert "heard_on_hz" not in alone_status


def test_a_silence_counts_only_when_every_frequency_was_looked_at(tmp_path: Path) -> None:
    database = tmp_path / "silent.sqlite3"
    _drive(database, None, burst_frequency_hz=TARGET, burst_further_frequencies_hz=(SITE_B,))
    run_id, settings = _only_run(database)
    assert [item["detected"] for item in settings["bursts"]] == [False, False]

    connection = connect_emitter_database(database)
    upsert_emitter(connection, emitter_key="site", frequency_hz=TARGET)
    set_further_frequencies(connection, "site", [SITE_B])
    (row,) = build_emitter_run_measurements(connection, run_id)
    assert row["detected"] is False
    assert row["usability"] == USABILITY_USABLE, "continuous, and both frequencies were covered"

    # With a guard that leaves the target's own frequency outside the
    # measured passband, the site may have been there: the silence on the
    # other bounds nothing.
    narrow = MeasurementSettings(level_metric="excess_snr_db", passband_guard_hz=45_000.0)
    (row,) = build_emitter_run_measurements(connection, run_id, narrow)
    assert row["usability"] == USABILITY_NOT_COVERED
    assert "1 of the emitter's 2 frequencies" in row["exclusion_reason"]
    connection.close()


def test_a_site_heard_on_its_covered_frequency_is_usable(tmp_path: Path) -> None:
    database = tmp_path / "edge.sqlite3"
    _drive(database, SITE_B, burst_frequency_hz=TARGET, burst_further_frequencies_hz=(SITE_B,))
    run_id, _ = _only_run(database)
    connection = connect_emitter_database(database)
    upsert_emitter(connection, emitter_key="site", frequency_hz=TARGET)
    set_further_frequencies(connection, "site", [SITE_B])
    narrow = MeasurementSettings(level_metric="excess_snr_db", passband_guard_hz=45_000.0)
    (row,) = build_emitter_run_measurements(connection, run_id, narrow)
    assert row["detected"] is True
    assert row["usability"] == USABILITY_USABLE
    connection.close()


def test_another_emitter_on_one_of_the_frequencies_makes_both_ambiguous(tmp_path: Path) -> None:
    database = tmp_path / "ambiguous.sqlite3"
    _drive(database, SITE_B, burst_frequency_hz=TARGET, burst_further_frequencies_hz=(SITE_B,))
    run_id, _ = _only_run(database)
    connection = connect_emitter_database(database)
    upsert_emitter(connection, emitter_key="site", frequency_hz=TARGET)
    set_further_frequencies(connection, "site", [SITE_B])
    # Declared afterwards, from the command line, on the site's second frequency.
    upsert_emitter(connection, emitter_key="late", frequency_hz=SITE_B + 2_000.0)
    rows = {row["emitter_key"]: row for row in build_emitter_run_measurements(connection, run_id)}
    assert rows["site"]["usability"] == USABILITY_AMBIGUOUS
    assert rows["late"]["usability"] == USABILITY_AMBIGUOUS
    connection.close()


def test_further_channels_need_a_first_one_and_must_lie_inside_the_capture() -> None:
    with pytest.raises(ValueError, match="needs burst_frequency_hz"):
        LiveSettings(
            center_frequency_hz=CENTER, sample_rate_hz=RATE,
            burst_further_frequencies_hz=(SITE_B,),
        ).validate()
    with pytest.raises(ValueError, match="outside the capture"):
        LiveSettings(
            center_frequency_hz=CENTER, sample_rate_hz=RATE, burst_frequency_hz=TARGET,
            burst_further_frequencies_hz=(CENTER + RATE,),
        ).validate()


def test_residuals_are_reported_per_frequency_for_a_site_only() -> None:
    site = {"frequency_hz": 1e8, "further_frequencies_hz": [2e8]}
    usable = [
        {"survey_run_id": "a", "heard_frequencies_json": "[100000000.0]"},
        {"survey_run_id": "b", "heard_frequencies_json": "[200000000.0, 100000000.0]"},
        {"survey_run_id": "c", "heard_frequencies_json": "[200000000.0]"},
        {"survey_run_id": "d", "heard_frequencies_json": "[]"},
    ]
    residuals = [
        {"survey_run_id": "a", "residual_db": -1.0},
        {"survey_run_id": "b", "residual_db": 2.0},
        {"survey_run_id": "c", "residual_db": 4.0},
        {"survey_run_id": "d", "exceedance_db": 0.0},
    ]
    assert _residuals_by_frequency(site, usable, residuals) == [
        {"frequency_hz": 1e8, "detections": 1, "residual_median_db": -1.0},
        {"frequency_hz": 2e8, "detections": 2, "residual_median_db": 3.0},
    ]
    assert _residuals_by_frequency({"frequency_hz": 1e8}, usable, residuals) == []


# ---------------------------------------------------------------- a Locate target


def _target(connection: sqlite3.Connection, tmp_path: Path, **payload) -> dict:
    return prepare_target(
        connection, frequency_hz=469.35e6, output_root=tmp_path / "out",
        gain_in_force=(40.0, 3), payload=payload,
    )


def test_a_site_is_tuned_to_its_middle_clear_of_the_dc_spike() -> None:
    assert auto_tuning(469.35e6) == (469.25e6, 2e6), "one frequency: as it always was"
    centre, rate = auto_tuning(469.35e6, [469.3625e6, 469.5e6, 469.8875e6])
    assert rate == 2e6
    every = [469.35e6, 469.3625e6, 469.5e6, 469.8875e6]
    assert all(abs(each - centre) >= 62_500.0 for each in every)
    assert abs(centre - (min(every) + max(every)) / 2) <= 62_500.0
    check_tuning(469.35e6, centre, rate, every[1:])
    # Two frequencies whose midpoint is one of the site's own.
    centre, _ = auto_tuning(469.35e6, [469.45e6, 469.4e6])
    assert all(abs(each - centre) >= 62_500.0 for each in (469.35e6, 469.4e6, 469.45e6))
    with pytest.raises(LocateError, match="at most 1.10 MHz apart"):
        check_tuning(469.35e6, *auto_tuning(469.35e6, [471.0e6]), [471.0e6])


def test_a_sites_profile_covers_all_its_frequencies_and_names_none() -> None:
    assert profile_name("f469_350000") == "target_f469_350000"
    one = band_profile_mapping("f469_350000", 469.35e6)
    assert (one["start_frequency_hz"], one["stop_frequency_hz"]) == (469_100_000, 469_600_000)
    site = band_profile_mapping("f469_350000", 469.35e6, 12_500.0, [469.3625e6, 469.8875e6])
    assert (site["start_frequency_hz"], site["stop_frequency_hz"]) == (469_100_000, 470_137_500)
    assert site["name"].startswith("target_f469_350000_site3_")
    assert site["name"] != profile_name("f469_350000", 12_500.0, [469.3625e6, 469.9e6])
    assert site["detection"] == one["detection"]
    assert "frequencies" not in site and "channels" not in site


def test_a_target_takes_keeps_and_gives_up_its_further_frequencies(tmp_path: Path) -> None:
    connection = connect_locate_database(tmp_path / "db.sqlite3")
    first = _target(connection, tmp_path, emission="intermittent")
    assert first["further_frequencies_hz"] == []
    assert first["tuning"]["center_frequency_hz"] == 469.25e6

    site = _target(connection, tmp_path, further_frequencies_mhz=[469.8875, 469.3625, 469.35])
    assert site["further_frequencies_hz"] == [469.3625e6, 469.8875e6]
    assert site["campaign_id"] == first["campaign_id"], "no runs yet: the same campaign"
    assert site["tuning"]["source"] == "auto"
    assert site["tuning"]["center_frequency_hz"] != 469.25e6, "retuned to reach them all"
    assert Path(site["band_profile_path"]).name.startswith("target_f469_350000_site3_")
    assert Path(site["band_profile_path"]).is_file()
    assert site["emission"] == "intermittent"

    # Saying nothing keeps them; hertz are accepted as well as megahertz.
    assert _target(connection, tmp_path)["further_frequencies_hz"] == [469.3625e6, 469.8875e6]
    same = _target(connection, tmp_path, further_frequencies_hz=[469_887_500, 469_362_500])
    assert same["tuning"] == site["tuning"]

    for bad, reason in (
        ([471.0], "at most 1.10 MHz apart"),
        ([469.353], "one channel counted twice"),
        ("469.4", "must be a list of numbers"),
        (["x"], "must be a list of numbers"),
    ):
        with pytest.raises(LocateError, match=reason):
            _target(connection, tmp_path, further_frequencies_mhz=bad)
    assert _target(connection, tmp_path)["further_frequencies_hz"] == [469.3625e6, 469.8875e6]

    alone = _target(connection, tmp_path, further_frequencies_mhz=[])
    assert alone["further_frequencies_hz"] == []
    assert Path(alone["band_profile_path"]).name == "target_f469_350000.yaml"
    connection.close()


def test_a_frequency_beside_the_tuned_centre_moves_the_tuning(tmp_path: Path) -> None:
    """469.2625 MHz fits the capture a single 469.35 MHz target is tuned for,
    but 12.5 kHz from its centre, on the receiver's own spike."""
    connection = connect_locate_database(tmp_path / "db.sqlite3")
    assert _target(connection, tmp_path)["tuning"]["center_frequency_hz"] == 469.25e6
    site = _target(connection, tmp_path, further_frequencies_mhz=[469.2625])
    centre = site["tuning"]["center_frequency_hz"]
    assert all(abs(each - centre) >= 62_500.0 for each in (469.35e6, 469.2625e6))
    # A frequency far enough from the centre in force leaves it alone.
    far = _target(connection, tmp_path, further_frequencies_mhz=[469.2625, 469.5])
    assert far["tuning"]["center_frequency_hz"] == centre
    connection.close()


def test_a_sites_own_frequency_cannot_be_started_as_a_second_target(tmp_path: Path) -> None:
    connection = connect_locate_database(tmp_path / "db.sqlite3")
    _target(connection, tmp_path, further_frequencies_mhz=[469.5])
    with pytest.raises(LocateError, match="one of the frequencies of the target at 469.350000"):
        prepare_target(
            connection, frequency_hz=469.5e6, output_root=tmp_path / "out",
            gain_in_force=(40.0, 3),
        )
    assert [emitter["emitter_key"] for emitter in list_emitters(connection)] == ["f469_350000"]
    connection.close()


def test_the_set_of_frequencies_is_pinned_once_the_campaign_holds_runs(tmp_path: Path) -> None:
    connection = connect_locate_database(tmp_path / "db.sqlite3")
    site = _target(connection, tmp_path, further_frequencies_mhz=[469.3625])
    values = {
        row[1]: (0 if "INT" in row[2].upper() or "REAL" in row[2].upper() else "x")
        for row in connection.execute("PRAGMA table_info(survey_runs)")
        if row[3] and row[4] is None
    }
    values.update(survey_run_id="run1", campaign_id=site["campaign_id"])
    if "site_id" in values:
        connection.execute("INSERT OR IGNORE INTO sites (site_id) VALUES (?)", (values["site_id"],))
    connection.execute(
        f"INSERT INTO survey_runs ({', '.join(values)}) VALUES ({', '.join('?' for _ in values)})",
        list(values.values()),
    )
    connection.commit()

    with pytest.raises(LocateError, match="another set of frequencies"):
        _target(connection, tmp_path, further_frequencies_mhz=[469.3625, 469.5])
    with pytest.raises(LocateError, match="another set of frequencies"):
        _target(connection, tmp_path, further_frequencies_mhz=[])
    # The same set again is no change, and starting over is the way to another.
    assert _target(connection, tmp_path, further_frequencies_mhz=[469.3625])[
        "campaign_id"
    ] == site["campaign_id"]
    again = _target(
        connection, tmp_path, further_frequencies_mhz=[469.3625, 469.5], start_over=True
    )
    assert again["campaign_id"] != site["campaign_id"]
    assert again["further_frequencies_hz"] == [469.3625e6, 469.5e6]
    connection.close()


# ---------------------------------------------------------------- the field service


def _service(tmp_path: Path) -> FieldService:
    database = tmp_path / "db.sqlite3"
    build_database(database).close()
    return FieldService(
        FieldSettings(
            database_path=database, output_root=tmp_path / "out",
            recordings_dir=tmp_path / "rec", band="central_800",
            center_frequency_hz=867_406_250.0, sample_rate_hz=5_000_000.0,
            if_gain_reduction_db=40.0, lna_state=4, campaign_id="startup_round",
        ),
        probe_runner=StubProbeRunner(present("fake SDR")),
    )


def test_a_site_target_is_followed_on_all_its_frequencies_however_declared(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path)
    try:
        service.select_locate_target({"frequency_mhz": 469.35})
        plain = service.live_settings({})
        assert plain.burst_frequency_hz is None, "one continuous frequency: nothing followed"

        active = service.select_locate_target(
            {"frequency_mhz": 469.35, "further_frequencies_mhz": [469.3625, 469.5]}
        )["active"]
        assert active["emission"] == "continuous"
        assert active["further_frequencies_hz"] == [469.3625e6, 469.5e6]
        live = service.live_settings({})
        assert live.burst_frequency_hz == 469.35e6
        assert live.burst_further_frequencies_hz == (469.3625e6, 469.5e6)
        assert live.center_frequency_hz == active["tuning"]["center_frequency_hz"]
        assert service.settings.band == active["band_profile_path"]
        assert service._locate_calibration_targets(
            live.center_frequency_hz, live.sample_rate_hz
        ) == [469.35e6, 469.3625e6, 469.5e6]
        listed = service.locate_targets()
        assert listed["active"]["further_frequencies_hz"] == [469.3625e6, 469.5e6]
    finally:
        service.close()


def test_the_hud_reads_a_spectrum_level_on_any_of_the_frequencies() -> None:
    target = {
        "frequency_hz": 469.35e6, "further_frequencies_hz": [469.5e6], "tolerance_hz": 6_250.0,
        "emission": "continuous",
    }
    levels = [{"frequency_hz": 469.501e6, "snr_db": 15.2, "excess_snr_db": 14.1}]
    heard = _target_in_bin({"survey_run_id": "b1", "levels": levels}, target)
    assert heard["heard"] is True
    assert heard["level_db"] == 14.1
    assert heard["heard_on_hz"] == [469.5e6]
    silent = _target_in_bin({"survey_run_id": "b2", "levels": []}, target)
    assert silent["heard"] is False
    assert silent["heard_on_hz"] == []
    assert silent["absence_is_evidence"] is True


# ---------------------------------------------------------------- the command line


def test_cli_shows_sets_and_clears_an_emitters_frequencies(tmp_path: Path) -> None:
    database = str(tmp_path / "cli.sqlite3")
    runner = CliRunner()
    added = runner.invoke(
        app, ["geo", "emitter", "add", "site", "--frequency-mhz", "469.35", "--database", database]
    )
    assert added.exit_code == 0, added.output
    base = ["geo", "emitter", "frequencies", "site", "--database", database]

    shown = runner.invoke(app, base)
    assert shown.exit_code == 0, shown.output
    assert "469.350000 MHz" in shown.output

    result = runner.invoke(app, [*base, "--also-mhz", "469.3625", "--also-mhz", "469.5"])
    assert result.exit_code == 0, result.output
    assert "469.362500" in result.output and "469.500000" in result.output
    connection = connect_emitter_database(database)
    assert get_emitter(connection, "site")["further_frequencies_hz"] == [469.3625e6, 469.5e6]
    connection.close()

    refused = runner.invoke(app, [*base, "--also-mhz", "469.351"])
    assert refused.exit_code == 1
    assert "counted twice" in " ".join(refused.output.split())
    both = runner.invoke(app, [*base, "--clear", "--also-mhz", "469.4"])
    assert both.exit_code == 1

    cleared = runner.invoke(app, [*base, "--clear"])
    assert cleared.exit_code == 0, cleared.output
    connection = connect_emitter_database(database)
    assert get_emitter(connection, "site")["further_frequencies_hz"] == []
    connection.close()
