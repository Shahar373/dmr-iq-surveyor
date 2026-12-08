"""A channel followed sample by sample: its bursts, their pattern, their level."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest
from fixtures.geo_scenario import build_database
from fixtures.synthetic import SyntheticTone, write_synthetic_iq_wav
from typer.testing import CliRunner

from dmr_iq_surveyor.capture.device import DeviceSettings
from dmr_iq_surveyor.cli_app import app
from dmr_iq_surveyor.geo.emitters import (
    EMISSION_INTERMITTENT,
    FLAG_HEARD_BY_ENVELOPE_ONLY,
    FLAG_LEVEL_WHILE_ON,
    build_emitter_run_measurements,
    connect_emitter_database,
    upsert_emitter,
)
from dmr_iq_surveyor.geo.measurements import USABILITY_USABLE
from dmr_iq_surveyor.live.session import LiveSession, LiveSettings, Position
from dmr_iq_surveyor.survey.burst import (
    BurstSettings,
    TargetEnvelope,
    burst_for_frequency,
    find_runs,
    level_offset_db,
    profile_recording,
    reference_frequencies,
    scan_frequencies,
    summarise_bursts,
)
from dmr_iq_surveyor.survey.profiles import BandProfile, SiteProfile
from dmr_iq_surveyor.web.service import _target_in_bin

RATE = 200_000.0
TARGET = 867_762_500.0
CENTER = TARGET - 70_000.0
WINDOW = round(RATE)


def _envelope() -> TargetEnvelope:
    return TargetEnvelope(frequency_hz=TARGET, sample_rate_hz=RATE, center_frequency_hz=CENTER)


def _window(
    rng: np.random.Generator,
    index: int,
    snr_db: float | None,
    keyed,
    *,
    width_hz: float | None = None,
) -> np.ndarray:
    """One second of unit-power noise plus a keyed signal on the target.

    `snr_db` is the signal's power over the noise in a 12.5 kHz channel while
    it is on. `keyed(t)` says when it is on, `t` in seconds since the start.
    """
    noise = (rng.standard_normal(WINDOW) + 1j * rng.standard_normal(WINDOW)) / math.sqrt(2.0)
    if snr_db is None:
        return noise.astype(np.complex64)
    when = index + np.arange(WINDOW) / RATE
    amplitude = math.sqrt(10.0 ** (snr_db / 10.0) * 12_500.0 / RATE)
    carrier = np.exp(2j * np.pi * (TARGET - CENTER) * when)
    if width_hz:
        # A signal with some width, not a tone: slow random modulation.
        spectrum = rng.standard_normal(WINDOW) + 1j * rng.standard_normal(WINDOW)
        spectrum[np.abs(np.fft.fftfreq(WINDOW, 1.0 / RATE)) > width_hz / 2.0] = 0.0
        shape = np.fft.ifft(spectrum)
        carrier = carrier * shape / math.sqrt(float(np.mean(np.abs(shape) ** 2)))
    return (noise + amplitude * carrier * keyed(when)).astype(np.complex64)


def _summary(windows: list[np.ndarray], envelope: TargetEnvelope | None = None) -> dict:
    envelope = envelope or _envelope()
    measured = [envelope.measure(samples, ordinal=index) for index, samples in enumerate(windows)]
    return summarise_bursts(
        measured,
        frequency_hz=TARGET,
        settings=envelope.settings,
        window_seconds=1.0,
        # Stated over 12.5 kHz, the width `_window` defines its S/N in.
        level_offset=level_offset_db(envelope.level_width_hz, 12_500.0),
    )


def _always(when: np.ndarray) -> np.ndarray:
    return np.ones_like(when, dtype=bool)


def _train(when: np.ndarray) -> np.ndarray:
    return np.mod(when, 0.060) < 0.030


# ------------------------------------------------------------------ the module


def test_runs_are_found_with_their_start_and_length() -> None:
    on = np.array([0, 1, 1, 1, 0, 1, 1, 0, 1, 1, 1, 1], dtype=bool)
    assert find_runs(on, 3) == [(1, 3), (8, 4)]
    assert find_runs(np.zeros(5, dtype=bool), 2) == []


def test_reference_channels_avoid_the_dc_spike_and_the_capture_edge() -> None:
    found = reference_frequencies(
        TARGET, sample_rate_hz=RATE, center_frequency_hz=CENTER, bandwidth_hz=12_500.0
    )
    assert found, "something to read the noise from"
    for frequency in found:
        offset = frequency - CENTER
        assert abs(offset) >= 1.5 * 12_500.0
        assert abs(offset) <= 0.4 * RATE


def test_a_carrier_is_on_all_the_time_at_its_own_level() -> None:
    rng = np.random.default_rng(1)
    summary = _summary([_window(rng, index, 15.0, _always) for index in range(3)])
    assert summary["detected"] is True
    assert summary["on_fraction"] > 0.98
    assert summary["transmissions"] == 1
    assert summary["level_db"] == pytest.approx(15.0, abs=0.5)


@pytest.mark.parametrize("snr_db", [8.0, 15.0, 40.0])
def test_a_tdma_train_reads_the_level_of_its_bursts_not_of_its_average(snr_db: float) -> None:
    """30 ms on, 30 ms off: half the time on, and the level is the on-level.
    At 40 dB too -- a strong signal must not raise its own noise estimate."""
    rng = np.random.default_rng(2)
    summary = _summary([_window(rng, index, snr_db, _train) for index in range(3)])
    assert summary["detected"] is True
    assert summary["on_fraction"] == pytest.approx(0.5, abs=0.04)
    assert summary["burst_ms_median"] == pytest.approx(30.0, abs=2.5)
    assert summary["burst_period_ms_median"] == pytest.approx(60.0, abs=2.5)
    assert summary["transmissions"] == 1, "a train is one transmission"
    assert summary["level_db"] == pytest.approx(snr_db, abs=0.6)


def test_the_level_does_not_depend_on_how_wide_the_signal_is() -> None:
    rng = np.random.default_rng(3)
    levels = [
        _summary([_window(rng, index, 20.0, _always, width_hz=width) for index in range(3)])[
            "level_db"
        ]
        for width in (3_000.0, 8_000.0, 11_000.0)
    ]
    assert max(levels) - min(levels) < 0.8
    assert levels[1] == pytest.approx(20.0, abs=0.7)


def test_short_beacons_are_heard_and_their_pattern_is_measured() -> None:
    """A 30 ms burst every two seconds: under 2 % of the time on the air.
    Nothing about it was declared; length and interval come out measured."""
    rng = np.random.default_rng(4)

    def beacon(when: np.ndarray) -> np.ndarray:
        return np.mod(when + 0.3, 2.0) < 0.030

    summary = _summary([_window(rng, index, 12.0, beacon) for index in range(8)])
    assert summary["detected"] is True
    assert summary["bursts"] == 4
    assert summary["transmissions"] == 4
    assert summary["burst_ms_median"] == pytest.approx(30.0, abs=2.5)
    assert summary["transmission_interval_seconds_median"] == pytest.approx(2.0, abs=0.01)
    assert summary["on_fraction"] < 0.03
    assert summary["level_db"] == pytest.approx(12.0, abs=1.0)
    assert summary["windows_on"] == 4


def test_a_burst_across_a_window_boundary_is_one_burst() -> None:
    rng = np.random.default_rng(5)

    def straddling(when: np.ndarray) -> np.ndarray:
        return (when > 0.9) & (when < 1.1)

    summary = _summary([_window(rng, index, 15.0, straddling) for index in range(2)])
    assert summary["bursts"] == 1
    assert summary["burst_ms_median"] == pytest.approx(200.0, abs=5.0)


def test_noise_alone_is_not_a_burst() -> None:
    rng = np.random.default_rng(6)
    summary = _summary([_window(rng, index, None, _always) for index in range(40)])
    assert summary["detected"] is False
    assert summary["level_db"] is None
    assert summary["bursts"] == 0


def test_an_impulse_across_the_band_is_not_the_channel() -> None:
    rng = np.random.default_rng(7)
    samples = _window(rng, 0, None, _always)
    samples[40_000:42_000] *= 8.0  # 10 ms of everything, everywhere
    measured = _envelope().measure(samples)
    assert measured.runs == []
    assert measured.vetoed_bins > 0


def test_a_run_only_carries_a_burst_measurement_for_its_own_frequency() -> None:
    burst = {"schema": 1, "frequency_hz": TARGET, "detected": True, "level_db": 9.0}
    settings = {"burst": burst}
    assert burst_for_frequency(settings, TARGET + 1_000.0, 6_250.0) is burst
    assert burst_for_frequency(settings, TARGET + 20_000.0, 6_250.0) is None
    assert burst_for_frequency({}, TARGET, 6_250.0) is None
    assert burst_for_frequency({"burst": {**burst, "schema": 99}}, TARGET, 6_250.0) is None


def test_settings_are_validated() -> None:
    with pytest.raises(ValueError, match="gate_db"):
        BurstSettings(gate_db=0.0).validate()
    with pytest.raises(ValueError, match="min_run_bins"):
        BurstSettings(min_run_bins=1).validate()


# ------------------------------------------------------------- the live drive


def _band() -> BandProfile:
    return BandProfile(
        name="burst_test",
        label="burst",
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


class _ParkedBeacon:
    """A parked receiver hearing a 30 ms burst every two seconds."""

    def __init__(self) -> None:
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
        keyed = np.mod(when + 0.3, 2.0) < 0.030
        tone = 0.05 * np.exp(2j * np.pi * (TARGET - CENTER) * when) * keyed
        noise = self._rng.normal(scale=0.02, size=max_frames) + 1j * self._rng.normal(
            scale=0.02, size=max_frames
        )
        return (tone + noise).astype(np.complex64)

    def close(self) -> None:
        pass


def _drive(database: Path, **settings) -> tuple[object, list[dict]]:
    connection = build_database(database)
    device = _ParkedBeacon()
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


def _run_settings(database: Path) -> dict[str, dict]:
    connection = connect_emitter_database(database)
    try:
        return {
            row["survey_run_id"]: json.loads(row["settings_json"] or "{}")
            for row in connection.execute(
                "SELECT survey_run_id, settings_json FROM survey_runs "
                "WHERE survey_run_id LIKE 'live_%'"
            )
        }
    finally:
        connection.close()


def test_a_drive_that_is_not_asked_to_follow_a_channel_writes_what_it_always_wrote(
    tmp_path: Path,
) -> None:
    database = tmp_path / "plain.sqlite3"
    stats, bins = _drive(database)
    assert stats.bins_written == 1
    assert stats.burst_windows == 0
    assert all("burst" not in settings for settings in _run_settings(database).values())
    assert all("burst" not in info for info in bins)


def test_a_drive_following_a_channel_hears_beacons_the_spectrum_misses(tmp_path: Path) -> None:
    """Eight windows parked beside a 30 ms beacon. The averaged spectrum sees
    nothing; the followed channel is heard, at its level, with its pattern --
    and an emitter declared intermittent gets a usable detection out of it."""
    database = tmp_path / "followed.sqlite3"
    stats, bins = _drive(database, burst_frequency_hz=TARGET)
    assert stats.bins_written == 1
    assert stats.burst_windows == 8
    assert stats.burst_seconds_spent > 0.0

    (run_id, settings), = _run_settings(database).items()
    burst = settings["burst"]
    assert burst["detected"] is True
    assert burst["windows"] == 8
    assert burst["transmissions"] == 4
    assert burst["burst_ms_median"] == pytest.approx(30.0, abs=2.5)
    assert burst["transmission_interval_seconds_median"] == pytest.approx(2.0, abs=0.01)
    assert bins[0]["burst"] == burst
    assert bins[0]["observations"] == 0, "the spectrum's frames did not catch it"

    connection = connect_emitter_database(database)
    upsert_emitter(
        connection, emitter_key="beacon", frequency_hz=TARGET, emission=EMISSION_INTERMITTENT
    )
    upsert_emitter(connection, emitter_key="steady", frequency_hz=TARGET - 50_000.0)
    rows = {row["emitter_key"]: row for row in build_emitter_run_measurements(connection, run_id)}
    connection.close()

    heard = rows["beacon"]
    assert heard["detected"] is True
    assert heard["usability"] == USABILITY_USABLE
    assert heard["level_db"] == pytest.approx(burst["level_db"])
    assert FLAG_LEVEL_WHILE_ON in heard["quality_flags"]
    assert FLAG_HEARD_BY_ENVELOPE_ONLY in heard["quality_flags"]
    assert heard["measured_center_hz"] is None, "no spectral observation to take it from"
    assert rows["steady"]["detected"] is False

    # What the HUD says of this bin is what the measurement says.
    target = {"frequency_hz": TARGET, "tolerance_hz": 6_250.0, "emission": "intermittent"}
    status = _target_in_bin(bins[0], target)
    assert status["heard"] is True
    assert status["level_db"] == pytest.approx(burst["level_db"], abs=0.06)
    assert status["burst"]["burst_ms_median"] == burst["burst_ms_median"]


def test_a_continuous_emitter_is_measured_as_before_even_on_a_followed_run(
    tmp_path: Path,
) -> None:
    """The burst measurement is read for an emitter declared intermittent and
    for no other: a continuous emitter keeps the detector's verdict."""
    database = tmp_path / "continuous.sqlite3"
    _drive(database, burst_frequency_hz=TARGET)
    (run_id, _), = _run_settings(database).items()
    connection = connect_emitter_database(database)
    upsert_emitter(connection, emitter_key="steady", frequency_hz=TARGET)
    (row,) = build_emitter_run_measurements(connection, run_id)
    connection.close()
    assert row["detected"] is False
    assert FLAG_LEVEL_WHILE_ON not in row["quality_flags"]
    status = _target_in_bin(
        {"levels": [], "burst": {"schema": 1, "frequency_hz": TARGET, "detected": True,
                                 "level_db": 9.0}},
        {"frequency_hz": TARGET, "tolerance_hz": 6_250.0, "emission": "continuous"},
    )
    assert status["heard"] is False
    assert "burst" not in status


def test_a_followed_channel_outside_the_capture_is_refused() -> None:
    with pytest.raises(ValueError, match="outside the capture"):
        LiveSettings(
            center_frequency_hz=CENTER, sample_rate_hz=RATE, burst_frequency_hz=CENTER + RATE
        ).validate()


# ---------------------------------------------------------------- a recording

RECORDING_CENTER = 867_700_000
BEACON_OFFSET = 62_500.0
STEADY_OFFSET = -37_500.0


def _recording(path: Path) -> Path:
    """Twelve seconds: a 40 ms beacon every 2 s on one channel, a carrier on another."""
    write_synthetic_iq_wav(
        path,
        sample_rate_hz=int(RATE),
        center_frequency_hz=RECORDING_CENTER,
        duration_seconds=12.0,
        tones=[
            SyntheticTone(
                offset_hz=BEACON_OFFSET,
                amplitude=0.05,
                active_ranges=[(0.3 + 2.0 * index, 0.34 + 2.0 * index) for index in range(6)],
            ),
            SyntheticTone(offset_hz=STEADY_OFFSET, amplitude=0.03),
        ],
        seed=3,
    )
    return path


def test_the_scan_raster_stays_inside_the_capture_and_off_the_dc_spike() -> None:
    raster = scan_frequencies(
        sample_rate_hz=RATE, center_frequency_hz=RECORDING_CENTER, bandwidth_hz=12_500.0
    )
    assert RECORDING_CENTER + BEACON_OFFSET in raster
    assert all(abs(value - RECORDING_CENTER) >= 18_750.0 for value in raster)
    assert all(abs(value - RECORDING_CENTER) <= 0.4 * RATE for value in raster)


def test_a_recording_gives_up_a_channels_pattern_without_being_told_it(tmp_path: Path) -> None:
    recording = _recording(tmp_path / "beacon.wav")
    report = profile_recording(
        recording, frequencies_hz=[RECORDING_CENTER + BEACON_OFFSET], scan=True
    )
    assert report["seconds_analysed"] == 12.0
    (declared,) = report["channels"]
    assert declared["detected"] is True
    assert declared["transmissions"] == 6
    assert declared["burst_ms_median"] == pytest.approx(40.0, abs=2.5)
    assert declared["transmission_interval_seconds_median"] == pytest.approx(2.0, abs=0.01)
    assert declared["on_fraction"] == pytest.approx(0.02, abs=0.005)
    assert [round(start, 1) for start, _ in declared["transmissions_at"]] == [
        0.3, 2.3, 4.3, 6.3, 8.3, 10.3
    ]

    # The scan was told no frequency and finds both transmitters, once each.
    found = {round(item["frequency_hz"] - RECORDING_CENTER): item for item in report["scan"]["found"]}
    assert set(found) == {round(BEACON_OFFSET), round(STEADY_OFFSET)}
    assert found[round(BEACON_OFFSET)]["transmissions"] == 6
    assert found[round(STEADY_OFFSET)]["on_fraction"] > 0.95


def test_a_frequency_the_recording_does_not_cover_is_refused(tmp_path: Path) -> None:
    recording = _recording(tmp_path / "beacon.wav")
    with pytest.raises(ValueError, match="outside what this recording measures"):
        profile_recording(recording, frequencies_hz=[RECORDING_CENTER + 95_000.0])


def test_cli_burst_profile_prints_the_pattern_and_writes_the_report(tmp_path: Path) -> None:
    recording = _recording(tmp_path / "beacon.wav")
    before = recording.read_bytes()
    output = tmp_path / "profile.json"
    result = CliRunner().invoke(
        app,
        [
            "geo", "emitter", "burst-profile", str(recording),
            "--frequency-mhz", f"{(RECORDING_CENTER + BEACON_OFFSET) / 1e6:.6f}",
            "--scan", "--output", str(output),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "nothing was decoded" in result.output
    report = json.loads(output.read_text())
    assert report["channels"][0]["transmissions"] == 6
    assert len(report["scan"]["found"]) == 2
    assert recording.read_bytes() == before, "a recording is only ever read"

    nothing = CliRunner().invoke(app, ["geo", "emitter", "burst-profile", str(recording)])
    assert nothing.exit_code != 0
