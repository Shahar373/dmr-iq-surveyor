# Phase 8: locating a transmitter that sends in bursts (feasibility)

Status: **feasibility study, 2026-12-07, owner's request. Nothing in the package changed.**
Everything here is measured on synthetic signals and simulated campaigns. No recording of a real
bursty transmitter has been analysed, so every number below is what the existing code does to a
keyed carrier in white noise, not what a field campaign will show. Section 8 lists what that leaves
out.

It sits beside [`phase8-fixed-emitter-geolocation.md`](phase8-fixed-emitter-geolocation.md), whose
section 3.3 already says that the `absence_not_evidence` rule for intermittent emitters is to be
revisited "with occupancy-aware dwell". This is the measurement that revisit needs.

## 1. The question, and the short answer

*Can the Phase 8 chain (live drive → levels → `geo emitter solve`) locate a fixed transmitter that
is on the air in bursts instead of continuously?*

It depends on two numbers of the transmitter: how long a burst is, and how long the silence
between bursts is.

| the transmitter | today, unchanged | what is missing |
|---|---|---|
| keyed fast and regularly while it is "on" (TDMA-like: 30 ms on / 30 ms off) | **works as a continuous carrier.** Detected in every window; the level reads a constant 3 dB low, which the unknown transmit power absorbs. Can be declared `continuous` | nothing |
| bursts of a second or more (push-to-talk, long telemetry frames) | **works when declared `intermittent` and measured standing.** A burst that fills a window is measured as accurately as a carrier. The cost is waiting for it, and a region that no longer closes, because silent places stop counting (section 4.4) | absences that count again once the stand is long enough (stage B3) |
| bursts of 60 ms – 1 s | **detected, but measured low** by up to 10 dB, by an amount that depends on how the burst fell in the window. Range shrinks accordingly; weak bursts under ~150 ms are often missed | a level taken only while the transmitter is on (stage B1). Prototype: within ±0.5 dB |
| bursts under ~60 ms, alone (not a fast train) | **not detected, at any signal strength.** The drive looks at 20 % of each second, and its detector needs the channel to stand out in more than one of 24 looks | a power envelope of the target's channel over every sample (stage B2). Prototype: 2 ms bursts, at 1 % of a core on a desktop CPU |
| any of the above, minutes apart | feasible in principle, slow in practice: each place needs a stand of about the gap between bursts | patience, or a second receiver left in place |
| a trunked site that hops between its repeaters' frequencies (the owner's case, Capacity Plus: section 1.2) | **one frequency at a time works as above**, with beacons that read 2–9 dB low and minutes of silence while the site is active on another frequency | the site declared as one emitter on several frequencies (stage B5), and the gated level (B1) |

**Since section 10 (2026-12-07) the rows above describe a target declared `continuous`, and
recordings surveyed offline.** A Locate drive on a target declared `intermittent` now follows its
channel sample by sample: bursts down to a few milliseconds are heard, the level is the level
while on whatever the pattern, and the pattern is reported instead of having to be known. The
last row (waiting for a transmitter that is minutes apart) is unchanged.

**Since section 11 (2026-12-07) a trunked site can be declared as one emitter on several
frequencies**, heard when any of them is. Where its frequencies are known, the wait is no longer
for one frequency's turn but for the site, which is on the air every couple of seconds.

So, as the study found it: **feasible for bursts of about a second and longer with the app as it is** (the usability pass
of the same date put *intermittent* and a 1/3/5-minute hold on the main screens for this), and
**feasible for shorter bursts after two additive measurement changes** whose prototypes are
measured below. The estimator itself needs no change to give honest regions: where only
detections were used and the levels were not diluted, the 90 % region held the transmitter in
85–98 % of simulated campaigns. What bursts cost is region size and time, not honesty — with two
exceptions found here (section 4.4): a bursty emitter declared `continuous` and driven past, and
levels of sub-second bursts diluted by several dB.

### 1.1 The owner's case: bursts of about 30 ms

After the first version of this study the owner said that each burst of the transmitter of
interest is typically about 30 ms long. How the bursts repeat was not yet known, and for a 30 ms
burst that is the whole question. Measured the same way as section 3.2 (20 trials per cell, drive
bin of 10 s / hold of 60 s; a burst falls in every dwell in all of these rows):

| a 30 ms burst every | heard today, on-level 20 dB | heard today, on-level 10 dB | level error today | gated prototype: heard | envelope prototype: heard |
|---|---:|---:|---:|---:|---:|
| 60 ms (30 on / 30 off) | 100 / 100 % | 100 / 100 % | −1.6 dB | 100 % | – |
| 120 ms | 100 / 100 % | 100 / 100 % | −4.4 dB | 100 % | – |
| 250 ms | 100 / 100 % | 95 / 100 % | −7.5 dB | 100 % | – |
| 0.5 s | 80 / 75 % | 50 / 70 % | −9 dB | 100 % | – |
| 1 s | 5 / 10 % | 0 / 5 % | – | 80–95 % | 100 % |
| 5 s | 0 / 0 % | 0 / 0 % | – | 70–90 % | 100 % (per burst) |

("Heard" is drive bin / hold. The envelope column is one 30 ms burst in a second, 100 trials at
each of 3, 6, 10 and 20 dB: every one detected, level within ±1 dB, no false alarm in 100
noise-only seconds.)

- **A fast train of 30 ms bursts is located today.** While the transmitter is keyed in a TDMA-like
  30 on / 30 off pattern, a window sees it exactly as it sees a carrier 3 dB weaker. If the
  transmissions themselves come and go (seconds of train, then silence), it is the "bursts of a
  second or more" row of the table above: declare it `intermittent` and stand.
- **Up to about four bursts a second it is still heard, but 4–9 dB low**, so to a half or two
  thirds of the range.
- **One 30 ms burst a second or sparser is not heard today**, in a drive bin or in a hold, at
  10 dB or at 20 dB. A hold does not help: every window is blind in the same way.
- The gated level (B1) is a partial answer for sparse 30 ms bursts — it sees most of them, but
  when the burst only half fills the one frame that caught it the level reads low (a tail of
  −4 to −15 dB). **The channel envelope (B2) is the answer for this case**: every 30 ms burst,
  down to 3 dB, at the right level.

So for this transmitter the order of section 7 changes: **B2 first**, unless the bursts turn out
to come as a fast train, in which case nothing is needed to start measuring in the field.

**The owner's answer (2026-12-07): it is the fast train.** While it transmits, the bursts come
30 ms on / 30 ms off, and a transmission comes every few minutes. So:

- Nothing has to be built to start: each transmission is heard as a carrier 3 dB weaker (first
  row of the table). The target is declared `intermittent`, because between transmissions there
  is nothing to hear.
- The limit is not detection but **being there when it transmits**. A drive-by lasts seconds and
  the gap is minutes, so most drive bins are silent. Stand: holds of 3–5 minutes, chosen on the
  drive screen (section 5).
- The regions will stay open, since an `intermittent` target's silences are ignored. The step
  that would close them is **B3** (absences that count in proportion to the hold), not B2: with
  holds about as long as the gap, `q` is high enough for B3 to matter (section 4.4, finding 5).
- Still unknown: how long one transmission lasts. If it is under about a second, a hold hears it
  in a single window and the level is diluted (section 3.1), and B1 becomes worth its small cost.

### 1.2 The system behind the bursts: MOTOTRBO Capacity Plus

The owner then said what the burst work is for: a **Capacity Plus** system (Motorola's
single-site DMR trunking), "which transmits in bursts". That changes what the target *is* more
than how a burst is detected, so it is set out here before anything is built on it.

**What a Capacity Plus site puts on the air.** From public descriptions, not from a measurement
of this system; the confidence of each line is stated.

| | source and confidence |
|---|---|
| A site is several repeaters at one place, one frequency pair each | well established |
| A repeater with no call de-keys ("hibernates") when its Subscriber Inactivity Timer expires: 6 s by default, 1–7 s | TRBOnet knowledge base |
| One repeater at a time hosts the **rest channel** and, while idle, sends short **beacons** | TRBOnet knowledge base |
| The beacon interval is programmable; about every 2 s is what is reported (1.92 s fits one published example) | a forum report and an inference from the rotation article: weak |
| How long one beacon lasts | **not found** |
| The rest channel **moves to another repeater** at the start of every call, and after a time-out with no calls (minutes) | cwh050 wiki; RadioReference wiki |
| During a call the repeater is keyed until the inactivity timer runs out | same |
| A keyed DMR repeater fills both time slots, so its output is continuous; a subscriber radio sends one 27.5 ms burst per 60 ms frame, which is exactly "30 on / 30 off" | the DMR air interface from memory; not checked against a source here |

So on **one** frequency of such a site a receiver sees: beacons every couple of seconds for as
long as the rest channel sits there, a continuous carrier for the length of a call, and nothing
for minutes while the rest channel is on another repeater. That is the owner's "every few
minutes".

**Three consequences.**

1. **Which side is being measured has to be settled first.** A train of 30 ms on / 30 ms off is
   what a *subscriber radio* looks like on the repeater's input frequency; a repeater's output is
   normally continuous while keyed. Subscriber radios are many, they move, and they share that
   one frequency, so they are not a fixed emitter and section 6, item 5 applies in full: the
   levels would be a mixture and the region meaningless. The fixed emitters of a Capacity Plus
   site are its repeaters, on their **output** frequencies. If the 30 / 30 pattern was seen on an
   output frequency, then the beacon itself is sent on one slot, which the sources above neither
   say nor exclude. A few minutes of IQ recorded standing still settles it (below).

2. **A site is one place on several frequencies, and Locate knows one frequency.** Today a
   target is one frequency with one campaign (`emitter_targets.frequency_hz`). A stand at which
   frequency A was silent because the rest channel was on B is a "silent" stand. Yet the site as
   a whole is never silent for longer than one beacon interval. If the repeaters' output
   frequencies were declared as *one* emitter, heard when any of them is heard, a ten-second
   drive bin would catch a beacon nearly every time, the emitter could honestly be declared
   `continuous`, and silences would count again. In the stands of section 4 that is the
   difference between a mode error of 1.0 km with 18 of 40 regions closed (continuous) and
   2.4 km with none closed (detections only). This is the largest gain available for this
   system and it needs no burst detector. It is stage **B5** in section 7. Its limits: the
   frequencies must be declared by the owner (the detector still looks at everything; only the
   attribution changes); a capture measures about ±0.8 MHz around its centre (and Locate's band
   profile is ±250 kHz around the target today), while a site's frequencies can be spread wider
   than that; and the repeaters may differ by a few dB in power
   and combiner loss, which `geo calibrate` has to show is tolerable or the solver has to carry
   as a per-frequency offset.

3. **A beacon's level reads low, by an amount that depends on its length.** Measured as in
   section 3.2 (20 trials per cell, a solid burst every 1.92 s; a beacon sent on one slot only
   would read a further 3 dB low):

   | one beacon lasts | heard, on-level 20 dB (drive bin / hold) | level error | heard, on-level 10 dB | level error | gated prototype: heard, error |
   |---|---:|---:|---:|---:|---:|
   | 60 ms | 100 / 100 % | −9.3 dB | 35 / 90 % | −7.7 dB | 100 %, ±0.6 dB |
   | 120 ms | 100 / 100 % | −7.6 dB | 95 / 100 % | −6.7 dB | 100 %, ±0.3 dB |
   | 240 ms | 100 / 100 % | −5.1 dB | 100 / 100 % | −4.5 dB | 100 %, ±0.2 dB |
   | 480 ms | 100 / 100 % | −2.2 to −3.2 dB | 100 / 100 % | −1.9 to −2.5 dB | 100 %, ±0.2 dB |

   So beacons are heard, in a drive bin as well as in a hold, unless they are both short and
   weak. But a place that caught a call reads the true level and a place that caught only
   beacons reads 2–9 dB under it, and the two are mixed in one campaign. A scatter of that size
   is larger than the shadowing the solver assumes. The gated level (**B1**) removes it, and it
   is therefore wanted for this system after all.

**Order for a Capacity Plus site**, replacing the end of section 1.1: establish the side and the
beacon pattern from a recording; then **B1** (levels that do not depend on what was caught) and
**B5** (the site as one emitter). **B3** is the fallback if B5 cannot be used, for instance when
only one of the site's frequencies is known. B2 is needed only if a beacon turns out to be
shorter than about 60 ms.

**What would settle the unknowns: one recording.** Five minutes of IQ taken standing still
within good range of the site, wide enough to hold as many of its frequencies as fit, shows per
frequency whether the bursts are 30 / 30 trains or solid, how long a beacon lasts, how often it
comes, and when the rest channel moves. The envelope reduction of section 3.4 is the right
instrument, but the prototype here runs on synthetic IQ only; pointing it at a recording
(chunked, through the existing memmap reader) is a small script and the natural first step.

Sources for the table: the TRBOnet knowledge base article "Repeater states"
(`trbonet.com/kb/repeater-states/`), the cwh050 wiki pages "Capacity Plus" and "Adaptive Rest
Channel Rotation" (`cwh050.mywikis.wiki`), the RadioReference wiki page "MOTOTRBO", and a
RadioReference forum thread on MOTOTRBO beacons seen only as a search summary. Motorola's System
Planner has the beacon settings (section "Setting Beacon Duration and Beacon Interval") and was
not read.

None of this involves decoding: the Capacity Plus signalling is not read, and nothing here
identifies a radio or a talkgroup. Whether what is heard *is* DMR at all could be confirmed by
the existing decode stage on such a recording; this study did not do so.

## 2. What a burst meets on the way to the solver

Nothing below is new; it is the existing chain, read with a burst in mind.

1. **A window is one second, and looks at a fifth of it.** `LiveSession` takes 24 FFT frames per
   window, spread evenly (`spread_frame_starts`). At the Locate tuning (2 MS/s, 16384-point FFT) a
   frame is 8.2 ms and frames are 41.5 ms apart: 20 % of the time is seen.
2. **The level is a mean; detection also asks a percentile.** `accumulate_segment_spectrum` keeps
   the mean power per bin over the frames (`average_db`, where `excess_snr_db` comes from) and the
   95th percentile across them (`percentile_db`, which the detector's shape checks use). With 24
   frames the 95th percentile is between the two strongest, so a burst seen by one frame is
   invisible to it.
3. **A drive bin is 150 m and 3–10 windows; its level is the median over the windows that heard
   the target** (`merge_recordings`). A *hold* is the same thing standing still, for 10–300 s.
4. **Not hearing an `intermittent` emitter is recorded and not used** (`absence_not_evidence`).
5. **Gain calibration** steps the receiver through a ladder of gains, half a second each, and
   prefers to judge by the target's SNR (`target_snr_plateau`). A bursty target is on for some
   steps and off for others, so the rule either sees no clear target and falls back to
   `noise_floor_knee` (what happened in the simulated drive: 4 s on in every 20 s), or compares
   steps that differ only by whether the transmitter was keyed. Neither gives a harmful gain — the
   knee depends on noise alone, and the plateau only ever picks among settings that did hear the
   target well — but the plateau is no longer measuring what it thinks it is. For an intermittent
   target the noise-floor rule is the right one to expect, and the page now says so.

A burst therefore does four separate things: it may not be **detected** in the window it falls
in; if it is, its **level** is diluted by the part of the window it did not fill; the receiver
has to **be there** when it happens; and a place where nothing was heard **stops meaning
anything**. Sections 3 and 4 measure them in that order.

## 3. Detection and level (`scripts/measure_burst_detection.py`)

The script synthesises a keyed carrier (flat-topped, 8 kHz wide, random phase) in white noise at
the Locate tuning, takes the same 24 frames a drive window takes, and runs them through the
unchanged `accumulate_segment_spectrum` and `observations_from_segments` under the band profile
the field app generates for a target. "On-level" is the level the chain would report for the same
transmitter if it never stopped; errors are against it. A carrier that never stops reads +1.3 to
+1.5 dB in this bench (the last row of each block), a constant that the solver's unknown transmit
power absorbs.

### 3.1 One burst in a one-second window

40 trials per cell. "Gated" is the prototype of section 3.3.

| on-level | burst | detected (today) | level error, median [p10, p90] | detected (gated) | gated error |
|---:|---:|---:|---|---:|---:|
| 10 dB | 8 / 15 / 30 ms | 0 / 0 / 0 % | – | 28 / 42 / 70 % | −2.1 / −0.5 / 0.0 |
| 10 dB | 60 ms | 7 % | −7.7 | 100 % | −0.1 |
| 10 dB | 100 ms | 25 % | −6.7 [−7.6, −6.0] | 100 % | +0.1 |
| 10 dB | 150 ms | 62 % | −5.6 [−6.6, −5.3] | 100 % | 0.0 |
| 10 dB | 250 ms | 100 % | −3.9 | 100 % | +0.2 |
| 10 dB | 500 ms | 100 % | −1.3 | 100 % | 0.0 |
| 10 dB | continuous | 100 % | +1.5 | 100 % | 0.0 |
| 20 dB | 8 / 15 / 30 ms | 0 / 3 / 0 % | – | 23 / 40 / 80 % | −1.7 / 0.0 / −0.2 |
| 20 dB | 60 ms | 55 % | −9.0 [−9.9, −8.7] | 100 % | −0.1 |
| 20 dB | 100 ms | 100 % | −8.2 [−9.6, −7.2] | 100 % | −0.2 |
| 20 dB | 150 ms | 100 % | −6.8 | 100 % | +0.1 |
| 20 dB | 250 ms | 100 % | −4.3 | 100 % | +0.1 |
| 20 dB | 500 ms | 100 % | −1.5 | 100 % | +0.1 |
| 20 dB | continuous | 100 % | +1.3 | 100 % | 0.0 |
| 30 dB | 8 / 15 / 30 ms | 0 / 0 / 5 % | – | 35 / 53 / 82 % | −1.1 / −1.4 / −0.1 |
| 30 dB | 60 ms | 70 % | −9.3 [−12.1, −8.9] | 100 % | +0.1 |
| 30 dB | 100 ms | 100 % | −8.8 | 100 % | +0.1 |
| 30 dB | 150 ms | 100 % | −6.5 | 100 % | 0.0 |
| 30 dB | 250 ms | 100 % | −4.5 | 100 % | 0.0 |
| 30 dB | 500 ms | 100 % | −1.5 | 100 % | 0.0 |
| 30 dB | continuous | 100 % | +1.3 | 100 % | 0.0 |

Two things to read from it:

- **The level is diluted by exactly the share of the window the burst filled.** Against the
  continuous reading, 500 ms reads 2.9 dB lower, 250 ms 5.8 dB, 150 ms 8.2 dB, 100 ms about
  10 dB: `10·log10(burst / window)`. A level 10 dB low is a transmitter that appears 1.9 times
  farther away at a path-loss exponent of 3.5, and it is detected to about half the range.
- **Under about 60 ms nothing is detected, and signal strength does not help**: 30 dB bursts of
  30 ms are found in 5 % of windows. This is item 2 of section 2, not sensitivity.

### 3.2 A drive bin and a hold on a burst train

On-level 20 dB, 30 trials per row, random phase of the train against the dwell. "In dwell" is the
chance that any part of a burst falls in the dwell, by arithmetic; "heard" is what the chain
detected. The gated prototype's error was within ±0.1 dB (median) in every row and is not
repeated.

| burst / period | duty | drive bin, 10 s: in dwell → heard | level error [p10, p90] | hold, 60 s: in dwell → heard | level error [p10, p90] |
|---|---:|---|---|---|---|
| 30 ms / 60 ms | 50 % | 100 → 100 % | −1.6 [−1.7, −1.4] | 100 → 100 % | −1.5 [−1.8, −1.3] |
| 100 ms / 1 s | 10 % | 100 → 100 % | −7.8 [−9.1, −7.3] | 100 → 100 % | −9.0 [−9.1, −7.4] |
| 100 ms / 10 s | 1 % | 100 → 100 % | −8.7 [−9.1, −7.5] | 100 → 100 % | −9.0 [−9.2, −7.5] |
| 0.5 s / 5 s | 10 % | 100 → 100 % | −1.9 [−4.9, −1.5] | 100 → 100 % | −3.0 [−4.9, −1.5] |
| 0.5 s / 30 s | 1.7 % | 35 → 30 % | −3.4 [−5.6, −1.3] | 100 → 100 % | −1.8 [−4.7, −1.4] |
| 1 s / 10 s | 10 % | 100 → 100 % | −1.9 [−3.3, −1.6] | 100 → 100 % | −1.8 [−3.2, −1.1] |
| 3 s / 30 s | 10 % | 43 → 23 % | +0.1 [−2.6, +0.4] | 100 → 100 % | +0.9 [+0.3, +1.2] |
| 3 s / 120 s | 2.5 % | 11 → 10 % | +1.3 [+0.6, +1.4] | 53 → 67 % | +0.7 [+0.1, +1.2] |
| 10 s / 60 s | 17 % | 33 → 30 % | +1.3 [−2.3, +1.4] | 100 → 100 % | +1.3 [+1.3, +1.4] |

- **Duty cycle is not the number that matters.** The first two rows of 10 % duty differ by 6 dB
  in level error, and 100 ms / 10 s (1 %) is heard as reliably as 30 ms / 60 ms (50 %). What
  matters is the burst length against the window (level) and the period against the dwell
  (being there).
- **The bin's median over the windows that heard it is the right reduction**: silent windows do
  not pull the level down. What is left is the dilution inside each window, which for a given
  transmitter is a roughly constant offset (absorbed like transmit power) with a spread of 1–2 dB
  — small beside 6 dB of shadowing.
- **A drive bin hears a burst only if one happens in its ten seconds.** With bursts 30 s apart
  that is a third of the bins; a 60 s hold hears all of them. 30 trials put about ±9 points on
  each percentage.
- This was run at one on-level. At 10 dB the 100 ms rows would be heard in a quarter of the
  windows that contain a burst (section 3.1), not all of them.

### 3.3 Prototype: a level taken while the transmitter is on ("gated")

Computed in the script and nowhere in the package. For each of the same 24 frames: the power of
the target's channel over the same frame's noise 30–90 kHz away. A frame is "on" when that ratio
passes 2 dB; the window's level is the median over the on-frames within 3 dB of the strongest. No
new samples are read, so the cost is one more reduction of spectra the drive already computes.

Result, in the tables above: **the level is right to within ±0.5 dB for every burst of 60 ms or
more, and every such burst is detected**, where today's chain misses up to 93 % of them at 10 dB.
Under 60 ms it detects 25–80 %, limited by the 20 % of time the frames cover, not by the gate.

### 3.4 Prototype: the channel's power over every sample ("envelope")

The Locate page knows the one frequency it is looking for, which makes a much cheaper and more
complete measurement possible than a wideband spectrum: mix the target to zero, sum blocks of 160
samples (a 12.5 kHz channel at 80 µs), average twelve of them into bins of about 1 ms, and do the
same 60 kHz away for the noise. A burst is two or more bins in a row 4 dB over the noise.
`--experiment envelope`, one burst somewhere in a second, 40 trials:

| on-level | 1 ms | 2 ms | 5 ms | 8 ms | 15 ms | 30 ms | 100 ms |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 6 dB: detected | 15 % | 88 % | 100 % | 100 % | 100 % | 100 % | 100 % |
| 6 dB: level error | −2.1 | +0.8 | 0.0 | +0.3 | +0.1 | +0.2 | +0.2 |
| 10 dB: detected | 45 % | 100 % | 100 % | 100 % | 100 % | 100 % | 100 % |
| 10 dB: level error | −1.6 | +0.2 | +0.3 | +0.1 | +0.1 | +0.1 | +0.1 |
| 20 dB: detected | 98 % | 100 % | 100 % | 100 % | 100 % | 100 % | 100 % |
| 20 dB: level error | −0.5 | +0.9 | +0.9 | +0.8 | +0.9 | +0.8 | +0.8 |

No false alarm in 40 noise-only seconds. Cost: **0.009 s of one core per second of IQ** in this
(x86) container, both channels together, reading every one of the 2,000,000 samples. A Raspberry
Pi has not been timed; an order of magnitude slower would still be a tenth of a core.

The +0.8 dB at 20 dB is the prototype's filter, not the idea: summing 160 samples is a filter
with high sidelobes, and a strong *continuous* carrier leaks into the noise channel that the
reference reading is divided by. A real implementation needs a proper channel filter; the point
here is that bursts down to 2 ms are within reach, and cheaply.

## 4. What it costs the region (`scripts/calibrate_burst_emitter.py`)

The script takes the simulated campaigns of `geo calibrate` (`geo.calibration`, unchanged), makes
of each what a bursty emitter would have left, and gives it to the unchanged `solve_site`:

- **intercept** — a stop in range hears the emitter only with this probability;
- **absence** — a stop that heard nothing is `ignored` (today's rule for `intermittent`),
  `admitted` (a non-detection, as for a continuous carrier), or `soft` (a prototype: a
  non-detection whose likelihood is `(1 − q) + q·Φ(...)` — "silent with probability 1 − q,
  otherwise too weak" — patched into the solver's censored term for the run only);
- **dilution** — levels read low by a random amount.

40 campaigns per row, the same campaigns in every row of a scenario, on the grid the Phase 8
tables use. Shadowing 6 dB; the drive scenarios have it correlated over 500 m and solved with the
500 m model.

### 4.1 How to read the tables

- **heard / silent** — stops per campaign that the solver was given as detections and as
  non-detections.
- **solved** — campaigns that produced a region at all; the rest ended `insufficient_evidence`.
- **90 % coverage** — how often the true position was inside the 90 % region. This is the honesty
  check of `geo calibrate`, with its verdict when it is not `consistent`.
- **mode error** — distance from the most probable cell to the transmitter. It is the number that
  can be compared between rows.
- **90 % area** and **closed** — the region's size, and how many campaigns ended `ok` rather than
  `unbounded_region`. **An area can only be compared between rows when the regions close.** A
  region that reaches the edge of the analysed grid is cut off by it, and the grid follows the
  stops the solver was given: drop the silent stops and the grid shrinks with them. So for the
  rows with no closed region the area is a lower bound that says more about the grid than about
  the treatment. `closed30` was added for this reason: its stops lie well inside and well outside
  the range, so a continuous carrier's region closes in almost half the campaigns.

### 4.2 Stationary stands

**`closed30`** — 30 stands scattered out to 10 km, 30 dB at 1 km, about nine in range:

| treatment | heard / silent stops | solved | 90 % coverage | mode error, median (p90) | 90 % area, median | closed |
|---|---:|---:|---|---:|---:|---:|
| continuous carrier (reference) | 8.6 / 21.4 | 40 / 40 | 92 % | 1.0 km (2.5) | 111 km² | 18 |
| detections only, every stand in range heard it | 8.6 / 0.0 | 40 / 40 | 90 % | 2.4 km (13.0) | 313 km² | 0 |
| detections only, 60 % of stands heard it | 5.2 / 0.0 | 34 / 40 | 88 % | 3.1 km (12.7) | 386 km² | 0 |
| detections only, 30 % of stands heard it | 2.7 / 0.0 | 21 / 40 | 95 % | 3.9 km (11.4) | 409 km² | 0 |
| absences admitted, 95 % heard | 8.2 / 21.8 | 40 / 40 | 92 % | 1.0 km (2.5) | 111 km² | 18 |
| absences admitted, 80 % heard | 6.9 / 23.1 | 40 / 40 | 98 % | 1.3 km (2.6) | 302 km² | 15 |
| absences admitted, 50 % heard | 4.2 / 25.8 | 36 / 40 | 89 % | 2.0 km (6.6) | 544 km² | 2 |
| soft absences, q = 0.95 | 8.2 / 21.8 | 40 / 40 | 95 % | 1.0 km (2.7) | 161 km² | 16 |
| soft absences, q = 0.8 | 6.9 / 23.1 | 40 / 40 | 100 % | 1.2 km (2.9) | 371 km² | 9 |
| soft absences, q = 0.5 | 4.2 / 25.8 | 36 / 40 | 97 % | 1.5 km (6.7) | 734 km² | 2 |
| soft absences, q = 0.3 | 2.7 / 27.3 | 27 / 40 | 96 % | 1.8 km (7.9) | 861 km² | 0 |
| soft, true 0.5 but told 0.8 | 4.2 / 25.8 | 36 / 40 | 92 % | 2.0 km (6.4) | 589 km² | 2 |
| soft, true 0.5 but told 0.3 | 4.2 / 25.8 | 36 / 40 | 94 % | 1.6 km (5.1) | 856 km² | 0 |
| detections only, levels −6 ± 3 dB | 3.7 / 0.0 | 26 / 40 | **73 %** overconfident | 7.8 km (12.9) | 359 km² | 0 |

**`random16`** — 16 stands scattered out to 5.6 km, 30 dB at 1 km:

| treatment | heard / silent stops | solved | 90 % coverage | mode error, median (p90) | 90 % area, median | closed |
|---|---:|---:|---|---:|---:|---:|
| continuous carrier (reference) | 10.7 / 5.3 | 40 / 40 | 98 % | 0.7 km (1.7) | 239 km² | 5 |
| detections only, every stand in range heard it | 10.7 / 0.0 | 40 / 40 | 95 % | 0.9 km (3.1) | 293 km² | 3 |
| detections only, 60 % of stands heard it | 6.4 / 0.0 | 40 / 40 | 92 % | 1.1 km (9.5) | 323 km² | 2 |
| detections only, 30 % of stands heard it | 3.4 / 0.0 | 25 / 40 | 88 % | 1.7 km (5.8) | 336 km² | 0 |
| absences admitted, 95 % heard | 10.2 / 5.8 | 40 / 40 | 100 % | 0.7 km (1.9) | 251 km² | 4 |
| absences admitted, 80 % heard | 8.8 / 7.2 | 40 / 40 | 98 % | 0.8 km (3.2) | 304 km² | 3 |
| absences admitted, 50 % heard | 5.4 / 10.6 | 40 / 40 | **78 %** overconfident | 2.0 km (7.9) | 370 km² | 3 |
| soft absences, q = 0.8 | 8.8 / 7.2 | 40 / 40 | 98 % | 1.0 km (2.6) | 379 km² | 2 |
| soft absences, q = 0.5 | 5.4 / 10.6 | 40 / 40 | 92 % | 1.6 km (6.9) | 492 km² | 1 |
| soft absences, q = 0.3 | 3.4 / 12.6 | 36 / 40 | 86 % | 2.2 km (6.4) | 544 km² | 0 |
| soft, true 0.5 but told 0.8 | 5.4 / 10.6 | 40 / 40 | 88 % | 1.6 km (5.2) | 406 km² | 3 |
| soft, true 0.5 but told 0.3 | 5.4 / 10.6 | 40 / 40 | 92 % | 1.5 km (7.3) | 479 km² | 1 |
| detections only, levels −6 ± 3 dB | 6.2 / 0.0 | 39 / 40 | 82 % | 1.8 km (12.6) | 338 km² | 0 |
| detections only, 60 % heard, levels −6 ± 3 dB | 3.7 / 0.0 | 32 / 40 | **75 %** overconfident | 3.6 km (10.7) | 342 km² | 0 |

**`ring12`** — 12 stands in a ring at about 4 km, 27 dB at 1 km:

| treatment | heard / silent stops | solved | 90 % coverage | mode error, median (p90) | 90 % area, median | closed |
|---|---:|---:|---|---:|---:|---:|
| continuous carrier (reference) | 5.9 / 6.1 | 40 / 40 | 92 % | 1.2 km (9.5) | 271 km² | 0 |
| detections only, every stand in range heard it | 5.9 / 0.0 | 40 / 40 | 98 % | 1.6 km (10.5) | 321 km² | 0 |
| detections only, 60 % of stands heard it | 3.6 / 0.0 | 31 / 40 | 97 % | 2.1 km (10.2) | 346 km² | 0 |
| detections only, 30 % of stands heard it | 2.0 / 0.0 | 11 / 40 | 91 % | 8.6 km (11.7) | 350 km² | 0 |
| absences admitted, 95 % heard | 5.7 / 6.3 | 40 / 40 | 95 % | 1.2 km (11.1) | 261 km² | 1 |
| absences admitted, 80 % heard | 5.1 / 6.9 | 40 / 40 | 90 % | 1.4 km (11.1) | 247 km² | 1 |
| absences admitted, 50 % heard | 3.1 / 8.9 | 33 / 40 | 82 % | 2.0 km (5.1) | 287 km² | 0 |
| soft absences, q = 0.8 | 5.1 / 6.9 | 40 / 40 | 95 % | 1.3 km (9.7) | 291 km² | 0 |
| soft absences, q = 0.5 | 3.1 / 8.9 | 33 / 40 | 94 % | 1.7 km (4.5) | 441 km² | 0 |
| soft absences, q = 0.3 | 2.0 / 9.9 | 28 / 40 | 100 % | 2.4 km (5.6) | 515 km² | 0 |
| soft, true 0.5 but told 0.8 | 3.1 / 8.9 | 33 / 40 | 88 % | 2.0 km (3.9) | 338 km² | 0 |
| soft, true 0.5 but told 0.3 | 3.1 / 8.9 | 33 / 40 | 97 % | 1.8 km (9.4) | 483 km² | 0 |
| detections only, levels −6 ± 3 dB | 2.6 / 0.0 | 20 / 40 | 90 % | 3.9 km (13.9) | 341 km² | 0 |
| detections only, 60 % heard, levels −6 ± 3 dB | 1.7 / 0.0 | 9 / 40 | 89 % (too few) | 3.1 km (9.6) | 349 km² | 0 |

### 4.3 Drives

**`drive40`** — 40 bins at 150 m, a third of a loop at 3 km from the scenario's centre;
**`loop60`** — 60 bins at 300 m, almost the whole loop. Both at 27 dB at 1 km. A drive at one
distance does not close the region for a continuous carrier either (Phase 8, section 4.4), and
the mode error is several kilometres whatever is done with the absences, so these two mostly show
that no treatment here makes a drive *worse*. `drive40` first, then `loop60`:

| treatment | heard / silent stops | solved | 90 % coverage | mode error, median (p90) | 90 % area, median | closed |
|---|---:|---:|---|---:|---:|---:|
| continuous carrier (reference) | 28.0 / 12.0 | 40 / 40 | 95 % | 3.7 km (9.2) | 288 km² | 0 |
| detections only, every stand in range heard it | 28.0 / 0.0 | 40 / 40 | 92 % | 4.1 km (10.0) | 292 km² | 0 |
| detections only, 60 % of stands heard it | 17.2 / 0.0 | 40 / 40 | 92 % | 4.1 km (11.8) | 294 km² | 0 |
| detections only, 30 % of stands heard it | 9.2 / 0.0 | 37 / 40 | 95 % | 3.4 km (9.2) | 297 km² | 0 |
| absences admitted, 80 % heard | 22.6 / 17.4 | 40 / 40 | 98 % | 4.3 km (8.6) | 321 km² | 0 |
| absences admitted, 50 % heard | 14.5 / 25.5 | 40 / 40 | 98 % | 3.3 km (8.0) | 339 km² | 0 |
| soft absences, q = 0.5 | 14.5 / 25.5 | 40 / 40 | 98 % | 3.7 km (9.0) | 355 km² | 0 |
| soft absences, q = 0.3 | 9.2 / 30.9 | 40 / 40 | 98 % | 3.5 km (8.2) | 368 km² | 0 |
| detections only, levels −6 ± 3 dB | 15.2 / 0.0 | 37 / 40 | 97 % | 4.6 km (11.0) | 302 km² | 0 |

| treatment | heard / silent stops | solved | 90 % coverage | mode error, median (p90) | 90 % area, median | closed |
|---|---:|---:|---|---:|---:|---:|
| continuous carrier (reference) | 44.1 / 15.9 | 40 / 40 | 98 % | 4.7 km (10.5) | 143 km² | 0 |
| detections only, every stand in range heard it | 44.1 / 0.0 | 40 / 40 | 98 % | 3.2 km (9.2) | 134 km² | 0 |
| detections only, 60 % of stands heard it | 26.3 / 0.0 | 40 / 40 | 85 % | 2.6 km (11.0) | 154 km² | 0 |
| detections only, 30 % of stands heard it | 13.9 / 0.0 | 40 / 40 | 90 % | 6.4 km (11.1) | 216 km² | 0 |
| absences admitted, 80 % heard | 35.4 / 24.6 | 40 / 40 | 100 % | 4.9 km (13.3) | 239 km² | 0 |
| absences admitted, 50 % heard | 22.1 / 37.9 | 40 / 40 | 98 % | 6.3 km (12.2) | 321 km² | 0 |
| soft absences, q = 0.5 | 22.1 / 37.9 | 40 / 40 | 100 % | 6.3 km (12.7) | 334 km² | 0 |
| soft absences, q = 0.3 | 13.9 / 46.0 | 40 / 40 | 100 % | 6.2 km (11.7) | 400 km² | 0 |
| detections only, levels −6 ± 3 dB | 24.9 / 0.0 | 40 / 40 | 88 % | 1.0 km (8.5) | 276 km² | 0 |

### 4.4 Findings

1. **Detections alone give an honest region.** In the fifteen "detections only" rows with
   undiluted levels the 90 % region held the transmitter in 85–98 % of campaigns, and none was
   judged overconfident. Today's rule for `intermittent` emitters is safe.
2. **What it gives up is the closing of the region.** In `closed30` the most probable cell moves
   from 1.0 km to 2.4 km from the transmitter and no campaign of forty closes, against eighteen
   for the continuous carrier — with exactly the same detections. Places where a transmitter is
   *not* heard are what bounds it on the far side.
3. **Missed bursts cost campaigns before they cost accuracy.** With 30 % of the stands in range
   hearing it, a third to three quarters of the stationary campaigns had too few detections to
   solve at all (`insufficient_evidence`), and in the rest the most probable cell was two to
   seven times farther off than for the reference. This is the cost of driving past instead of
   standing (section 3.2).
4. **Admitting absences as they are is right only when nearly every stand in range hears the
   emitter.** At 95 % the rows are indistinguishable from the continuous carrier. At 80 % they
   are still honest. At 50 % `random16` drops to 78 % coverage and is judged overconfident, and
   `ring12` to 82 %. A bursty emitter declared `continuous` and driven past is how one gets a
   region that excludes the transmitter.
5. **Absences weighed by the chance the emitter was on ("soft") recover most of what finding 2
   lost, when that chance is high.** In `closed30` with q = 0.95: 1.0 km and sixteen closed
   regions, against 2.4 km and none for detections only. With q = 0.8: 1.2 km and nine. With
   q = 0.5 the mode still improves (1.5 km against about 3 km for detections only at a similar
   hearing rate) but only two regions close, and with q = 0.3 none does. Coverage stayed at
   86–100 % in every soft row, including when the solver was told a q of 0.8 or 0.3 for a true
   0.5 (88–97 %). In `random16` and `ring12`, whose regions do not close anyway, the soft rows
   are within the noise of detections only, except that fewer campaigns end unsolved. **A stand
   long enough to be nearly sure of a burst is what makes an absence worth having**; a short one
   is worth little however it is weighed.
6. **Diluted levels are the one thing that damaged honesty with detections only.** With levels
   read 6 dB low and ±3 dB apart, fewer stops clear the threshold (`ring12` solves half its
   campaigns), and coverage fell to 73 % in `closed30`, and in `random16` to 82 %, or 75 % when
   40 % of the stands also missed the emitter. The 73 % and the 75 % were judged overconfident.
   More of the readings then sit
   just above the detection threshold, where they are selected for being high. The ±3 dB is
   pessimistic for fixed-length bursts (twice the widest spread of section 3.2) and plausible
   for speech. It is the case for stage B1.

## 5. How long to stand

For bursts of length `b` every `T` seconds, a stand of `D` seconds contains at least part of one
with probability `min(1, (D + b) / T)`; for bursts at random with a mean gap `T` it is
`1 − exp(−D / T)`. This is arithmetic, and section 3.2 agrees with it within its sampling noise.

| gap between bursts | drive bin (10 s) | hold 1 min | hold 3 min | hold 5 min |
|---|---:|---:|---:|---:|
| 10 s, regular | 100 % | 100 % | 100 % | 100 % |
| 30 s, regular | 33 % | 100 % | 100 % | 100 % |
| 2 min, regular | 8 % | 50 % | 100 % | 100 % |
| 10 min, regular | 2 % | 10 % | 30 % | 50 % |
| 2 min on average, irregular | 8 % | 39 % | 78 % | 92 % |
| 10 min on average, irregular | 2 % | 10 % | 26 % | 39 % |

A campaign needs the emitter *heard* at roughly ten places around it to do as well as the
"detections only" rows of section 4. Counting only stands within range, with three minutes of
driving between them: about 40 minutes for a transmitter that sends every half minute (ten stands
of one minute), about an hour and a quarter for one that sends every two minutes or so (three-minute
stands, four in five of which hear it), and three to four hours for one that sends every ten
minutes (five-minute stands, fewer than half of which hear it). Stands out of range cost the same
and hear nothing, so the real figure is larger by however much of the area is out of range. Much
past ten minutes a single moving receiver is the wrong tool; a receiver left in place for a day
at each of a few sites would be the right one, and the solver would not know the difference.

## 6. What can be done today, with no change

1. **Declare the target `intermittent`** on the home screen — unless it is keyed fast and
   regularly (the first row of section 1), in which case `continuous` is both correct and better.
2. **Stand, do not drive.** Use the hold, with a length of about the gap between bursts
   (1 / 3 / 5 minutes on the drive screen). A drive-by hears a burst only by luck, and a diluted
   one at that.
3. **Expect less range for sub-second bursts**: the level reads low by `10·log10(burst / 1 s)`,
   so a 100 ms burst is found to about half the distance of a carrier of the same power.
4. **Bursts under ~60 ms cannot be worked today.** Do not conclude from a silent drive that the
   transmitter is not there.
5. **One transmitter per frequency is still assumed.** A channel on which several stations take
   turns (a simplex push-to-talk channel) is several emitters, and without decoding the chain
   cannot tell their bursts apart; its levels would be a mixture and the region meaningless.
   Nothing in this study relaxes that.

## 7. Proposed stages

Each is additive (new fields with defaults that reproduce today's behaviour, no changed label,
table or command) and each has to show its effect with `scripts/measure_burst_detection.py` and
`geo calibrate` before it is accepted, as Phase 8 requires.

| stage | change | expected effect (from the prototypes) | risk |
|---|---|---|---|
| **B1** gated level — *built, as part of B2 (section 10)* | per window, beside `average_db`: the on-frames' level and the fraction of frames on, from spectra the drive already has. Used as the level of an `intermittent` target | bursts ≥ 60 ms measured within ±0.5 dB instead of 2–10 dB low; weak 60–150 ms bursts detected | low: one more reduction, no new samples |
| **B2** channel envelope — *built (section 10)* | for the Locate target only: the power envelope of its channel over every sample, giving on-time, burst length and period per window | bursts down to ~2 ms; the burst pattern itself becomes a measurement | medium: a new pass over the IQ on the Pi (0.009 s/s here, untimed there); needs a proper filter |
| **B3** absences that count in proportion | an optional per-measurement probability that the emitter transmitted during the dwell (`q`, default 1 = today's continuous behaviour; `intermittent` without it = today's ignored). Set from the dwell and the pattern B1/B2 observed | with stands long enough for q ≥ 0.8: mode error about halved and regions that close again (section 4.4, finding 5). Little below q = 0.5 | medium: touches the solver's likelihood, so `geo calibrate` decides. A q wrong by 0.3 either way kept coverage at 88–97 % here |
| **B4** the page — *partly built: the measured pattern and the time on the air are shown and spoken* | hold length suggested from the observed gap; "heard 4 s of 60" in the HUD | fewer wasted stands | low |
| **B5** an emitter on several frequencies — *built (section 11)* | an optional list of further frequencies for one declared emitter (a trunked site's repeaters); a measurement is "heard" when any of them is, at the strongest gated level. One frequency = today's behaviour | a site that hops between its repeaters is heard on every pass instead of once in minutes, so it can be declared `continuous` and its regions close (section 1.2) | medium: attribution and the level model change, so `geo calibrate` decides; frequencies wider apart than one capture are out of reach |

In general B1 is the first step: it is small, it is where the measured loss is largest for
bursts of 60 ms and more, and B3's `q` needs the on-fraction it produces. For sparse 30 ms
bursts B2 would come first, because it does what B1 does and also sees a single 30 ms burst,
which B1 does only most of the time and at a level that can read far too low. For the owner's
transmitter as it turned out to be (section 1.1: a fast train every few minutes) neither is
needed to detect it, and **B3 is the step that changes the result**.

Once the system was named as Capacity Plus (section 1.2) the order became: the side and the
beacon pattern from a recording, then B1 and B5, with B3 as the fallback.

## 8. What this study did not cover

- **Real signals.** No fading inside a burst, no ramp-up, no co-channel traffic, no impulsive
  noise (which a 2 dB or 4 dB gate would have to survive), no receiver AGC. A recording of a known
  bursty transmitter, taken with `capture`, would settle most of these at a desk.
- **Burst lengths that vary** from one transmission to the next (speech). The dilution spread
  would then be larger than the 1–2 dB measured for fixed-length bursts; section 4's diluted rows
  use twice the widest spread measured, as a stand-in.
- **A transmitter that moves**, or several on one frequency (section 6, item 5).
- **Frequency hopping.** One fixed frequency is the premise of Phase 8.
- **The Raspberry Pi's CPU** for the followed channel (section 10): about 6–10 ms per second of
  IQ on a desktop core, not timed on a Pi. The drive reports what it spent.
- **Anything but level.** Time of arrival needs several synchronised receivers; bearings are
  Stage 5 of the main design and would help a bursty emitter exactly as much as a continuous one,
  per burst heard.

## 9. Reproducing

    python scripts/measure_burst_detection.py --experiment window
    python scripts/measure_burst_detection.py --experiment dwell --levels 20 --trials 30 --seed 2 \
        --trains 0.03/0.06,0.1/1,0.1/10,0.5/5
    python scripts/measure_burst_detection.py --experiment dwell --levels 20 --trials 30 --seed 3 \
        --trains 0.5/30,1/10,3/30,3/120,10/60
    python scripts/measure_burst_detection.py --experiment envelope --levels 6,10,20
    # section 1.1, once with --levels 10 and once with --levels 20:
    python scripts/measure_burst_detection.py --experiment dwell --levels 20 --trials 20 --seed 5 \
        --trains 0.03/0.06,0.03/0.12,0.03/0.25,0.03/0.5,0.03/1,0.03/5
    python scripts/measure_burst_detection.py --experiment envelope --levels 3,6,10,20 \
        --envelope-bursts-ms 30 --trials 100 --seed 7
    # section 1.2 (beacons), once with --levels 10 and once with --levels 20 (default seed):
    python scripts/measure_burst_detection.py --experiment dwell --levels 20 --trials 20 \
        --trains 0.06/1.92,0.12/1.92,0.24/1.92,0.48/1.92
    python scripts/calibrate_burst_emitter.py --scenario closed30
    # section 10: the built measurement against the detector, and a recording's pattern
    python scripts/measure_burst_detection.py --experiment follow --levels 10,20 --trials 8 \
        --seed 9 --trains 1/1,0.03/0.06,0.03/1.92,0.06/1.92,0.12/1.92,0.48/1.92
    dmr-surveyor geo emitter burst-profile capture.wav --frequency-mhz 469.350 --scan
    # section 11: a site of four frequencies, as one emitter and as one of its frequencies
    python scripts/calibrate_burst_emitter.py --scenario closed30 --variants \
        baseline,one_of_four,site_ignored,site_ignored_2db,site_ignored_4db,site_admitted,site_admitted_2db,site_admitted_4db,site_three_of_four_ignored,site_three_of_four_admitted
    python scripts/measure_burst_detection.py --experiment follow --levels 1,2,3 --trials 20 \
        --seed 5 --trains 0.03/1.92
    python scripts/dev_locate_sim.py --speedup 2 --burst-on 0.12 --burst-period 1.92 \
        --site-mhz 469.3625,469.5 --rest-seconds 30
    python scripts/dev_locate_sim.py --burst-on 4 --burst-period 20    # the page, on a bursty target

The window and envelope tables use the default seed; `calibrate_burst_emitter.py` uses seed 11 and
40 trials unless told otherwise.


## 10. Built: a channel followed for its bursts (2026-12-07)

The owner said the reception is of the site's downlink, that nothing else about the system is
known yet, and asked for enough to start without that knowledge. What stood in the way of
starting was not the estimator but the measurement: with an unknown pattern nobody can say
whether a burst is long enough to be detected, or how far below its true level it reads. So the
measurement was made independent of the pattern, and the pattern became something the system
reports. Stages B1 and B2 of section 7 were built as one thing.

### 10.1 What it is

`dmr_iq_surveyor/survey/burst.py`. For one declared channel, over **every sample** of a window:

1. the channel's power in bins of about a millisecond (a Hann-weighted filter two channel widths
   of samples long, taken every half block: one matrix product per half, no oscillator the length
   of the window);
2. the noise, as the quietest of the channel's own median and those of four reference channels
   5–11 channel widths away, so neither a neighbour's carrier nor the target itself is taken for
   noise;
3. the on-stretches: three or more bins in a row 4 dB over the noise, not counting bins in which
   the reference channels rose too (an impulse across the band is not the channel being keyed);
4. the **level while on**, from the bins inside the stretches, read from three filters half a
   channel apart added together, which are flat across the channel, and stated over the width
   the detector integrates so that it means what `excess_snr_db` means;
5. the **pattern**: burst length, the spacing of bursts inside a transmission, the length of
   transmissions and the interval between them (bursts less than half a second apart are one
   transmission), and the share of the time on the air.

Nothing is declared but the frequency and the channel width. Nothing is decoded.

### 10.2 Where it is used

- **A Locate drive on a target declared `intermittent`** follows the target's channel in every
  window it analyses (`LiveSettings.burst_frequency_hz`, set by the field service). Each bin and
  hold stores the result in its run's `settings_json["burst"]`. No table or column changed; a run
  without the key is read as before.
- **The emitter's measurement** (`geo.emitters.build_emitter_run_measurements`) is *heard* when
  the followed channel was on, whether or not the averaged spectrum found anything, and its
  level is the level while on. Flags: `level_while_on`, `heard_by_envelope_only`,
  `level_window_average` (the rare bin the spectrum found and the envelope did not). Read only
  for an emitter declared intermittent; a continuous emitter is measured exactly as it was.
- **The page** shows the measured pattern under the meter and says after a hold how long the
  target was on the air (`docs/phase8-field-app-locate.md`, section 11).
- **A recording**: `dmr-surveyor geo emitter burst-profile RECORDING --frequency-mhz F [--scan]`
  reports the same pattern file-in, artifact-out, through the memmap one window at a time. With
  `--scan` it asks the question of every half-channel step the capture measures reliably and
  lists the channels that were on at all — which is how a site's other frequencies can be found
  without being told them. A 30 s, 2 MS/s recording with 250 channels scanned took 3 s here.

### 10.3 Measured

`scripts/measure_burst_detection.py --experiment follow`: whole one-second windows of a keyed
carrier, the same samples through the detector and through the followed channel. 8 trials per
drive bin (10 windows), 4 per hold (60 windows). "Heard" is drive bin / hold; the level error is
against the true level while on.

| the transmitter | on-level | detector: heard | detector: level error | followed: heard | followed: level error | measured burst | measured interval |
|---|---:|---:|---:|---:|---:|---:|---:|
| continuous | 10 dB | 100 / 100 % | +1.5 dB | 100 / 100 % | 0.0 dB | – | – |
| continuous | 20 dB | 100 / 100 % | +1.3 dB | 100 / 100 % | 0.0 dB | – | – |
| 30 ms on / 30 ms off | 10 dB | 100 / 100 % | −1.2 dB | 100 / 100 % | 0.0 dB | 30.7 ms | – |
| 30 ms on / 30 ms off | 20 dB | 100 / 100 % | −1.5 dB | 100 / 100 % | 0.0 dB | 30.7 ms | – |
| 30 ms every 1.92 s | 10 dB | 0 / 0 % | – | 100 / 100 % | +0.1 dB | 30.7 ms | 1.92 s |
| 30 ms every 1.92 s | 20 dB | 0 / 0 % | – | 100 / 100 % | 0.0 dB | 30.7 ms | 1.92 s |
| 60 ms every 1.92 s | 10 dB | 38 / 100 % | −7.8 dB | 100 / 100 % | 0.0 dB | 60.5 ms | 1.92 s |
| 60 ms every 1.92 s | 20 dB | 100 / 100 % | −9.4 dB | 100 / 100 % | 0.0 dB | 60.6 ms | 1.92 s |
| 120 ms every 1.92 s | 10 dB | 88 / 100 % | −6.8 dB | 100 / 100 % | 0.0 dB | 121 ms | 1.92 s |
| 120 ms every 1.92 s | 20 dB | 100 / 100 % | −7.6 dB | 100 / 100 % | 0.0 dB | 121 ms | 1.92 s |
| 480 ms every 1.92 s | 10 dB | 100 / 100 % | −1.7 to −2.1 dB | 100 / 100 % | 0.0 dB | 481 ms | 1.92 s |
| 480 ms every 1.92 s | 20 dB | 100 / 100 % | −2.0 to −2.8 dB | 100 / 100 % | 0.0 dB | 481 ms | 1.92 s |

No on-stretch was found in 600 seconds of noise alone. The followed channel cost 6–10 ms per
second of IQ on a desktop core.

What the table says:

- **The level no longer depends on the pattern.** The detector's reading of one and the same
  transmitter spans 11 dB over these rows (+1.5 to −9.4); the followed channel's spans 0.1 dB.
  A campaign that catches a beacon in one place and a call in another now holds one scale.
- **Bursts the detector cannot see are heard**: every 30 ms beacon, in a drive bin as well as in
  a hold, at 10 dB as at 20.
- **The pattern comes out right** without being given: burst length within a millisecond, the
  interval to the hundredth of a second.
- The followed channel's spread here (a few hundredths of a dB) is the arithmetic's, not a
  radio channel's: the synthetic carrier has the same power in every burst. Separately checked:
  the level is within ±0.1 dB from 6 to 40 dB on-level and for signals 3 to 11 kHz wide, and
  about +0.3 dB at 3 dB, where the weakest moments of the signal fall under the gate.

The detector's "+1.3 to +1.5 dB" on a continuous carrier is not new and not an error of this
work: its noise floor estimate sits about 1.3 dB under the mean noise, so every level it has
ever reported carries that offset, and a constant offset is absorbed by the unknown transmit
power. It does mean that **followed levels read about 1.3 dB under the detector's** for the
same carrier, so bins from before and after should not share a campaign: start a new one.

### 10.4 What this is enough for, and what it is not

Enough to start on the owner's system with nothing known but one downlink frequency:

1. Declare the frequency as a target, **intermittent**, and drive. While the site is active on
   that frequency its beacons are heard in ordinary drive bins, at their true level. The page
   shows what the bursts look like.
2. When the page stops hearing it for minutes, the site has probably moved to another of its
   frequencies (section 1.2). Stand with a hold of 3–5 minutes at the places that matter.
3. Record a few minutes standing still (`capture`), and run `burst-profile --scan` on it: the
   other channels that carry the same kind of bursts are the site's other frequencies, and the
   pattern tells the beacon length and interval that section 1.2 could not find in any source.

Not solved by this, in the order it will be felt:

- **The site is on one of several frequencies at a time, and Locate follows one.** Hearing the
  site on every pass needs its frequencies as one emitter (stage B5). The scan above is how to
  learn them. *Built since: section 11.*
- **Silences still do not count** for an intermittent target, so regions stay open (stage B3).
  With B5 the site can be declared continuous instead and B3 is not needed (section 11.3).
- **Moving and weak.** While driving, a signal within a few dB of the gate fades under it for
  part of the time, and the level over what remains reads high; by the arithmetic of Rayleigh
  fading about +1 dB at 10 dB and +2 dB at 6 dB, not measured here. Standing still it does not
  arise. Levels near the edge of range are therefore better taken in a hold.
- **A neighbour 12.5 kHz away** is attenuated by only about 8 dB in the level filters (the
  detector's own window lets in as much). One transmitter per frequency, and none on the
  adjacent channel bursting on its own schedule, is still the assumption.
- **The Pi.** The cost is small on a desktop and unmeasured on the target hardware.
- **Real signals.** Everything in 10.3 is synthetic. The first real recording put through
  `burst-profile` is the test that counts.

## 11. Built: one emitter on several frequencies (2026-12-07)

Stage B5. The owner asked for it after section 10: the site's downlink is heard, but on one of
several frequencies at a time, and a target was one frequency.

### 11.1 What it is

An emitter may now carry **further frequencies** beside its own. It is still one emitter with
one key, one campaign and one region: one transmitting *place* whose transmitters take turns.

- **Declared**, never found for the operator: `geo emitter frequencies KEY --also-mhz F ...`
  from the command line, "תדרים נוספים של אותו אתר" in the target's settings on the Locate
  page, `further_frequencies_mhz` on `POST /api/locate/target`. Stored in a new table,
  `emitter_frequencies`; an emitter with no row there is what every emitter was. At most 12.
  The way to learn a site's frequencies without being told them is `burst-profile --scan` on a
  recording (section 10.2). Discovery before reference holds: the detector is given a window to
  look at and thresholds, never the list.
- **Measured** (`geo.emitters.build_emitter_run_measurements`): each frequency is read as a
  single-frequency emitter's is, from the averaged spectrum and, where the run followed it, from
  its envelope. The emitter is *heard* when any of them is. The measurement says which
  (`heard_frequencies_json`, new column; flags `heard_on_further_frequency`,
  `heard_on_several_frequencies`; the words in `attribution_detail`).
- **Its level** when heard on more than one frequency in the same dwell: the levels read while
  on are pooled, each weighted by the time it was read over. Section 7 said "the strongest";
  that was changed before it was built. The largest of several noisy readings reads high, and by
  more the more frequencies happened to be heard: for readings that scatter by 2 dB, about
  +1.1 dB for two and +1.7 dB for three (the expected maximum of independent normal readings;
  arithmetic, not a measurement). A pooled level has no such bias. Window averages are used only when no
  envelope heard anything, and then the strongest of them, since an average over silences reads
  low and the highest is the least wrong.
- **A silence** of an emitter declared continuous counts only if *every* one of its frequencies
  lay inside the run's measured passband. Otherwise the site may have been on the one that was
  not looked at, and the row is `not_covered`, with the count in its reason.
- **Followed live**: a Locate drive follows every frequency of such a target sample by sample,
  whether the target is declared intermittent or continuous, because each frequency of a site
  is bursty on its own whatever the site is as a whole. A run carries all of them under
  `settings_json["bursts"]`, the target's own also under `"burst"` as before. Reference channels
  for the noise keep a channel and a half clear of the site's other frequencies, which sit on
  the same raster a few channels away.
- **One capture**: the receiver is tuned to the middle of the frequencies, moved by the fewest
  6.25 kHz steps that keep each of them 62.5 kHz clear of the DC spike. The generated band
  profile covers from 250 kHz under the lowest to 250 kHz over the highest. At 2 MS/s that
  reaches frequencies up to **1.1 MHz apart**; a wider site is refused with that number, and
  needs a higher sample rate or the outermost frequencies left out.
- **Pinned to the campaign**, like tuning and bandwidth: the set can change only while the
  campaign holds no runs. A measurement that listened on fewer frequencies does not say the
  same thing as one that listened on all of them. After that: "התחל מחדש".
- **Residuals per frequency** in the solve's diagnostics (`by_frequency`), and a warning when
  frequencies with three detections or more disagree by 3 dB or more in their median residual.
  Reported, not corrected: with a handful of measurements per frequency a fitted offset would
  mostly be shadowing.

Nothing existing changed: no table or column was altered, a single-frequency emitter takes the
same path with one entry and gives the same rows, and no command lost or changed an argument.

### 11.2 Tried

`scripts/dev_locate_sim.py --burst-on 0.12 --burst-period 1.92 --site-mhz 469.3625,469.5
--rest-seconds 30`: a site that beacons on one of three frequencies and moves to the next every
30 s. Declared on its three frequencies, the target was heard in **13 of 14** places along the
drive, each time on whichever frequency the site was on (the page says "נשמע ב-469.3625"), and
in a hold on all three. On the first frequency alone the same site is on the air a third of
the time.

Following costs about 8–20 ms per channel per second of IQ on a desktop core, in proportion to
the number of frequencies: 4 frequencies about 30–80 ms, 8 about 160 ms on a loaded machine.
The Pi is not timed. `stats.burst_seconds_spent / stats.burst_windows` says what a drive spent;
if it approaches a second the stream falls behind, and a site of many frequencies is where that
would show first.

### 11.3 Measured: what it gains, and what repeaters that differ cost

`scripts/calibrate_burst_emitter.py --scenario closed30` (30 stops inside and outside the range,
the only layout here whose regions close), 40 campaigns per row, each row from the same seed.
A site of four frequencies, on each a quarter of the time. "Spread" is the standard deviation
of the four transmitters' fixed level offsets.

| how the site is declared | campaigns that gave a region | of them closed | places heard | mode error, median (p90) | truth inside the 90 % region |
|---|---:|---:|---:|---:|---:|
| a continuous carrier, for reference | 40 / 40 | 18 | 8.6 | 1.0 km (2.5) | 93 % |
| **one** of its four frequencies, intermittent (before this section) | 15 / 40 | 0 | 2.4 | 3.0 km (10.9) | 93 % |
| all four as one emitter, intermittent | 40 / 40 | 0 | 8.6 | 2.4 km (13.0) | 90 % |
| ... transmitters 2 dB apart | 39 / 40 | 0 | 7.7 | 3.1 km (12.1) | 87 % |
| ... transmitters 4 dB apart | 39 / 40 | 0 | 7.2 | 3.3 km (11.5) | 85 % |
| all four as one emitter, **continuous** | 40 / 40 | 18 | 8.6 | 1.0 km (2.5) | 93 % |
| ... transmitters 2 dB apart | 40 / 40 | 18 | 7.7 | 1.0 km (2.8) | 95 % |
| ... transmitters 4 dB apart | 40 / 40 | 18 | 7.2 | 1.2 km (2.8) | 93 % |
| three of the four declared, intermittent | 37 / 40 | 0 | 5.8 | 2.7 km (17.0) | 81 % |
| three of the four declared, continuous | 40 / 40 | 12 | 5.8 | 1.3 km (3.3) | 93 % |

What it says:

- **Followed on one frequency of four, most campaigns give nothing.** 25 of 40 ended
  `insufficient_evidence`: 2.4 places heard out of 30. As one emitter every campaign gives a
  region.
- **Declared continuous, the site is as good as a continuous carrier**: the same mode error,
  the same closed regions. That is the gain section 1.2 expected, and it needs the site to be on
  the air on *some* declared frequency whenever the receiver is in range.
- **Transmitters that differ by 2–4 dB cost little where silences count** (1.0 → 1.2 km, coverage
  held) and more where they do not: detections alone, already the weakest evidence, fell to
  85–87 % coverage against the 90 % they claim. Another reason to declare a complete site
  continuous.
- **A frequency left out is tolerated here**: three of four declared, continuous, kept coverage at
  93 % with a larger region and fewer closed. A quarter of the in-range silences were false
  and the estimator absorbed them. That agrees with section 4.4 (false silences up to about one
  in five cost little); it would not hold with half the frequencies missing.
- A drive along one arc (`drive40`) does not tell the rows apart: 2.5–4.2 km for every one of
  them, the continuous carrier included, and no region closed. What limits that layout is its
  geometry. What does change there is how many bins hear the site: 7.8 of 40 on one frequency,
  28 as one emitter.

**A silence of a followed run claims no more than it should.** A non-detection is entered as "the
level here was under 1.8 dB" (the detector's gate on the excess scale). For that to be true of a
site heard only by its envelopes, the envelope has to hear a beacon at that level. It does:
30 ms every 1.92 s at on-levels of 1, 2 and 3 dB was heard in 20 of 20 drive bins and 20 of 20
holds, reading +0.7, +0.3 and +0.2 dB high (`--experiment follow`, standing still, no fading).

### 11.4 How to use it, and what is still open

1. Find the site's frequencies: a few minutes of IQ standing where the first frequency is
   heard, then `burst-profile --scan`. Channels with the same kind of bursts, taking turns, are
   the site's.
2. Enter them in the target's settings before the first measurement of a campaign (or start
   the campaign over). Keep **intermittent** at first.
3. When the page hears the site in nearly every place within range, the list is complete
   enough and the site is on the air all the time: declare it **continuous** and start the
   campaign over. That is what closes the region.

Still open:

- **Whether this site beacons all the time** is taken from public descriptions of Capacity Plus
  (section 1.2, weak). The first drive with the frequencies declared answers it: a site that
  does is heard in every bin near it.
- **Frequencies more than 1.1 MHz apart** do not fit one capture at 2 MS/s.
- **The Pi's CPU** with several followed channels (11.2).
- **Per-frequency level offsets** are reported, not fitted (11.1).
- **Fading while moving** is in none of these numbers: section 10.4 applies to each frequency.
- **Real signals.** As in section 10, everything here is synthetic.
