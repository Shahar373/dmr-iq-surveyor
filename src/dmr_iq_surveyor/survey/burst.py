"""When one channel is on the air, and how strong it is while it is.

The survey path looks at a fifth of every second through a handful of FFT
frames and reports the channel's average level over them. That is the right
measurement of a carrier and the wrong one of a transmitter that sends in
bursts: a burst shorter than the gap between frames can be missed outright,
and one that is caught is averaged with the silence around it, so its level
reads low by an amount that depends on how long the burst was
(docs/phase8-burst-emitter-feasibility.md).

This module measures the other way round. It follows the power of ONE
channel over every sample, in bins of about a millisecond, finds the stretches
in which that channel stands clear of the noise, and reports

* the pattern: how long a burst lasts, how often bursts and whole
  transmissions come, what share of the time the channel was on; and
* the level over the on-stretches alone, which is the same number whether
  the transmitter was sending a beacon, a train of TDMA bursts or a carrier.

Nothing about the transmitter has to be known beforehand. The pattern is an
output, not a setting -- which is the point: the operator may not know it.

It decodes nothing. A burst here is energy in a declared channel, attributed
by frequency like every other Phase 8 measurement.

Arithmetic. Mixing a channel to zero and filtering it over blocks of `D`
samples is, up to a phase that the power does not see, the inner product of
each block with one fixed vector of `D` weighted phasors. So the envelope of
several channels is two matrix products per window (the blocks overlap by
half): no oscillator the length of the window, and a cost of a few
milliseconds per second of IQ.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from dmr_iq_surveyor.iq.metadata import inspect_wave_iq
from dmr_iq_surveyor.iq.reader import IQMemmapReader

BURST_SCHEMA = 1

# A reference channel is taken this many channel widths from the target.
# Several, on both sides, because any one of them may be somebody's channel:
# the quietest decides what the noise is.
_REFERENCE_STEPS = (5, -5, 7, -7, 9, -9, 11, -11)
_REFERENCES_WANTED = 4
# What a capture measures reliably: the inner 80 % of its span.
_USABLE_FRACTION_OF_RATE = 0.4
# Bursts closer together than this belong to one transmission (a train of
# TDMA bursts is one transmission; two beacons a second apart are two).
TRANSMISSION_GAP_SECONDS = 0.5
# How many transmissions a profile lists one by one.
_TIMELINE_LIMIT = 200


@dataclass(frozen=True, slots=True)
class BurstSettings:
    bandwidth_hz: float = 12_500.0
    bin_seconds: float = 0.001
    # A bin averages about a dozen independent noise powers, so 4 dB over the
    # noise is some five standard deviations for one bin; three in a row are
    # asked for, which leaves noise alone nothing to trigger on in hours.
    gate_db: float = 4.0
    min_run_bins: int = 3

    def validate(self) -> None:
        if self.bandwidth_hz <= 0:
            raise ValueError("bandwidth_hz must be positive")
        if self.bin_seconds <= 0:
            raise ValueError("bin_seconds must be positive")
        if self.gate_db <= 0:
            raise ValueError("gate_db must be positive")
        if self.min_run_bins < 2:
            raise ValueError("min_run_bins must be at least 2")


@dataclass(slots=True)
class WindowBursts:
    """What one window of samples showed of the channel."""

    bins: int
    bin_seconds: float
    # (first bin, length in bins) of every stretch the channel was on.
    runs: list[tuple[int, int]] = field(default_factory=list)
    # Sum over the bins a level may be read from of (power / noise - 1), and
    # how many such bins there were.
    excess_sum: float = 0.0
    level_bins: int = 0
    # Bins in which everything rose together: an impulse, not the channel.
    vetoed_bins: int = 0
    # Where this window sits in time, in windows since the stream began, so
    # bursts in consecutive windows can be told from bursts a minute apart.
    ordinal: int = 0

    @property
    def on_bins(self) -> int:
        return sum(length for _, length in self.runs)


class ChannelBank:
    """The power of a few channels in ~1 ms bins, from every sample of a window.

    Each filter is a Hann-weighted block two channel widths' worth of samples
    long, taken every half block: its first nulls sit one channel away, and
    beyond them it falls fast enough that a carrier 40 dB over the noise does
    not show in a reference channel five channels off. A plain block sum has
    its nulls closer but leaks at -20 dB there, which would have made a strong
    signal raise its own noise estimate.
    """

    def __init__(
        self,
        *,
        sample_rate_hz: float,
        center_frequency_hz: float,
        frequencies_hz: Sequence[float],
        settings: BurstSettings | None = None,
    ) -> None:
        self.settings = settings or BurstSettings()
        self.settings.validate()
        if sample_rate_hz <= 0:
            raise ValueError("sample_rate_hz must be positive")
        self.sample_rate_hz = float(sample_rate_hz)
        self.center_frequency_hz = float(center_frequency_hz)
        self.frequencies_hz = [float(value) for value in frequencies_hz]
        if not self.frequencies_hz:
            raise ValueError("at least one channel is needed")
        self.hop = max(2, round(self.sample_rate_hz / self.settings.bandwidth_hz))
        self.block = 2 * self.hop
        # Whole blocks per bin; the half-shifted blocks fall in the same bins.
        self.bin_blocks = max(
            1, round(self.settings.bin_seconds * self.sample_rate_hz / self.block)
        )
        self.bin_seconds = self.bin_blocks * self.block / self.sample_rate_hz
        # One step of the block's transform, and a Hann filter's noise
        # bandwidth, which is one and a half of them.
        self.step_hz = self.sample_rate_hz / self.block
        self.channel_width_hz = 1.5 * self.step_hz
        index = np.arange(self.block)
        offsets = np.asarray(self.frequencies_hz) - self.center_frequency_hz
        hann = 0.5 - 0.5 * np.cos(2.0 * np.pi * (index + 0.5) / self.block)
        self._weights = (
            hann[:, None] * np.exp(-2j * np.pi * np.outer(index, offsets) / self.sample_rate_hz)
        ).astype(np.complex64)

    def power(self, samples: np.ndarray) -> np.ndarray:
        """Mean power per bin, shape (bins, channels). Empty if the window is too short."""
        per_bin = self.block * self.bin_blocks
        bins = (samples.size - self.hop) // per_bin
        if bins <= 0:
            return np.zeros((0, len(self.frequencies_hz)), dtype=np.float32)
        total = np.zeros((bins, len(self.frequencies_hz)), dtype=np.float64)
        for shift in (0, self.hop):
            blocks = np.ascontiguousarray(
                samples[shift : shift + bins * per_bin]
            ).reshape(-1, self.block)
            narrow = blocks @ self._weights
            power = narrow.real**2 + narrow.imag**2
            total += power.reshape(bins, self.bin_blocks, -1).mean(axis=1)
        return total / 2.0

    def median_to_mean(self) -> float:
        """A bin is the mean of about `2 * bin_blocks` exponential powers
        (half-overlapped Hann blocks are nearly independent); its median sits
        a little under its mean (Wilson-Hilferty)."""
        return 1.0 / (1.0 - 1.0 / (9.0 * 2 * self.bin_blocks)) ** 3


def reference_frequencies(
    target_hz: float,
    *,
    sample_rate_hz: float,
    center_frequency_hz: float,
    bandwidth_hz: float,
    wanted: int = _REFERENCES_WANTED,
    avoid_hz: Sequence[float] = (),
) -> list[float]:
    """Channels near the target to read the noise from.

    Inside the reliably measured part of the capture and clear of the
    receiver's own DC spike, as the target itself has to be. `avoid_hz` are
    other channels known to carry a transmitter (a site's further
    frequencies, which sit on the same raster a few channels away): a
    reference within a channel and a half of one is passed over.
    """
    usable = _USABLE_FRACTION_OF_RATE * sample_rate_hz
    found: list[float] = []
    for step in _REFERENCE_STEPS:
        candidate = target_hz + step * bandwidth_hz
        offset = candidate - center_frequency_hz
        if abs(offset) > usable - bandwidth_hz / 2.0 or abs(offset) < 1.5 * bandwidth_hz:
            continue
        if any(abs(candidate - other) < 1.5 * bandwidth_hz for other in avoid_hz):
            continue
        found.append(candidate)
        if len(found) == wanted:
            break
    return found


def find_runs(on: np.ndarray, min_length: int) -> list[tuple[int, int]]:
    """(start, length) of every stretch of True at least `min_length` long."""
    if on.size == 0 or not on.any():
        return []
    padded = np.concatenate(([False], on, [False])).astype(np.int8)
    edges = np.flatnonzero(np.diff(padded))
    starts, ends = edges[0::2], edges[1::2]
    return [
        (int(start), int(end - start))
        for start, end in zip(starts, ends, strict=True)
        if end - start >= min_length
    ]


def measure_window(
    target: np.ndarray,
    noise: float,
    *,
    bin_seconds: float,
    settings: BurstSettings,
    quiet: np.ndarray | None = None,
    level: np.ndarray | None = None,
    level_noise: float | None = None,
    ordinal: int = 0,
) -> WindowBursts:
    """The on-stretches of one channel's envelope against a noise level.

    `quiet` is, per bin, a level that only rises when everything does (the
    lowest of the reference channels): where it crosses the gate too, the
    rise is an impulse across the band and not the channel being keyed.

    `level` / `level_noise` are a second envelope of the same channel and its
    noise, to read the level from while `target` decides when the channel is
    on. Without them the level is read from `target` itself.
    """
    result = WindowBursts(bins=int(target.size), bin_seconds=bin_seconds, ordinal=ordinal)
    if target.size == 0 or not math.isfinite(noise) or noise <= 0:
        return result
    threshold = noise * 10.0 ** (settings.gate_db / 10.0)
    on = target >= threshold
    if quiet is not None:
        impulse = on & (quiet >= threshold)
        result.vetoed_bins = int(impulse.sum())
        on = on & ~impulse
    result.runs = find_runs(on, settings.min_run_bins)
    source, floor = (target, noise) if level is None or not level_noise else (level, level_noise)
    for start, length in result.runs:
        # The first and last bin of a stretch need not have been filled by
        # the burst, so the level is read from the bins between them.
        inner = source[start + 1 : start + length - 1]
        result.excess_sum += float(inner.sum()) / floor - inner.size
        result.level_bins += int(inner.size)
    return result


# The response at the centre of three Hann filters one transform step apart,
# added as powers: 1 + 2 (1/2)^2. Their sum is flat to a tenth of a dB from
# one outer filter's centre to the other's.
_COMPOSITE_GAIN = 1.5


class TargetEnvelope:
    """`ChannelBank` and `measure_window` put together for one declared channel.

    When the channel is on is decided on one filter centred on it, which is
    the most sensitive and the most selective. Its level is read from three
    such filters half a channel apart, added: their sum is flat across the
    channel where a single one droops by more than 2 dB at the channel's
    edge, so the level does not depend on how wide the transmitter's signal
    happens to be.
    """

    def __init__(
        self,
        *,
        frequency_hz: float,
        sample_rate_hz: float,
        center_frequency_hz: float,
        settings: BurstSettings | None = None,
        avoid_hz: Sequence[float] = (),
    ) -> None:
        self.settings = settings or BurstSettings()
        self.frequency_hz = float(frequency_hz)
        self.references_hz = reference_frequencies(
            self.frequency_hz,
            sample_rate_hz=sample_rate_hz,
            center_frequency_hz=center_frequency_hz,
            bandwidth_hz=self.settings.bandwidth_hz,
            avoid_hz=avoid_hz,
        )
        probe = ChannelBank(
            sample_rate_hz=sample_rate_hz,
            center_frequency_hz=center_frequency_hz,
            frequencies_hz=[self.frequency_hz],
            settings=self.settings,
        )
        half = probe.step_hz
        self.bank = ChannelBank(
            sample_rate_hz=sample_rate_hz,
            center_frequency_hz=center_frequency_hz,
            frequencies_hz=[
                self.frequency_hz, self.frequency_hz - half, self.frequency_hz + half,
                *self.references_hz,
            ],
            settings=self.settings,
        )
        # The noise bandwidth of the three-filter sum, for `level_offset_db`.
        self.level_width_hz = 3.0 * self.bank.channel_width_hz / _COMPOSITE_GAIN
        self.cost_seconds = 0.0

    def measure(self, samples: np.ndarray, ordinal: int = 0) -> WindowBursts:
        power = self.bank.power(samples)
        if power.shape[0] == 0:
            return WindowBursts(bins=0, bin_seconds=self.bank.bin_seconds, ordinal=ordinal)
        target = power[:, 0]
        references = power[:, 3:]
        # The quietest channel's median is the noise. The target's own counts
        # too: a bursty channel is mostly noise, and it is the one channel
        # that is certainly not somebody else's carrier.
        medians = [float(np.median(target))]
        if references.shape[1]:
            medians.extend(np.median(references, axis=0).tolist())
        noise = min(medians) * self.bank.median_to_mean()
        return measure_window(
            target,
            noise,
            bin_seconds=self.bank.bin_seconds,
            settings=self.settings,
            quiet=references.min(axis=1) if references.shape[1] else None,
            level=power[:, 0] + power[:, 1] + power[:, 2],
            level_noise=3.0 * noise,
            ordinal=ordinal,
        )


def level_offset_db(level_width_hz: float, detector_width_hz: float) -> float:
    """What to add to an envelope S/N to state it over the detector's window.

    Both are the channel's power over the noise in a filter; the filters
    differ in width, so the same signal reads higher in the narrower one by
    the ratio of the widths.
    """
    return 10.0 * math.log10(level_width_hz / detector_width_hz)


def _median(values: Sequence[float]) -> float | None:
    return float(np.median(np.asarray(values, dtype=float))) if len(values) else None


def _round(value: float | None, digits: int = 1) -> float | None:
    return None if value is None else round(float(value), digits)


def summarise_bursts(
    windows: Sequence[WindowBursts],
    *,
    frequency_hz: float,
    settings: BurstSettings,
    window_seconds: float,
    level_offset: float = 0.0,
    listened_bins: int | None = None,
    timeline: bool = False,
) -> dict[str, Any]:
    """One dwell's windows as the pattern and level of the channel.

    Times are told apart by each window's ordinal, so a burst that runs over
    a window boundary is one burst and two bursts a minute apart are not a
    period of anything. `listened_bins` is for a caller that kept only the
    windows in which something was on; `timeline` lists the transmissions
    one by one, for a recording that is being looked at rather than solved.
    """
    total_bins = sum(window.bins for window in windows)
    if listened_bins is not None:
        total_bins = listened_bins
    on_bins = sum(window.on_bins for window in windows)
    level_bins = sum(window.level_bins for window in windows)
    excess = sum(window.excess_sum for window in windows) / level_bins if level_bins else 0.0
    bin_seconds = windows[0].bin_seconds if windows else settings.bin_seconds

    # Every on-stretch as (start, end) in seconds since the first window.
    first = min((window.ordinal for window in windows), default=0)
    stretches: list[tuple[float, float]] = []
    for window in sorted(windows, key=lambda item: item.ordinal):
        base = (window.ordinal - first) * window_seconds
        for start, length in window.runs:
            begin = base + start * window.bin_seconds
            end = begin + length * window.bin_seconds
            if stretches and begin - stretches[-1][1] <= 1.5 * window.bin_seconds:
                stretches[-1] = (stretches[-1][0], end)
            else:
                stretches.append((begin, end))

    transmissions: list[tuple[float, float]] = []
    for begin, end in stretches:
        if transmissions and begin - transmissions[-1][1] <= TRANSMISSION_GAP_SECONDS:
            transmissions[-1] = (transmissions[-1][0], end)
        else:
            transmissions.append((begin, end))

    burst_ms = [1000.0 * (end - begin) for begin, end in stretches]
    periods_ms = [
        1000.0 * (later[0] - earlier[0])
        for earlier, later in zip(stretches, stretches[1:], strict=False)
        if later[0] - earlier[1] <= TRANSMISSION_GAP_SECONDS
    ]
    transmission_s = [end - begin for begin, end in transmissions]
    intervals_s = [
        later[0] - earlier[0]
        for earlier, later in zip(transmissions, transmissions[1:], strict=False)
    ]
    detected = bool(stretches) and level_bins > 0 and excess > 0.0
    listing = (
        {
            "transmissions_at": [
                [round(begin, 3), round(end - begin, 3)]
                for begin, end in transmissions[:_TIMELINE_LIMIT]
            ]
        }
        if timeline
        else {}
    )
    return {
        **listing,
        "schema": BURST_SCHEMA,
        "frequency_hz": float(frequency_hz),
        "bandwidth_hz": float(settings.bandwidth_hz),
        "bin_ms": round(1000.0 * bin_seconds, 3),
        "gate_db": float(settings.gate_db),
        "windows": len(windows),
        "windows_on": sum(1 for window in windows if window.runs),
        "listened_seconds": round(total_bins * bin_seconds, 3),
        "on_seconds": round(on_bins * bin_seconds, 3),
        "on_fraction": round(on_bins / total_bins, 4) if total_bins else 0.0,
        "detected": detected,
        # The channel's S/N while it was on, stated as the detector's excess
        # S/N so that it stands beside the levels of a continuous carrier.
        "level_db": _round(10.0 * math.log10(excess) + level_offset, 2) if detected else None,
        "level_bins": level_bins,
        "bursts": len(stretches),
        "burst_ms_median": _round(_median(burst_ms)),
        "burst_ms_max": _round(max(burst_ms)) if burst_ms else None,
        "burst_period_ms_median": _round(_median(periods_ms)),
        "transmissions": len(transmissions),
        "transmission_seconds_median": _round(_median(transmission_s), 3),
        "transmission_seconds_max": _round(max(transmission_s), 3) if transmission_s else None,
        "transmission_interval_seconds_median": _round(_median(intervals_s), 2),
        "vetoed_bins": sum(window.vetoed_bins for window in windows),
    }


def burst_for_frequency(
    run_settings: dict[str, Any], frequency_hz: float, tolerance_hz: float
) -> dict[str, Any] | None:
    """The burst measurement a run carries for this frequency, if it carries one.

    A run that followed one channel carries it under `burst`. One that
    followed several (an emitter declared on several frequencies) carries
    the first there too, and all of them under `bursts`.
    """
    further = run_settings.get("bursts")
    candidates = [run_settings.get("burst"), *(further if isinstance(further, list) else [])]
    best: dict[str, Any] | None = None
    best_error = float("inf")
    for burst in candidates:
        if not isinstance(burst, dict) or burst.get("schema") != BURST_SCHEMA:
            continue
        try:
            error = abs(float(burst["frequency_hz"]) - float(frequency_hz))
        except (KeyError, TypeError, ValueError):
            continue
        if error <= float(tolerance_hz) and error < best_error:
            best, best_error = burst, error
    return best


# ---------------------------------------------------------------- a recording


def scan_frequencies(
    *, sample_rate_hz: float, center_frequency_hz: float, bandwidth_hz: float
) -> list[float]:
    """Every half-channel step of the absolute raster the capture measures
    reliably, the receiver's own DC spike left out."""
    step = bandwidth_hz / 2.0
    usable = _USABLE_FRACTION_OF_RATE * sample_rate_hz - bandwidth_hz / 2.0
    first = math.ceil((center_frequency_hz - usable) / step)
    last = math.floor((center_frequency_hz + usable) / step)
    return [
        index * step
        for index in range(first, last + 1)
        if abs(index * step - center_frequency_hz) >= 1.5 * bandwidth_hz
    ]


def profile_recording(
    recording_path: str | Path,
    *,
    frequencies_hz: Sequence[float] = (),
    scan: bool = False,
    bandwidth_hz: float = 12_500.0,
    window_seconds: float = 1.0,
    max_seconds: float | None = None,
    assumed_iq_order: str = "IQ",
    progress: Callable[[int, int], None] | None = None,
) -> dict[str, Any]:
    """The burst pattern of channels in a recording, with nothing known beforehand.

    For each declared frequency: when it was on, how long its bursts and its
    transmissions last, how often they come, and its level while on. With
    `scan`, the same question is asked of every channel step in the capture
    and the ones that were on at all are listed, so a system's frequencies
    need not be known to find them.

    The recording is read one window at a time through the memmap; only the
    on-stretches are kept.
    """
    source = Path(recording_path).expanduser().resolve()
    info = inspect_wave_iq(source, assumed_iq_order=assumed_iq_order)
    if info.center_frequency_hz is None:
        raise ValueError("the recording does not say what frequency it was tuned to")
    reader = IQMemmapReader(info)
    rate = float(info.fmt.sample_rate_hz)
    center = float(info.center_frequency_hz)
    settings = BurstSettings(bandwidth_hz=bandwidth_hz)
    settings.validate()
    window_frames = round(window_seconds * rate)
    windows = info.frame_count // window_frames if window_frames > 0 else 0
    if max_seconds is not None:
        windows = min(windows, int(max_seconds // window_seconds))
    if windows < 1:
        raise ValueError("the recording is shorter than one window")

    usable = _USABLE_FRACTION_OF_RATE * rate
    for frequency in frequencies_hz:
        if abs(float(frequency) - center) > usable:
            raise ValueError(
                f"{float(frequency) / 1e6:.6f} MHz is outside what this recording measures "
                f"reliably ({(center - usable) / 1e6:.4f}-{(center + usable) / 1e6:.4f} MHz)"
            )
    declared = [
        TargetEnvelope(
            frequency_hz=float(frequency), sample_rate_hz=rate, center_frequency_hz=center,
            settings=settings,
        )
        for frequency in frequencies_hz
    ]
    declared_windows: list[list[WindowBursts]] = [[] for _ in declared]

    bank: ChannelBank | None = None
    scanned: dict[int, list[WindowBursts]] = {}
    scanned_bins = 0
    if scan:
        bank = ChannelBank(
            sample_rate_hz=rate,
            center_frequency_hz=center,
            frequencies_hz=scan_frequencies(
                sample_rate_hz=rate, center_frequency_hz=center, bandwidth_hz=bandwidth_hz
            ),
            settings=settings,
        )
    gate = 10.0 ** (settings.gate_db / 10.0)

    started = time.perf_counter()
    for index in range(windows):
        samples = reader.read_complex(index * window_frames, window_frames)
        for envelope, kept in zip(declared, declared_windows, strict=True):
            kept.append(envelope.measure(samples, ordinal=index))
        if bank is not None:
            power = bank.power(samples)
            scanned_bins += power.shape[0]
            # Most channels are empty, so the middle one's median is the
            # noise, and the lower quartile across channels only rises when
            # the whole band does.
            noise = float(np.median(np.median(power, axis=0))) * bank.median_to_mean()
            quiet = np.percentile(power, 25.0, axis=1)
            busy = np.flatnonzero((power >= noise * gate).sum(axis=0) >= settings.min_run_bins)
            for channel in busy:
                found = measure_window(
                    power[:, channel], noise, bin_seconds=bank.bin_seconds, settings=settings,
                    quiet=quiet, ordinal=index,
                )
                if found.runs:
                    scanned.setdefault(int(channel), []).append(found)
        if progress is not None:
            progress(index + 1, windows)

    report: dict[str, Any] = {
        "recording": str(source),
        "center_frequency_hz": center,
        "sample_rate_hz": rate,
        "bandwidth_hz": float(bandwidth_hz),
        "window_seconds": float(window_seconds),
        "seconds_analysed": round(windows * window_seconds, 3),
        "cost_seconds": 0.0,
        "channels": [
            {
                **summarise_bursts(
                    kept, frequency_hz=envelope.frequency_hz, settings=settings,
                    window_seconds=window_seconds, timeline=True,
                ),
                # S/N while on, over this much noise bandwidth.
                "level_width_hz": round(envelope.level_width_hz, 1),
            }
            for envelope, kept in zip(declared, declared_windows, strict=True)
        ],
    }
    if bank is not None:
        found_channels = []
        for channel, kept in sorted(scanned.items()):
            summary = summarise_bursts(
                kept, frequency_hz=bank.frequencies_hz[channel], settings=settings,
                window_seconds=window_seconds, listened_bins=scanned_bins, timeline=True,
            )
            if summary["detected"]:
                summary["windows"] = windows
                summary["level_width_hz"] = round(bank.channel_width_hz, 1)
                found_channels.append((channel, summary))
        # One transmitter shows in two or three neighbouring half-channel
        # steps; the step that was on the longest, then the strongest, is it.
        groups: list[list[tuple[int, dict[str, Any]]]] = []
        for channel, summary in found_channels:
            if groups and channel - groups[-1][-1][0] == 1:
                groups[-1].append((channel, summary))
            else:
                groups.append([(channel, summary)])
        report["scan"] = {
            "channels_looked_at": len(bank.frequencies_hz),
            "step_hz": bandwidth_hz / 2.0,
            "found": [
                max(group, key=lambda item: (item[1]["on_seconds"], item[1]["level_db"]))[1]
                for group in groups
            ],
        }
    report["cost_seconds"] = round(time.perf_counter() - started, 2)
    return report
