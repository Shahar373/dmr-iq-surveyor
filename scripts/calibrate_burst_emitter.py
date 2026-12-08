#!/usr/bin/env python3
"""What bursts cost the region, measured with the `geo calibrate` engine.

A transmitter that sends in bursts changes three things about a campaign's
measurements, and this script applies each to the simulated campaigns of
`geo.calibration` before `solve_site` (unchanged) sees them:

  intercept    a stop in range hears the emitter only with this probability;
               otherwise the emitter was silent while the receiver was there
  absence      what a stop that heard nothing becomes:
                 ignored   dropped (today's `absence_not_evidence`)
                 admitted  a non-detection, as for a continuous carrier
                 soft      a non-detection whose likelihood is
                           (1 - q) + q * Phi(...): "silent with probability
                           1 - q, otherwise too weak" -- a prototype, patched
                           into the solver's censored term for this run only
  dilution     a level read low by a random amount (bias and spread in dB),
               as when a burst fills part of a measurement window
  repeaters    the emitter is a site of several transmitters at one place,
               one frequency each, and a stop hears whichever was keyed. Each
               has its own fixed level offset (power, combiner loss), drawn
               once per campaign with this spread in dB

Every variant of a scenario is drawn from the same seed, so rows differ only
by the treatment.

    python scripts/calibrate_burst_emitter.py --scenario closed30
    python scripts/calibrate_burst_emitter.py --scenario drive40 --variants baseline,ignored

Results are recorded in docs/phase8-burst-emitter-feasibility.md. A row of 40
trials takes one to a few minutes on the test-grade grid, the drive scenarios
longest. Areas compare between rows only where the regions close (`closed30`):
a region cut off by the grid's edge is as large as the grid, and the grid
follows the stops the solver was given.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import math

import numpy as np

import dmr_iq_surveyor.geo.calibration as calibration
import dmr_iq_surveyor.geo.solver as solver
from dmr_iq_surveyor.geo.model import SolveSettings

SCENARIOS = {
    "ring12": {"stops": 12, "layout": "ring", "reference_level_db": 27.0},
    "random16": {"stops": 16, "layout": "random", "reference_level_db": 30.0},
    "drive40": {
        "stops": 40,
        "layout": "drive_loop",
        "drive_spacing_m": 150.0,
        "radius_m": 3000.0,
        "reference_level_db": 27.0,
        "correlation_m": 500.0,
    },
    # A whole loop around the target, not one arc of it: 60 bins @ 300 m.
    "loop60": {
        "stops": 60,
        "layout": "drive_loop",
        "drive_spacing_m": 300.0,
        "radius_m": 3000.0,
        "reference_level_db": 27.0,
        "correlation_m": 500.0,
    },
    # Stops well inside and well outside the range, so that the region of a
    # continuous carrier closes instead of running to the edge of the grid.
    # The only scenario here whose areas can be compared between treatments.
    "closed30": {
        "stops": 30,
        "layout": "random",
        "radius_m": 7000.0,
        "reference_level_db": 30.0,
    },
}


@dataclasses.dataclass(frozen=True, slots=True)
class Treatment:
    absence: str = "admitted"   # ignored | admitted | soft
    intercept: float = 1.0      # P(a stop in range catches a burst)
    told: float | None = None   # soft only: the q the solver is told (default: intercept)
    bias_db: float = 0.0        # dilution: mean of the level error (negative reads low)
    spread_db: float = 0.0      # dilution: its standard deviation
    repeaters: int = 1          # transmitters at the site, one frequency each
    repeater_spread_db: float = 0.0  # standard deviation of their level offsets


VARIANTS = {
    # A continuous carrier: every non-detection is evidence.
    "baseline": Treatment(),
    # Today's intermittent handling, with every in-range stop catching a burst.
    "ignored": Treatment(absence="ignored"),
    "ignored_p60": Treatment(absence="ignored", intercept=0.6),
    "ignored_p30": Treatment(absence="ignored", intercept=0.3),
    # A bursty emitter declared continuous, or absences admitted on too short a dwell.
    "admitted_p95": Treatment(intercept=0.95),
    "admitted_p80": Treatment(intercept=0.8),
    "admitted_p50": Treatment(intercept=0.5),
    # The prototype: absences weighed by the chance the emitter was on at all.
    "soft_p95": Treatment(absence="soft", intercept=0.95),
    "soft_p80": Treatment(absence="soft", intercept=0.8),
    "soft_p50": Treatment(absence="soft", intercept=0.5),
    "soft_p30": Treatment(absence="soft", intercept=0.3),
    # ... and told the wrong chance, in both directions.
    "soft_p50_told80": Treatment(absence="soft", intercept=0.5, told=0.8),
    "soft_p50_told30": Treatment(absence="soft", intercept=0.5, told=0.3),
    # Levels read low because a burst filled only part of the window.
    "ignored_diluted": Treatment(absence="ignored", bias_db=-6.0, spread_db=3.0),
    "ignored_p60_diluted": Treatment(absence="ignored", intercept=0.6, bias_db=-6.0, spread_db=3.0),
    # A trunked site of four frequencies (section 11 of the study).
    # One of them followed: the site is on it a quarter of the time.
    "one_of_four": Treatment(absence="ignored", intercept=0.25),
    # All four as one emitter, still declared intermittent.
    "site_ignored": Treatment(absence="ignored", repeaters=4),
    "site_ignored_2db": Treatment(absence="ignored", repeaters=4, repeater_spread_db=2.0),
    "site_ignored_4db": Treatment(absence="ignored", repeaters=4, repeater_spread_db=4.0),
    # ... and declared continuous, so that silences count.
    "site_admitted": Treatment(repeaters=4),
    "site_admitted_2db": Treatment(repeaters=4, repeater_spread_db=2.0),
    "site_admitted_4db": Treatment(repeaters=4, repeater_spread_db=4.0),
    # ... with one of the four frequencies never declared: a quarter of the
    # stops in range are silent on everything that is followed.
    "site_three_of_four_ignored": Treatment(absence="ignored", intercept=0.75, repeaters=3,
                                            repeater_spread_db=2.0),
    "site_three_of_four_admitted": Treatment(intercept=0.75, repeaters=3,
                                             repeater_spread_db=2.0),
}


def grid_settings(correlation_m: float) -> SolveSettings:
    """The grid the Phase 8 tables were measured on."""
    return SolveSettings(
        margin_m=8000.0,
        coarse_resolution_m=800.0,
        resolution_m=200.0,
        target_fine_cells=4000,
        max_fine_cells=20_000,
        max_coarse_cells=20_000,
        shadowing_correlation_m=correlation_m,
    )


def apply(
    measurements: list,
    rng: np.random.Generator,
    treatment: Treatment,
    site: np.random.Generator | None = None,
) -> list:
    """One campaign as a bursty emitter would have left it."""
    treated = []
    # The site's transmitters, from a stream of their own so that the stops'
    # draws below are the same with and without them.
    site = site or np.random.default_rng(0)
    offsets = treatment.repeater_spread_db * site.standard_normal(max(treatment.repeaters, 1))
    for item in measurements:
        # Drawn for every stop, heard or not, so the stream does not depend
        # on the treatment.
        caught = rng.uniform() < treatment.intercept
        error = treatment.bias_db + treatment.spread_db * rng.standard_normal()
        error += float(offsets[int(site.integers(len(offsets)))])
        heard = False
        if item.detected and caught:
            level = item.level_db + error
            # A reading diluted under the detector's gate is a miss.
            if level >= item.censor_level_db:
                treated.append(dataclasses.replace(item, level_db=level))
                heard = True
        if heard or treatment.absence == "ignored":
            continue
        treated.append(dataclasses.replace(item, detected=False, level_db=None))
    return treated


def run(scenario_name: str, variant: str, trials: int, seed: int, model_l: float) -> dict:
    treatment = VARIANTS[variant]
    original_simulate = calibration.simulate_measurements
    original_log_ndtr = solver.tabulated_log_ndtr
    counter = iter(range(10**9))

    def bursty(scenario, rng, settings):
        measurements, truth = original_simulate(scenario, rng, settings)
        trial = next(counter)
        own = np.random.default_rng([seed, trial])
        site = np.random.default_rng([seed, trial, 1])
        return apply(measurements, own, treatment, site), truth

    calibration.simulate_measurements = bursty
    if treatment.absence == "soft":
        told = treatment.told if treatment.told is not None else treatment.intercept
        log_silent, log_on = math.log1p(-told), math.log(told)

        def soft_log_ndtr(z):
            return np.logaddexp(log_silent, log_on + original_log_ndtr(z))

        solver.tabulated_log_ndtr = soft_log_ndtr
    try:
        report = calibration.run_calibration(
            calibration.CalibrationScenario(
                trials=trials, seed=seed, censor_level_db=6.0, **SCENARIOS[scenario_name]
            ),
            grid_settings(model_l),
            keep_trials=True,
        )
    finally:
        calibration.simulate_measurements = original_simulate
        solver.tabulated_log_ndtr = original_log_ndtr
    coverage = report["coverage_all_surfaces"]
    accuracy = report["accuracy_all_surfaces"]
    outcomes = report["trial_outcomes"]
    return {
        "scenario": scenario_name,
        "variant": variant,
        "treatment": dataclasses.asdict(treatment),
        "trials": trials,
        "surfaces": accuracy["trials"],
        "coverage_50": coverage["0.5"]["coverage"],
        "coverage_90": coverage["0.9"]["coverage"],
        "verdict_90": coverage["0.9"]["verdict"],
        "mode_error_m_median": accuracy["mode_error_m_median"],
        "mode_error_m_p90": accuracy["mode_error_m_p90"],
        "area_km2_90_median": accuracy["area_km2_0.9_median"],
        "detections_mean": sum(o["detections"] for o in outcomes) / trials,
        "non_detections_mean": sum(o["non_detections"] for o in outcomes) / trials,
        "status_counts": report["status_counts"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scenario", choices=sorted(SCENARIOS), default="closed30")
    parser.add_argument("--variants", default=",".join(VARIANTS), help="comma-separated")
    parser.add_argument("--trials", type=int, default=40)
    parser.add_argument("--seed", type=int, default=11)
    parser.add_argument("--model-correlation-m", type=float, default=500.0)
    args = parser.parse_args()
    for variant in args.variants.split(","):
        row = run(args.scenario, variant, args.trials, args.seed, args.model_correlation_m)
        print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
