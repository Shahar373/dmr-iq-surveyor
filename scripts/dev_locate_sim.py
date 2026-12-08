#!/usr/bin/env python3
"""Serve the field app against a simulated receiver, GPS and car.

For looking at the Locate page (`/locate`) without hardware: a development
aid, never a measurement. One transmitter, one car on a loop of road around
it, and a receiver whose level follows the car. Nothing here is used by the
package; the service is the real `web.server.create_server`, with the SDR
and the GNSS reader replaced at the seams the tests already use.

    python scripts/dev_locate_sim.py                       # continuous carrier
    python scripts/dev_locate_sim.py --burst-on 0.3 --burst-period 4
    python scripts/dev_locate_sim.py --speedup 4 --port 8765
    # a trunked site: beacons, on one of three frequencies at a time
    python scripts/dev_locate_sim.py --burst-on 0.12 --burst-period 1.92 \
        --site-mhz 469.3625,469.5 --rest-seconds 40

Then open http://127.0.0.1:8765/locate and type the printed frequency.

The car drives only while a drive is running and no "measure here" hold is
active, so a calibration and a hold see a parked car, as they do in the
field. `--speedup` runs the receiver, the car and the bursts faster than
real time; the page's own timers do not speed up with it.
"""

from __future__ import annotations

import argparse
import math
import sys
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests"))

from fixtures.device_probe import StubProbeRunner, mocked_absent, present  # noqa: E402

import dmr_iq_surveyor.live.session as live_session  # noqa: E402
from dmr_iq_surveyor.capture.device import DeviceSettings  # noqa: E402
from dmr_iq_surveyor.capture.gnss import GNSS_SOURCE_USB, GnssFix  # noqa: E402
from dmr_iq_surveyor.web.server import create_server  # noqa: E402
from dmr_iq_surveyor.web.service import FieldSettings  # noqa: E402

EARTH_M_PER_DEG = 111_320.0
CHANNEL_HZ = 12_500.0


class World:
    """Where the car is and how loud the transmitter is there."""

    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.centre = (args.lat, args.lon)
        # The transmitter sits off-centre, so the loop is not symmetric about it.
        self.tx_xy = (args.tx_east_m, args.tx_north_m)
        self.odometer_m = 0.0
        self.moving = False
        self.started = time.monotonic()
        self.lock = threading.Lock()

    def sim_time(self) -> float:
        return (time.monotonic() - self.started) * self.args.speedup

    def car_xy(self) -> tuple[float, float]:
        with self.lock:
            angle = self.odometer_m / self.args.loop_radius_m
        return (
            self.args.loop_radius_m * math.cos(angle),
            self.args.loop_radius_m * math.sin(angle),
        )

    def car_latlon(self) -> tuple[float, float]:
        x, y = self.car_xy()
        latitude = self.centre[0] + y / EARTH_M_PER_DEG
        longitude = self.centre[1] + x / (
            EARTH_M_PER_DEG * math.cos(math.radians(self.centre[0]))
        )
        return latitude, longitude

    def advance(self, wall_seconds: float) -> None:
        if self.moving:
            with self.lock:
                self.odometer_m += self.args.speed_mps * wall_seconds * self.args.speedup

    def level_db(self) -> float:
        """Excess S/N over the channel at the car, in dB: log-distance plus a
        smooth shadowing field a few hundred metres across."""
        x, y = self.car_xy()
        distance = max(50.0, math.hypot(x - self.tx_xy[0], y - self.tx_xy[1]))
        shadow = self.args.shadow_db * (
            math.sin(x / 310.0 + 1.3) * math.cos(y / 270.0 - 0.4)
            + 0.6 * math.sin((x + y) / 520.0)
        )
        return (
            self.args.level_at_1km_db
            - 10.0 * self.args.path_loss_exponent * math.log10(distance / 1000.0)
            + shadow
        )

    def keyed(self, sim_seconds: np.ndarray) -> np.ndarray | None:
        """Which samples the transmitter is on for, or None for always."""
        period = self.args.burst_period
        if not period or self.args.burst_on >= period:
            return None
        return np.mod(sim_seconds, period) < self.args.burst_on

    def site_frequencies_hz(self) -> list[float]:
        """The transmitting place's frequencies: the target's, then `--site-mhz`."""
        further = [float(part) * 1e6 for part in self.args.site_mhz.split(",") if part.strip()]
        return [self.args.frequency_mhz * 1e6, *further]

    def on_frequency(self, sim_seconds: float) -> int:
        """Which of the site's frequencies is on the air now: it moves to the
        next every `--rest-seconds`, as a trunked site's rest channel does."""
        count = len(self.site_frequencies_hz())
        if count < 2 or self.args.rest_seconds <= 0:
            return 0
        return int(sim_seconds // self.args.rest_seconds) % count


class SimulatedRoadReceiver:
    """The gain model of tests/fixtures/simulated_receiver.py (front-end noise
    that follows the gain, a fixed ADC floor, a hard rail), at whatever rate
    and centre it is opened with, hearing `world`'s transmitter as a flat
    ~8 kHz carrier rather than a bare tone, so the survey detector classifies
    it as it would a real narrowband channel."""

    noise_db = -95.0
    adc_noise_db = -72.0

    def __init__(self, world: World, target_hz: float) -> None:
        self.world = world
        self.target_hz = target_hz
        self.rng = np.random.default_rng(7)
        self.overflow_count = 0
        self.applied_settings: dict = {}
        self.observed_identity = {"label": "simulated receiver"}
        self.rate = 2_000_000.0
        self.gain_db = 0.0
        self.noise_figure_db = 0.0
        self.carrier = np.zeros(1, dtype=np.complex64)
        self.cursor = 0
        self.delivered = 0
        self.opened_at_sim = 0.0

    def _apply(self, ifgr: float, lna: int) -> None:
        if not 20 <= ifgr <= 59 or not 0 <= lna <= 9:
            raise ValueError("gain out of range")
        self.gain_db = 80.0 - 6.0 * lna - ifgr
        self.noise_figure_db = 2.0 * lna

    def open(self, settings: DeviceSettings) -> None:
        self._apply(float(settings.if_gain_reduction_db), int(settings.lna_state))
        self.rate = float(settings.sample_rate_hz)
        size = 1 << 20
        spectrum = self.rng.standard_normal(size) + 1j * self.rng.standard_normal(size)
        magnitude = np.abs(np.fft.fftfreq(size, 1.0 / self.rate))
        flat, roll = 3200.0, 1600.0
        shape = np.where(
            magnitude <= flat, 1.0,
            np.where(magnitude <= flat + roll,
                     0.5 * (1.0 + np.cos(np.pi * (magnitude - flat) / roll)), 0.0),
        )
        base = np.fft.ifft(spectrum * shape)
        base /= np.sqrt(np.mean(np.abs(base) ** 2))
        # A whole number of cycles over the buffer, so it repeats seamlessly.
        # One carrier per frequency of the site; only one is on at a time.
        self.carriers = []
        for frequency in self.world.site_frequencies_hz():
            cycles = round((frequency - float(settings.center_frequency_hz)) * size / self.rate)
            self.carriers.append(
                (base * np.exp(2j * np.pi * cycles * np.arange(size) / size)).astype(np.complex64)
            )
        self.carrier = self.carriers[0]
        self.cursor = 0
        self.delivered = 0
        self.opened_at_sim = self.world.sim_time()
        self.failed_once = False

    def set_gain(self, ifgr: float, lna: int) -> None:
        self._apply(ifgr, lna)

    def read_stream_chunk(self, max_frames: int) -> np.ndarray:
        frames = min(max_frames, 131_072)
        fail_after = self.world.args.receiver_fail_after
        if fail_after and not self.failed_once and self.delivered / self.rate >= fail_after:
            # Once: the drive started again afterwards runs normally, as after
            # a cable pushed back in.
            self.failed_once = True
            raise RuntimeError("SoapySDR readStream failed: SOAPY_SDR_TIMEOUT (simulated)")
        # Paced on the simulation clock, like a radio that delivers samples at
        # its own rate and no faster.
        due = self.opened_at_sim + (self.delivered + frames) / self.rate
        ahead = due - self.world.sim_time()
        if ahead > 0:
            time.sleep(ahead / self.world.args.speedup)
        gain = 10 ** (self.gain_db / 10)
        front_end = 10 ** ((self.noise_db + self.noise_figure_db) / 10) * gain
        sigma = math.sqrt((front_end + 10 ** (self.adc_noise_db / 10)) / 2)
        out = self.rng.standard_normal((frames, 2), dtype=np.float32).view(np.complex64)[:, 0]
        out = out * np.float32(sigma)
        # S/N over the channel -> carrier power, against the noise density
        # before the noise figure, as a real front end would have it.
        carrier_power = (
            10 ** (self.world.level_db() / 10)
            * 10 ** (self.noise_db / 10) * gain * CHANNEL_HZ / self.rate
        )
        index = (self.cursor + np.arange(frames)) % self.carrier.size
        on_air = self.carriers[
            self.world.on_frequency(self.opened_at_sim + self.delivered / self.rate)
        ]
        wave = on_air[index] * np.float32(math.sqrt(carrier_power))
        keyed = self.world.keyed(
            self.opened_at_sim + (self.delivered + np.arange(frames)) / self.rate
        )
        if keyed is not None:
            wave = wave * keyed
        out = out + wave
        self.cursor = int((self.cursor + frames) % self.carrier.size)
        self.delivered += frames
        np.clip(out.real, -1, 1, out=out.real)
        np.clip(out.imag, -1, 1, out=out.imag)
        return out

    def close(self) -> None:
        pass


class FakeGnss:
    """Stands in for `capture.gnss.GnssReader`: reports a healthy USB receiver."""

    def __init__(self, poor: bool = False) -> None:
        self.fixes = 0
        self.last = time.monotonic()
        self.poor = poor
        self.outage = False

    @property
    def satellites(self) -> int:
        return 2 if self.outage else (4 if self.poor else 11)

    @property
    def hdop(self) -> float:
        return 6.5 if self.poor else 0.9

    def status(self) -> dict:
        return {
            "configured": "simulated", "device": "simulated",
            "state": "no_fix" if self.outage else "fix", "error": "",
            "sentences": self.fixes * 2, "bad_sentences": 0, "fixes": self.fixes,
            "satellites": self.satellites, "hdop": None if self.outage else self.hdop,
            "last_fix": None, "opened_at_utc": None,
            "reconnects": 0, "last_sentence_age_s": 0.2,
            "fix_age_s": round(time.monotonic() - self.last, 1),
        }

    def close(self) -> None:
        pass

    stop = close


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--frequency-mhz", type=float, default=469.35)
    parser.add_argument("--lat", type=float, default=32.0853)
    parser.add_argument("--lon", type=float, default=34.7818)
    parser.add_argument("--loop-radius-m", type=float, default=2200.0)
    parser.add_argument("--tx-east-m", type=float, default=600.0)
    parser.add_argument("--tx-north-m", type=float, default=-400.0)
    parser.add_argument("--speed-mps", type=float, default=14.0, help="car speed, about 50 km/h")
    parser.add_argument("--speedup", type=float, default=1.0)
    parser.add_argument("--level-at-1km-db", type=float, default=24.0)
    parser.add_argument("--path-loss-exponent", type=float, default=3.5)
    parser.add_argument("--shadow-db", type=float, default=4.0)
    parser.add_argument("--burst-on", type=float, default=0.0, help="seconds on per period")
    parser.add_argument("--burst-period", type=float, default=0.0, help="0 = continuous")
    parser.add_argument(
        "--site-mhz", default="",
        help="further frequencies of the same transmitter, comma-separated: a trunked site",
    )
    parser.add_argument(
        "--rest-seconds", type=float, default=40.0,
        help="with --site-mhz: how long the site stays on one frequency before the next",
    )
    parser.add_argument("--work-dir", type=Path, default=None)
    faults = parser.add_argument_group("faults, to see how the page reports them")
    faults.add_argument(
        "--gps-outage", default="", metavar="START,LENGTH",
        help="the USB GNSS loses its fix START seconds into each drive, for LENGTH seconds",
    )
    faults.add_argument("--gps-poor", action="store_true", help="4 satellites, HDOP 6.5")
    faults.add_argument(
        "--receiver-fail-after", type=float, default=0.0, metavar="SECONDS",
        help="the receiver stops delivering samples, once, after this much of a stream",
    )
    faults.add_argument(
        "--no-receiver-for", type=float, default=0.0, metavar="SECONDS",
        help="no SDR is found for the first SECONDS after start (then Rescan finds it)",
    )
    args = parser.parse_args()
    outage_start, outage_length = (
        (float(v) for v in args.gps_outage.split(",")) if args.gps_outage else (0.0, 0.0)
    )

    work = args.work_dir or Path(tempfile.mkdtemp(prefix="locate-sim-"))
    world = World(args)
    target_hz = args.frequency_mhz * 1e6
    receiver = SimulatedRoadReceiver(world, target_hz)
    # The drive opens its own device unless handed one; this is that seam.
    live_session.SoapyIqDevice = lambda: receiver

    settings = FieldSettings(
        database_path=work / "db.sqlite3",
        output_root=work / "out",
        recordings_dir=work / "rec",
        site_profile=str(REPO / "config" / "sites" / "home.example.yaml"),
        map_center=(args.lat, args.lon),
        map_zoom=13,
        campaign_id="sim_startup",
    )
    found = present("RSP1B (simulated)")
    born = time.monotonic()

    def probe(driver: str):
        missing = time.monotonic() - born < args.no_receiver_for
        return mocked_absent(driver) if missing else found(driver)

    server = create_server(settings, port=args.port, probe_runner=StubProbeRunner(probe))
    service = server.service
    service.calibration_device_factory = lambda: receiver
    gnss = FakeGnss(poor=args.gps_poor)
    service._gnss = gnss

    def drive_the_car() -> None:
        last = time.monotonic()
        drive_began = None
        while True:
            time.sleep(0.2)
            now = time.monotonic()
            status = service.live_status()
            hold = status.get("hold") or {}
            running = bool(status.get("running"))
            world.moving = running and not hold.get("active")
            world.advance(now - last)
            last = now
            drive_began = (drive_began or now) if running else None
            into_drive = (now - drive_began) if drive_began else -1.0
            gnss.outage = bool(
                outage_length and outage_start <= into_drive < outage_start + outage_length
            )
            if gnss.outage:
                continue   # the car moves on; nobody is told where it is
            latitude, longitude = world.car_latlon()
            gnss.fixes += 1
            gnss.last = now
            service._accept_gnss_fix(
                GnssFix(
                    latitude=latitude, longitude=longitude,
                    speed_mps=args.speed_mps if world.moving else 0.0, course_deg=None,
                    satellites=gnss.satellites, hdop=gnss.hdop, altitude_m=None,
                    time_utc=datetime.now(UTC).isoformat(), source=GNSS_SOURCE_USB,
                )
            )

    threading.Thread(target=drive_the_car, daemon=True).start()
    burst = (
        f"bursts {args.burst_on:g} s every {args.burst_period:g} s"
        if args.burst_period else "continuous"
    )
    print(f"simulated transmitter on {args.frequency_mhz:.3f} MHz ({burst}); data in {work}")
    print(f"open http://127.0.0.1:{args.port}/locate", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
