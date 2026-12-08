#!/usr/bin/env python3
"""What the survey path makes of a transmitter that sends in bursts.

Synthesises a keyed carrier (on for `burst` seconds every `period` seconds,
random phase) plus white noise at the Locate tuning, takes the same 24
spread FFT frames per one-second window that a drive takes, reduces them with
`accumulate_segment_spectrum` and detects with `observations_from_segments`
under the band profile the field app generates for a target -- all unchanged.

Two questions, two experiments:

    --experiment window   one window, bursts of a given length once a second:
                          is the channel detected, and what level is reported
                          against the level while the transmitter is on?
    --experiment dwell    a drive bin (10 windows) and a hold (60 windows) on
                          a burst train: how often is the emitter heard at
                          all, and at what level?

Beside the existing level it reports a prototype "gated" level, computed here
and nowhere in the package: the channel power of each FFT frame on its own,
keeping only frames in which the channel stands clear of the noise. It is
what a burst-aware measurement could look like, measured before anything is
built (docs/phase8-burst-emitter-feasibility.md).

A third experiment measures a second prototype, for bursts too short for any
FFT frame scheme that looks at a fifth of the time:

    --experiment envelope the power of the target's channel alone, over every
                          sample of a second (mix to zero, sum 160 samples,
                          average to about 1 ms): which bursts does it see,
                          at what level, and what does it cost to compute?

A fourth measures what was then built from those prototypes
(`dmr_iq_surveyor.survey.burst`, which a Locate drive uses for a target
declared intermittent), against the existing path on the very same samples:

    --experiment follow   whole one-second windows of a keyed carrier, given
                          both to the detector and to the followed channel:
                          how often each hears it in a drive bin and in a
                          hold, what level each reports, and whether the
                          followed channel gets the burst length and the
                          interval right without being told them.

    python scripts/measure_burst_detection.py --experiment window
    python scripts/measure_burst_detection.py --experiment dwell --trials 30
    python scripts/measure_burst_detection.py --experiment envelope --levels 6,10,20
    python scripts/measure_burst_detection.py --experiment follow --levels 10,20 --trials 8

Only the frames a window analyses are synthesised (24 x 16384 samples of the
2,000,000 in a second) for the first two, so a run takes minutes. `follow`
synthesises every sample and takes longer.
"""

from __future__ import annotations

import argparse
import json
import math
import tempfile
import time
from pathlib import Path

import numpy as np

from dmr_iq_surveyor.geo.locate import (
    LOCATE_CENTRE_OFFSET_HZ,
    LOCATE_SAMPLE_RATE_HZ,
    target_key,
    write_band_profile,
)
from dmr_iq_surveyor.spectrum.core import SpectrumSettings
from dmr_iq_surveyor.survey.burst import TargetEnvelope, level_offset_db, summarise_bursts
from dmr_iq_surveyor.survey.discovery import (
    accumulate_segment_spectrum,
    observations_from_segments,
    spread_frame_starts,
)
from dmr_iq_surveyor.survey.profiles import load_band_profile

TARGET_HZ = 469_350_000.0
CENTER_HZ = TARGET_HZ - LOCATE_CENTRE_OFFSET_HZ
RATE = LOCATE_SAMPLE_RATE_HZ
FFT = 16_384
FRAMES_PER_WINDOW = 24
WINDOW_SECONDS = 1.0
DRIVE_BIN_WINDOWS = 10
HOLD_WINDOWS = 60
# A frame counts as "on" when its channel power is this far above the same
# frame's neighbouring noise. The estimate averages ~170 bins, so noise alone
# is within about +-0.4 dB of 0: 2 dB is roughly six standard deviations.
GATE_DB = 2.0


def flat_carrier(rng: np.random.Generator, count: int, width_hz: float) -> np.ndarray:
    """Unit-power complex noise with a flat-topped spectrum about `width_hz`
    wide (the carrier of scripts/measure_censor_level.py)."""
    spectrum = rng.standard_normal(count) + 1j * rng.standard_normal(count)
    magnitude = np.abs(np.fft.fftfreq(count, 1.0 / RATE))
    flat, roll = width_hz * 0.4, width_hz * 0.2
    shape = np.where(
        magnitude <= flat, 1.0,
        np.where(magnitude <= flat + roll,
                 0.5 * (1.0 + np.cos(np.pi * (magnitude - flat) / roll)), 0.0),
    )
    signal = np.fft.ifft(spectrum * shape)
    return signal / np.sqrt(np.mean(np.abs(signal) ** 2))


class Bench:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.rng = np.random.default_rng(args.seed)
        work = Path(tempfile.mkdtemp(prefix="burst-bench-"))
        self.profile = load_band_profile(
            write_band_profile(work, target_key(TARGET_HZ), TARGET_HZ)
        )
        self.detection = self.profile.detection_settings()
        self.spectrum_settings = SpectrumSettings(fft_size=FFT, overlap_ratio=0.5)
        self.starts = spread_frame_starts(
            round(WINDOW_SECONDS * RATE), fft_size=FFT, overlap_ratio=0.5,
            wanted=FRAMES_PER_WINDOW,
        )
        half_width = self.detection.integration_width_hz / 2.0 + self.detection.merge_tolerance_hz
        resolution = RATE / FFT
        # The width `feature_at` integrates over, in whole FFT bins.
        self.window_hz = (round(2.0 * half_width / resolution) + 1) * resolution
        frequency = CENTER_HZ + np.fft.fftshift(np.fft.fftfreq(FFT, 1.0 / RATE))
        offset = np.abs(frequency - TARGET_HZ)
        self.channel = offset <= half_width
        self.beside = (offset >= 30_000.0) & (offset <= 90_000.0)
        self.hann = np.hanning(FFT)
        self.time = np.arange(FFT) / RATE

    # -- synthesis ---------------------------------------------------------

    def window_frames(
        self, window_index: int, on_db: float, burst_s: float, period_s: float, phase_s: float
    ) -> list[np.ndarray]:
        """The FFT frames one window analyses. `on_db` is the true mean excess
        PSD over the integration window against the noise PSD while the
        transmitter is on -- what `excess_snr_db` reports for a continuous
        carrier. Noise power is 1."""
        amplitude = math.sqrt(10.0 ** (on_db / 10.0) * self.window_hz / RATE)
        frames = []
        for start in self.starts:
            when = window_index * WINDOW_SECONDS + start / RATE + self.time
            noise = (
                self.rng.standard_normal(FFT) + 1j * self.rng.standard_normal(FFT)
            ) / math.sqrt(2.0)
            keyed = np.mod(when - phase_s, period_s) < burst_s
            if keyed.any():
                carrier = flat_carrier(self.rng, FFT, self.args.width_hz) * np.exp(
                    2j * np.pi * (TARGET_HZ - CENTER_HZ) * when
                )
                noise = noise + amplitude * carrier * keyed
            frames.append(noise.astype(np.complex64))
        return frames

    # -- the existing path -------------------------------------------------

    def spectrum(self, frames: list[np.ndarray]):
        return accumulate_segment_spectrum(
            iter(frames),
            fft_count=len(frames),
            sample_rate_hz=RATE,
            center_frequency_hz=CENTER_HZ,
            nominal_low_hz=CENTER_HZ - RATE / 2.0,
            nominal_high_hz=CENTER_HZ + RATE / 2.0,
            settings=self.spectrum_settings,
        )

    def observe(self, spectra: list) -> float | None:
        """The target's `excess_snr_db` if the detector reports it, else None."""
        found = observations_from_segments(
            spectra,
            band_profile=self.profile,
            center_frequency_hz=CENTER_HZ,
            sample_rate_hz=RATE,
            spectrum_settings=self.spectrum_settings,
        )["observations"]
        near = [
            item for item in found
            if abs(item.measured_center_hz - TARGET_HZ)
            <= self.profile.comparison.frequency_tolerance_hz
        ]
        if not near:
            return None
        best = min(near, key=lambda item: abs(item.measured_center_hz - TARGET_HZ))
        return float(best.excess_snr_db)

    # -- the prototype -----------------------------------------------------

    def gated(self, frames: list[np.ndarray]) -> tuple[int, float | None]:
        """(frames on, level in dB over those frames) for one window.

        Per frame: channel power over the same frame's neighbouring noise.
        The level is the median over the frames within 3 dB of the strongest
        one, so a frame the burst only half filled does not pull it down.
        """
        ratios = []
        for frame in frames:
            power = np.abs(np.fft.fftshift(np.fft.fft(frame * self.hann))) ** 2
            ratios.append(float(power[self.channel].mean() / power[self.beside].mean()))
        excess = np.array(ratios) - 1.0
        on = excess >= 10.0 ** (GATE_DB / 10.0) - 1.0
        if not on.any():
            return 0, None
        plateau = excess[on & (excess >= excess[on].max() / 2.0)]
        return int(on.sum()), 10.0 * math.log10(float(np.median(plateau)))

    # -- experiments -------------------------------------------------------

    def run_window(self) -> list[dict]:
        rows = []
        for on_db in self.args.levels:
            for burst_ms in self.args.bursts_ms:
                existing, gated_levels, gated_hits = [], [], 0
                for _ in range(self.args.trials):
                    phase = self.rng.uniform(0.0, WINDOW_SECONDS)
                    frames = self.window_frames(0, on_db, burst_ms / 1000.0, WINDOW_SECONDS, phase)
                    level = self.observe([self.spectrum(frames)])
                    if level is not None:
                        existing.append(level)
                    on_frames, gated_level = self.gated(frames)
                    if on_frames:
                        gated_hits += 1
                        gated_levels.append(gated_level)
                rows.append(
                    {
                        "experiment": "window",
                        "on_db": on_db,
                        "burst_ms": burst_ms,
                        "duty": burst_ms / 1000.0,
                        "trials": self.args.trials,
                        "p_detect": len(existing) / self.args.trials,
                        "level_error_db_median": _median_minus(existing, on_db),
                        "level_error_db_p10_p90": _spread(existing, on_db),
                        "gated_p_detect": gated_hits / self.args.trials,
                        "gated_error_db_median": _median_minus(gated_levels, on_db),
                        "gated_error_db_p10_p90": _spread(gated_levels, on_db),
                    }
                )
                print(json.dumps(rows[-1]), flush=True)
        return rows

    def run_dwell(self) -> list[dict]:
        rows = []
        for burst_s, period_s in self.args.trains:
            for on_db in self.args.levels:
                for label, windows in (("drive_bin", DRIVE_BIN_WINDOWS), ("hold", HOLD_WINDOWS)):
                    existing, gated_levels, gated_hits = [], [], 0
                    for _ in range(self.args.trials):
                        phase = self.rng.uniform(0.0, period_s)
                        spectra, window_levels = [], []
                        for index in range(windows):
                            frames = self.window_frames(index, on_db, burst_s, period_s, phase)
                            spectra.append(self.spectrum(frames))
                            on_frames, gated_level = self.gated(frames)
                            if on_frames:
                                window_levels.append(gated_level)
                        level = self.observe(spectra)
                        if level is not None:
                            existing.append(level)
                        if window_levels:
                            gated_hits += 1
                            gated_levels.append(float(np.median(window_levels)))
                    rows.append(
                        {
                            "experiment": "dwell",
                            "kind": label,
                            "windows": windows,
                            "on_db": on_db,
                            "burst_s": burst_s,
                            "period_s": period_s,
                            "duty": burst_s / period_s,
                            # A burst overlaps the dwell at all: random phase.
                            "p_burst_in_dwell": min(1.0, (windows + burst_s) / period_s),
                            "trials": self.args.trials,
                            "p_detect": len(existing) / self.args.trials,
                            "level_error_db_median": _median_minus(existing, on_db),
                            "level_error_db_p10_p90": _spread(existing, on_db),
                            "gated_p_detect": gated_hits / self.args.trials,
                            "gated_error_db_median": _median_minus(gated_levels, on_db),
                            "gated_error_db_p10_p90": _spread(gated_levels, on_db),
                        }
                    )
                    print(json.dumps(rows[-1]), flush=True)
        return rows


# -- the envelope prototype ---------------------------------------------------

# 2 MS/s summed in blocks of 160 is a 12.5 kHz channel sampled every 80 us;
# 12 of those make one envelope bin of 0.96 ms.
ENVELOPE_DECIMATION = 160
ENVELOPE_BIN_SAMPLES = 12
# A bin averages 12 independent noise powers (relative spread 0.29), so 4 dB
# over the median is about five standard deviations; two bins in a row are
# asked for, which leaves noise alone nothing to trigger on.
ENVELOPE_GATE_DB = 4.0


def channel_envelope(samples: np.ndarray, oscillator: np.ndarray) -> np.ndarray:
    """Power of the target's channel in ~1 ms bins, from every sample."""
    usable = samples.size - samples.size % ENVELOPE_DECIMATION
    narrow = (samples[:usable] * oscillator[:usable]).reshape(-1, ENVELOPE_DECIMATION).sum(axis=1)
    power = narrow.real**2 + narrow.imag**2
    bins = power.size - power.size % ENVELOPE_BIN_SAMPLES
    return power[:bins].reshape(-1, ENVELOPE_BIN_SAMPLES).mean(axis=1)


def envelope_level(envelope: np.ndarray, beside: np.ndarray) -> tuple[int, float | None]:
    """(bins on, S/N in dB over them). The noise is the median of the same
    envelope taken 60 kHz away, so a carrier that never stops is not its own
    reference. A burst is the longest run of bins over the gate, at least two
    long; its first and last bin, which the burst need not have filled, are
    left out of the level when it has others."""
    noise = float(np.median(beside))
    on = envelope >= noise * 10.0 ** (ENVELOPE_GATE_DB / 10.0)
    best_start, best_length, start = 0, 0, None
    for index, flag in enumerate(np.append(on, False)):
        if flag and start is None:
            start = index
        elif not flag and start is not None:
            if index - start > best_length:
                best_start, best_length = start, index - start
            start = None
    if best_length < 2:
        return int(on.sum()), None
    run = envelope[best_start : best_start + best_length]
    inner = run[1:-1] if best_length >= 3 else run.max(keepdims=True)
    excess = float(inner.mean()) / noise - 1.0
    return int(on.sum()), 10.0 * math.log10(excess) if excess > 0 else None


def run_envelope(args: argparse.Namespace) -> list[dict]:
    rng = np.random.default_rng(args.seed)
    count = round(WINDOW_SECONDS * RATE)
    offset_hz = TARGET_HZ - CENTER_HZ
    when = np.arange(count) / RATE
    oscillator = np.exp(-2j * np.pi * offset_hz * when).astype(np.complex64)
    beside = np.exp(-2j * np.pi * (offset_hz + 60_000.0) * when).astype(np.complex64)

    def level_of(samples: np.ndarray) -> float | None:
        return envelope_level(
            channel_envelope(samples, oscillator), channel_envelope(samples, beside)
        )[1]
    carrier_shift = np.exp(2j * np.pi * offset_hz * when).astype(np.complex64)

    def second(on_db: float | None, burst_s: float) -> np.ndarray:
        noise = (
            rng.standard_normal(count, dtype=np.float32)
            + 1j * rng.standard_normal(count, dtype=np.float32)
        ) / np.float32(math.sqrt(2.0))
        if on_db is None:
            return noise
        length = min(count, round(burst_s * RATE))
        begin = int(rng.integers(0, count - length + 1))
        # The same power convention as Bench.window_frames, for a 12.5 kHz window.
        amplitude = math.sqrt(10.0 ** (on_db / 10.0) * 12_500.0 / RATE)
        carrier = flat_carrier(rng, length, args.width_hz).astype(np.complex64)
        noise[begin : begin + length] += amplitude * carrier * carrier_shift[begin : begin + length]
        return noise

    rows = []
    false_alarms, cost = 0, []
    for _ in range(args.trials):
        samples = second(None, 0.0)
        started = time.perf_counter()
        level = level_of(samples)
        cost.append(time.perf_counter() - started)
        false_alarms += level is not None
    rows.append({
        "experiment": "envelope", "kind": "noise_only", "trials": args.trials,
        "p_false_alarm_per_second": false_alarms / args.trials,
        "cpu_seconds_per_second_of_iq": round(float(np.median(cost)), 4),
    })
    print(json.dumps(rows[-1]), flush=True)
    for on_db in args.levels:
        # What the same reduction reports for a carrier that never stops.
        reference = float(np.median([
            level_of(second(on_db, WINDOW_SECONDS)) for _ in range(5)
        ]))
        for burst_ms in args.envelope_bursts_ms:
            levels = []
            for _ in range(args.trials):
                level = level_of(second(on_db, burst_ms / 1000.0))
                if level is not None:
                    levels.append(level)
            rows.append({
                "experiment": "envelope", "on_db": on_db, "burst_ms": burst_ms,
                "trials": args.trials,
                "p_detect": len(levels) / args.trials,
                "level_error_db_median": _median_minus(levels, reference),
                "level_error_db_p10_p90": _spread(levels, reference),
            })
            print(json.dumps(rows[-1]), flush=True)
    return rows


# -- what was built: the followed channel against the detector ----------------


def run_follow(args: argparse.Namespace) -> list[dict]:
    """The same whole windows through both paths. `on_db` is, as everywhere in
    this file, the signal's excess over the noise in the detector's window
    while the transmitter is on."""
    bench = Bench(args)
    rng = bench.rng
    count = round(WINDOW_SECONDS * RATE)
    when = np.arange(count) / RATE
    shift = np.exp(2j * np.pi * (TARGET_HZ - CENTER_HZ) * when).astype(np.complex64)
    envelope = TargetEnvelope(
        frequency_hz=TARGET_HZ, sample_rate_hz=RATE, center_frequency_hz=CENTER_HZ
    )
    offset = level_offset_db(envelope.level_width_hz, bench.window_hz)

    def window(index: int, on_db: float, burst_s: float, period_s: float, phase_s: float):
        noise = (
            rng.standard_normal(count, dtype=np.float32)
            + 1j * rng.standard_normal(count, dtype=np.float32)
        ) / np.float32(math.sqrt(2.0))
        keyed = np.mod(index * WINDOW_SECONDS + when - phase_s, period_s) < burst_s
        if keyed.any():
            amplitude = math.sqrt(10.0 ** (on_db / 10.0) * bench.window_hz / RATE)
            # 65 ms of carrier, repeated: its power and width are what matter
            # here, and a two-million-point transform per window is not.
            carrier = np.resize(
                flat_carrier(rng, 131_072, args.width_hz).astype(np.complex64), count
            )
            noise = noise + (amplitude * carrier * shift * keyed).astype(np.complex64)
        return noise

    rows = []
    cost: list[float] = []
    for burst_s, period_s in args.trains:
        for on_db in args.levels:
            for label, windows in (("drive_bin", DRIVE_BIN_WINDOWS), ("hold", HOLD_WINDOWS)):
                trials = args.trials if label == "drive_bin" else max(2, args.trials // 2)
                existing, followed, bursts_ms, intervals_s = [], [], [], []
                for _ in range(trials):
                    phase = rng.uniform(0.0, period_s)
                    spectra, measured = [], []
                    for index in range(windows):
                        samples = window(index, on_db, burst_s, period_s, phase)
                        spectra.append(
                            bench.spectrum([samples[at : at + FFT] for at in bench.starts])
                        )
                        started = time.perf_counter()
                        measured.append(envelope.measure(samples, ordinal=index))
                        cost.append(time.perf_counter() - started)
                    level = bench.observe(spectra)
                    if level is not None:
                        existing.append(level)
                    summary = summarise_bursts(
                        measured, frequency_hz=TARGET_HZ, settings=envelope.settings,
                        window_seconds=WINDOW_SECONDS, level_offset=offset,
                    )
                    if summary["detected"]:
                        followed.append(summary["level_db"])
                        bursts_ms.append(summary["burst_ms_median"])
                        if summary["transmission_interval_seconds_median"] is not None:
                            intervals_s.append(summary["transmission_interval_seconds_median"])
                rows.append(
                    {
                        "experiment": "follow",
                        "kind": label,
                        "windows": windows,
                        "on_db": on_db,
                        "burst_s": burst_s,
                        "period_s": period_s,
                        "trials": trials,
                        "p_burst_in_dwell": min(1.0, (windows + burst_s) / period_s),
                        "detector_p_detect": len(existing) / trials,
                        "detector_error_db_median": _median_minus(existing, on_db),
                        "followed_p_detect": len(followed) / trials,
                        "followed_error_db_median": _median_minus(followed, on_db),
                        "followed_error_db_p10_p90": _spread(followed, on_db),
                        "followed_burst_ms_median": (
                            round(float(np.median(bursts_ms)), 1) if bursts_ms else None
                        ),
                        "followed_interval_s_median": (
                            round(float(np.median(intervals_s)), 2) if intervals_s else None
                        ),
                    }
                )
                print(json.dumps(rows[-1]), flush=True)
    # Noise alone, for as long as the longest dwell above, many times over.
    false_alarms = 0
    seconds = 600
    for index in range(seconds):
        samples = (
            rng.standard_normal(count, dtype=np.float32)
            + 1j * rng.standard_normal(count, dtype=np.float32)
        ) / np.float32(math.sqrt(2.0))
        false_alarms += bool(envelope.measure(samples, ordinal=index).runs)
    rows.append(
        {
            "experiment": "follow",
            "kind": "noise_only",
            "seconds": seconds,
            "seconds_with_a_false_burst": false_alarms,
            "cpu_seconds_per_second_of_iq": round(float(np.median(cost)), 4),
        }
    )
    print(json.dumps(rows[-1]), flush=True)
    return rows


def _median_minus(values: list[float], reference: float) -> float | None:
    return round(float(np.median(values)) - reference, 2) if values else None


def _spread(values: list[float], reference: float) -> list[float] | None:
    if len(values) < 3:
        return None
    low, high = np.percentile(values, [10, 90])
    return [round(float(low) - reference, 2), round(float(high) - reference, 2)]


def _trains(text: str) -> list[tuple[float, float]]:
    pairs = []
    for item in text.split(","):
        burst, period = item.split("/")
        pairs.append((float(burst), float(period)))
    return pairs


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--experiment", choices=["window", "dwell", "envelope", "follow"], default="window"
    )
    parser.add_argument(
        "--levels", type=lambda text: [float(v) for v in text.split(",")], default=[10.0, 20.0, 30.0],
        help="true S/N while on, dB, comma-separated",
    )
    parser.add_argument(
        "--bursts-ms", type=lambda text: [float(v) for v in text.split(",")],
        default=[8.0, 15.0, 30.0, 60.0, 100.0, 150.0, 250.0, 500.0, 1000.0],
        help="window experiment: burst length once a second, ms",
    )
    parser.add_argument(
        "--trains", type=_trains,
        default=_trains("0.03/0.06,0.1/1,0.1/10,0.5/5,0.5/30,1/10,3/30,3/120,10/60"),
        help="dwell experiment: burst/period pairs in seconds",
    )
    parser.add_argument(
        "--envelope-bursts-ms", type=lambda text: [float(v) for v in text.split(",")],
        default=[1.0, 2.0, 5.0, 8.0, 15.0, 30.0, 100.0],
        help="envelope experiment: one burst of this length in a second, ms",
    )
    parser.add_argument("--width-hz", type=float, default=8000.0)
    parser.add_argument("--trials", type=int, default=40)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--output", type=Path, help="write the rows as JSON")
    args = parser.parse_args()
    if args.experiment == "envelope":
        rows = run_envelope(args)
    elif args.experiment == "follow":
        rows = run_follow(args)
    else:
        bench = Bench(args)
        rows = bench.run_window() if args.experiment == "window" else bench.run_dwell()
    if args.output is not None:
        args.output.write_text(json.dumps(rows, indent=1))


if __name__ == "__main__":
    main()
