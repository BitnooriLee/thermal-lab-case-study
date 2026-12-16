# thermolab: automated thermal-conductivity measurement on a simulated instrument

[![CI](https://github.com/BitnooriLee/thermal-lab-case-study/actions/workflows/ci.yml/badge.svg)](https://github.com/BitnooriLee/thermal-lab-case-study/actions/workflows/ci.yml)

A runnable demo of measurement-orchestration software. With no operator input it finds usable
heating settings for an unknown sample, waits until the sample is back at rest between
measurements, runs a precision series, chooses the analysis window from the fit residuals, and
reports thermal conductivity with a repeatability estimate. The instrument is simulated from
textbook physics, so every answer can be scored against the true value. It runs on a laptop with
no hardware.

**What this demo is.** It was written from scratch from a concept-level spec and public physics
papers. It contains no product code, data, constants or file formats. Every number in it is a demo choice, documented below.

## Quick start

Python 3.12.

```bash
cd demo
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
python -m thermolab demo                 # one command: starts the service, measures 3 samples end to end
```

The `demo` command starts the API and web page on a free local port, prints the URL, then runs
the full pipeline (Phase 1 search, equilibration, Phase 2 series, result) for acrylic, glass and
brass. Simulated time is compressed 2000×, so the whole thing takes about 15 s on a laptop.
Add `--keep` to leave the service running and open the page.

Other commands:

```bash
python -m thermolab serve                    # API + web page on http://127.0.0.1:8000
python -m thermolab run --preset steel       # start a run on a running service and follow it in the terminal
python -m thermolab follow <run_id>          # follow an existing run (reconnects on drops)
python -m thermolab benchmark --out docs     # scoring benchmark (table + plot below)
```

![Transients of one run and the residuals of the last precision iteration with the chosen window](docs/run-example.png)

*One acrylic run (`python scripts/plot_run.py pmma`). Left: Phase 1 scouts (grey) and the five
precision transients (blue). Right: fit residuals of the last iteration. The shaded band is the
consensus analysis window. The first points bend away (sensor heat capacity and contact film),
so the window starts after them.*

## Architecture

```
 browser (index.html)          CLI (python -m thermolab)
        │  REST: start / stop / state / events?after=N / run file / re-analysis
        │  WebSocket /ws/runs/{id}?after=N  (live events, keepalive pings)
        ▼
 ┌──────────────── FastAPI service (asyncio) ────────────────┐
 │ RunManager ── one instrument lock, one asyncio task / run  │
 │   │                                                        │
 │   ▼                                                        │
 │ Pipeline controller (phases)  ──► analysis (pure functions)│
 │   │  asyncio.to_thread             fit · residual checks   │
 │   ▼                                window search · rules   │
 │ InstrumentDriver (Protocol)        statistics              │
 │   └─ SimulatedDriver ─► SimulatedSample (physics + clock)  │
 │   │                                                        │
 │   └─ events ─► EventBus: seq number → SQLite + run folder  │
 │                         → fan-out to WebSocket queues      │
 └────────────────────────────────────────────────────────────┘
```

| Module | Role |
|---|---|
| `thermolab/analysis/` | Pure functions, no I/O, type-checked with `mypy --strict`. `dfunction.py` (D(τ)), `window.py` (fit + window search), `residuals.py` (4 checks), `search.py` (Phase 1 rules), `stats.py` (consensus, repeatability), `validate.py` (acquisition checks), `series.py` (shared by live runs and re-analysis). |
| `thermolab/driver.py` | `InstrumentDriver` Protocol: connect, close, read resting resistance, set power, acquire one transient, heating off, idle. `driver_session()` turns heating off and closes on every exit. |
| `thermolab/simulator.py`, `sim_driver.py` | The simulated sample and the one driver implementation. |
| `thermolab/pipeline/controller.py` | One asyncio task per run: baseline → Phase 1 → equilibration + Phase 2 → consensus. |
| `thermolab/service/` | FastAPI app, run manager, event bus, SQLite storage, run-file format. |
| `thermolab/static/index.html` | The web UI: one HTML file, vanilla JS, canvas charts, no build step. |
| `thermolab/settings.py` | Every tunable number, each with a one-line reason. |

**Concurrency.** Driver calls block, as real instrument libraries do, so they run in a worker
thread. The event loop stays free for HTTP, WebSocket clients and health checks. Samples cross from
the worker thread to the loop through `loop.call_soon_threadsafe` into an `asyncio.Queue`, and a
forwarder task publishes them in order. Only one run can use the instrument at a time: a second
start gets `409`, and `/api/health` reports `busy` without touching the driver. Stop sets a
`threading.Event`, and the worker checks it between samples. On a Stop it turns heating off and
returns, because cancelling an asyncio task cannot stop a thread. Cancelling the task is only a
fallback, after a 10 s grace period.

**Safety.** Heating is turned off on every exit path. That covers normal end, Stop, a safety error,
a driver error, an unusable acquisition and process shutdown. The off call sits in the acquisition's
`finally`, in the worker's `finally`, in the run's `finally`, in `driver_session` and in the FastAPI
lifespan shutdown. `heater_off()` never raises. Errors are typed (`errors.py`): each has a code, a
category (connection, safety, measurement, analysis) and a recommended action, and the UI shows the
action.

## The simulated instrument (physics)

The demo simulates a transient plane source (TPS) measurement. A flat sensor, a double spiral that
acts as both heater and resistance thermometer, sits between two halves of the sample. A constant
power step is applied, and the sensor's mean temperature rise is recorded over time. The model
follows Gustafsson (1991). For a sensor of `m` concentric ring sources with outer radius `a`:

    ΔT(τ) = P / (π^{3/2} a λ) · D(τ),      τ = √(κ t) / a

    D(τ) = [m(m+1)]⁻² ∫₀^τ dσ/σ² Σₗ l Σₖ k · exp(−(l²+k²)/(4σ²m²)) · I₀(lk/(2σ²m²))

`λ` is the conductivity, `κ` the diffusivity, and `I₀` the modified Bessel function (`scipy.special.i0e`
in scaled form). Check: with many rings, D(∞) → 4/(3√π) ≈ 0.752, the mean rise of a uniformly
heated disk. A unit test covers this.

Demo modelling choices (each can be switched off, defaults in `SimulatorDefaults`):

| Effect | Model | Why it matters |
|---|---|---|
| Ring width | Each ring has a Gaussian cross-section (0.1 mm), i.e. σ² → σ² + ε² in the kernel. | Ideal zero-width rings make D diverge logarithmically at τ → 0. At τ ≫ ε the change is a constant offset in D, which the fit's intercept absorbs. |
| Finite sample | Slab faces held at bath temperature 15 mm above and below the sensor. Method of images: alternating Gaussians, summed as a Jacobi theta function (with its dual form for large τ). | Late-time bend once the heat front reaches the faces. Also lets residual heat leave, so equilibration ends. |
| Residual heat | Every heating pulse since the start is superposed (on-step minus off-step). | Heat from earlier transients biases later ones unless the pipeline waits. |
| Contact film | Offset `P·R_c` (R_c = 0.05 K/W) that settles with a 5 ms time constant. | Early-time bend; the constant part goes into the intercept. |
| Sensor heat capacity | First-order lag with time constant `C / (8 λ a)` (C = 0.5 mJ/K, 8λa = conductance of a disk). | Early-time bend. Important for foam (see Results). |
| Noise, drift | Gaussian noise per reading (default 2 mK), linear bath drift. | Window statistics; equilibration timeouts. |
| Thermometer | `R = R0 (1 + β ΔT)`, R0 = 5 Ω, β = 4.5·10⁻³ /K. | Equilibration is judged on the resting resistance. |
| Faults | Dropped samples, late samples, truncated acquisition, stalled acquisition, lost connection. Injected by probability or on chosen acquisition numbers. | Robustness tests. |

**Presets** (rounded handbook-type values, demo choices; edit `presets.py`):

| key | sample | λ (W/(m·K)) | ρc (J/(m³·K)) |
|---|---|---|---|
| foam | polyurethane foam | 0.035 | 30 × 1400 |
| pmma | acrylic | 0.19 | 1190 × 1466 |
| glass | borosilicate glass | 1.14 | 2230 × 750 |
| steel | stainless steel 304 | 16.2 | 8000 × 500 |
| brass | brass | 110 | 8530 × 380 |

This spans about 3.5 decades of conductivity. The true λ is stored with every simulated run.

## Algorithms in plain words

**1. Settings search (Phase 1).** Start from a deliberately low seed (5 mW for 20 s), low enough that
the most insulating sample stays under the rise ceiling. Run a scout transient and fit it.
- If the total rise is outside the band (1.2–3.5 K, target 2 K), scale the power by target ÷
  measured, because the rise is linear in power. One step may change power by at most 10×. If the
  rise is below the noise floor (the larger of 50 mK and 20 noise σ), the ratio would only be
  noise, so step up by a fixed 4×.
- After 3 power-only misses, also lengthen the time by 2×, but never past the time at which the
  probing depth 2√(κt) reaches the sample faces. Without a diffusivity estimate that time is
  unknown, so the time is kept.
- Before each retry, wait for the sample to cool. The wait grows 1.5× per retry, from 30 s up to a
  10 min cap.
- Once the rise is in band, choose the heating time from the scout's diffusivity: aim at τ_end = 1,
  stay inside the sample, and clamp to the driver limits.
- Changes to the time are asymmetric. A scout is shortened only on a clear overshoot (more than
  2× the computed time). A short scout is lengthened at most 4× per step. When the time changes,
  the power is rescaled with the scout's own fit (ΔT = c₀ + c₁·D(τ), both terms scale with power).
  A rescale whose predicted rise is above the band is refused.
- If no window is inside the physics band, the heat front has already hit the faces, so the time
  is shortened 4×. This happens with brass at the 20 s seed. A flat tail there fits "well" but
  carries no slope information.
- Any proposed power above the 20 W ceiling stops the run with a safety error and a suggested
  action. It is not clamped, because there is no measured result at that power.

**2. Equilibration.** The resting resistance is recorded before the first transient. Before every
precision transient the pipeline polls it every 20 s (simulated), each poll averaging 16
non-heating readings. It proceeds once the relative deviation from the baseline is within 2·10⁻⁵
(about 4 mK). After a 2 h timeout it proceeds anyway and attaches a warning. Every poll emits a
progress event with the remaining time and the current deviation. A test shows the point of this:
with a 30 s fixed wait, acrylic's λ climbs about 1.3% per iteration from residual heat; with
equilibration the trend stays below 0.03% per iteration.

**3. Precision series (Phase 2).** The power is clamped to the ceiling on entry. That is acceptable
here because Phase 1 has a measured result. Then N transients run (default 5), each after
equilibration. After every transient the data is checked for wrong point count, late samples,
stall, no rise or inverted rise. An unusable transient means: heating off, reconnect, settle,
retry (up to 2 retries); if it still fails, the iteration is dropped. If none is left, the run
fails with a clear error. Saved batches always have the same point count.

**4. Window selection from residuals (per transient).** For a trial diffusivity κ, x = D(τ(t, κ))
turns the rise into a straight line. The usual iterative fit picks the κ that minimises the
residual sum of squares. Here κ is scanned on a log grid (161 points from 10⁻⁸ to 10⁻³ m²/s),
and prefix sums give every window's least-squares fit in O(1). A parabola in log κ then refines
the minimum.

Candidate windows start at or after point 3 and are at least 40 points long (30 points and 20%
of N). Starts and ends are scanned on a 3-point grid: 1431 windows for 200 points, about 0.08 s
per transient on a laptop. Each window gets four checks on its residuals. Each check gives a
z-score and fails beyond |z| = 3:
- **runs test** about the median (Wald–Wolfowitz): too few or too many sign runs;
- **Durbin–Watson** statistic, z = (DW − 2)/(2/√n): autocorrelation;
- **heteroscedasticity**: Spearman correlation of |residual| with the fitted value;
- **curvature**: correlation of the residuals with (x − x̄)². Linear correlation with x is exactly
  zero for least-squares residuals, so the centred square is used.

Windows are ranked as follows:
1. Fewer failed checks first ("good" means none).
2. Lower standard error (residual RMS / √n). SEs within 10% count as tied, because an RMS
   estimated from about 50 points is itself uncertain by about ±1/√(2n) ≈ 10%.
3. Among ties: earlier start, then longer window.

A physics band applies first. It requires that the probing depth at the window's end stays within
90% of the distance to the faces, that τ_end ≥ 0.3 (so slope and diffusivity can be separated),
and that the window covers at least 30% of the total rise. If no window satisfies it, the
least-violating one is taken and the result is flagged `outside_physics_band`.

**5. Consensus and repeatability.** The candidate windows are the overlap of the per-iteration
windows (or, if too short, their median start and end) plus each per-iteration window. For every
candidate, λ is fitted on every iteration, and the candidate with the lowest coefficient of
variation wins. Candidates inside the physics band are preferred. The result reports mean, sample
standard deviation, CV, Tukey IQR outlier flags (n ≥ 5), and "stable" when CV < 1%.

**6. Offline re-analysis.** `POST /api/reanalysis` with a run file runs the same `series.py` code
as a live run. The answer shows the stored window next to the window chosen now, and is stored
separately from live runs.

## Results (scoring benchmark)

Command: `python -m thermolab benchmark --out docs` (full table in `docs/benchmark.md`). Grid: 5
presets × noise {1, 5, 20} mK × drift {0, 2·10⁻⁶} K/s; fixed seeds; default settings for every case
(no per-case tuning). The accuracy tolerance, ±3% for noise ≤ 5 mK, was set in
`benchmark.ACCURACY_TOLERANCE` before the first benchmark run.

| sample | true λ | noise (mK) | drift (K/s) | estimated λ | error | CV | scouts | heating time (s) | window (s) | warnings | flags |
|---|---|---|---|---|---|---|---|---|---|---|---|
| foam | 0.035 | 1 | 0 | 0.03204 | -8.44% | 0.05% | 1 | 20 | 3.1–20 | 0 | - |
| foam | 0.035 | 1 | 2e-06 | 0.03211 | -8.26% | 0.07% | 1 | 20 | 3.4–20 | 0 | - |
| foam | 0.035 | 5 | 0 | 0.03169 | -9.47% | 0.07% | 1 | 20 | 1.9–20 | 0 | - |
| foam | 0.035 | 5 | 2e-06 | 0.03172 | -9.36% | 0.09% | 1 | 20 | 1.9–20 | 0 | - |
| foam | 0.035 | 20 | 0 | 0.03103 | -11.34% | 0.13% | 1 | 20 | 0.4–20 | 0 | - |
| foam | 0.035 | 20 | 2e-06 | 0.03106 | -11.26% | 0.30% | 1 | 20 | 0.4–20 | 0 | - |
| pmma | 0.19 | 1 | 0 | 0.1898 | -0.12% | 0.04% | 4 | 126 | 2.52–118 | 0 | - |
| pmma | 0.19 | 1 | 2e-06 | 0.1896 | -0.22% | 0.01% | 4 | 129 | 2.58–129 | 5 | - |
| pmma | 0.19 | 5 | 0 | 0.1901 | +0.04% | 0.08% | 4 | 117 | 2.35–117 | 0 | - |
| pmma | 0.19 | 5 | 2e-06 | 0.1896 | -0.21% | 0.06% | 4 | 116 | 2.31–116 | 5 | - |
| pmma | 0.19 | 20 | 0 | 0.1891 | -0.47% | 0.17% | 5 | 115 | 2.31–115 | 0 | - |
| pmma | 0.19 | 20 | 2e-06 | 0.1892 | -0.42% | 0.35% | 5 | 117 | 2.33–117 | 4 | - |
| glass | 1.14 | 1 | 0 | 1.138 | -0.14% | 0.02% | 3 | 20 | 0.4–20 | 0 | - |
| glass | 1.14 | 1 | 2e-06 | 1.138 | -0.20% | 0.02% | 3 | 20 | 0.4–20 | 0 | - |
| glass | 1.14 | 5 | 0 | 1.139 | -0.10% | 0.12% | 3 | 20 | 0.4–20 | 0 | - |
| glass | 1.14 | 5 | 2e-06 | 1.139 | -0.11% | 0.08% | 3 | 20 | 0.4–20 | 0 | - |
| glass | 1.14 | 20 | 0 | 1.133 | -0.61% | 0.47% | 3 | 20 | 0.4–20 | 0 | - |
| glass | 1.14 | 20 | 2e-06 | 1.138 | -0.13% | 0.52% | 3 | 20 | 0.4–20 | 0 | - |
| steel | 16.2 | 1 | 0 | 16.19 | -0.05% | 0.02% | 5 | 3.9 | 0.0781–3.9 | 0 | - |
| steel | 16.2 | 1 | 2e-06 | 16.19 | -0.05% | 0.03% | 5 | 3.94 | 0.0788–3.94 | 0 | - |
| steel | 16.2 | 5 | 0 | 16.2 | +0.01% | 0.13% | 5 | 3.87 | 0.0775–3.87 | 0 | - |
| steel | 16.2 | 5 | 2e-06 | 16.19 | -0.08% | 0.16% | 5 | 3.71 | 0.0742–3.71 | 0 | - |
| steel | 16.2 | 20 | 0 | 16.18 | -0.14% | 0.43% | 6 | 3.89 | 0.0778–3.89 | 0 | - |
| steel | 16.2 | 20 | 2e-06 | 16.24 | +0.23% | 0.24% | 6 | 3.67 | 0.0733–3.67 | 0 | - |
| brass | 110 | 1 | 0 | 109.8 | -0.15% | 0.03% | 7 | 0.5 | 0.025–0.5 | 0 | - |
| brass | 110 | 1 | 2e-06 | 109.8 | -0.14% | 0.03% | 7 | 0.5 | 0.025–0.5 | 0 | - |
| brass | 110 | 5 | 0 | 109.8 | -0.18% | 0.10% | 7 | 0.5 | 0.0175–0.5 | 0 | - |
| brass | 110 | 5 | 2e-06 | 109.6 | -0.33% | 0.22% | 7 | 0.5 | 0.0175–0.5 | 0 | - |
| brass | 110 | 20 | 0 | 109.5 | -0.50% | 0.33% | 7 | 0.501 | 0.01–0.501 | 0 | - |
| brass | 110 | 20 | 2e-06 | 109.5 | -0.50% | 0.74% | 9 | 0.5 | 0.01–0.5 | 0 | - |

![Benchmark: error of the estimate against true conductivity](docs/benchmark.png)

Reading the table honestly:

- **Acrylic, glass, steel, brass** (λ from 0.19 to 110 W/(m·K)): every case is within ±0.61%,
  including 20 mK noise (1% of the 2 K target rise). CV grows with noise, as it should. The search
  needs more scouts for conductive samples, because the low seed starts below the noise floor.
- **Foam fails the tolerance: −8% to −11%, in every case.** This is a model error, not noise. The
  sensor's heat capacity is comparable to the heat capacity of the foam volume it probes, so the
  lag bends the whole curve, not only its start. The bent curve still looks like a clean straight
  line in D(τ) with a somewhat larger κ. All four residual checks pass, so the window selection
  cannot detect it: residual statistics only catch deviations that leave structure in the
  residuals. A real system would correct for the sensor heat capacity in the model. The demo
  leaves the bias visible instead of tuning it away.
- **Drift** (2·10⁻⁶ K/s) makes acrylic's equilibration time out (the warnings column). Its runs are
  long, and the bath drifts away from the baseline faster than the 4 mK tolerance allows. The
  pipeline proceeds with a warning; the effect on λ is ≤ 0.1%.
- Wall time: 30 cases in about 27 s on an M-series laptop. That figure depends on the machine;
  everything else in the table does not.

## Live updates and reconnect

- Every event has run id, a server-assigned sequence number (monotonic per run), timestamp, type,
  phase, progress, message and optional data. It is written to SQLite (`UNIQUE(run_id, seq)`) and
  to the run folder first, and only then sent to WebSocket clients. Clients that stop reading are
  dropped.
- `WS /ws/runs/{id}?after=N` subscribes first, then replays stored events after N, so there is no
  gap. Duplicates are skipped by sequence number. If the run has already ended, the terminal state
  is sent at once and the socket closes. An unknown run closes with application code 4404. A
  keepalive ping goes out every 15 s.
- Clients (`thermolab/client.py` and the web page) reconnect on any unexpected close with
  exponential backoff and jitter, with no small attempt limit. On every reconnect, and on page
  load, they fetch missed events with `GET /api/runs/{id}/events?after=<last seq>` and merge them
  de-duplicated by sequence before resuming the stream. An integration test aborts the TCP
  connection mid-run and checks that the client ends with every stored event exactly once.

## API

| Method | Path | |
|---|---|---|
| POST | `/api/runs` | start: `preset` or `conductivity` + `volumetric_heat_capacity`, `noise_k`, `drift_k_per_s`, `seed`, `precision_iterations`, `equilibrate`, `fixed_wait_s`, `time_compression` (0 = as fast as possible), `faults`, `settings_overrides`. Returns `409` if busy. |
| POST | `/api/runs/{id}/stop` | cooperative stop |
| GET | `/api/runs/{id}` | snapshot: status, phase, progress, message, result or error, last_seq |
| GET | `/api/runs?simulated=true\|false` | history, filterable by driver type |
| GET | `/api/runs/{id}/events?after=N` | replay |
| GET | `/api/runs/{id}/file` | run file for offline re-analysis |
| POST | `/api/reanalysis` | upload a run file (JSON body); returns stored vs now |
| GET | `/api/health` | service, driver `idle`/`busy`, active run |
| WS | `/ws/runs/{id}?after=N` | live events |

## Storage and file formats

- SQLite `data/lab.sqlite3`, with tables `runs` (the snapshot row the pipeline updates), `events`
  (audit trail and replay source) and `reanalyses`.
- Run folder `data/runs/<id>/` holds:
  - `request.json`;
  - `events.jsonl`;
  - `transients.jsonl`: every acquisition, with raw resistances, rise, and a usable flag with its
    reason;
  - `result.json`;
  - `run.json`.
- `run.json`, format `thermolab-run/1`: sensor geometry, sample half-thickness, power, heating
  time, `iterations: [{times, rise}]` (equal lengths) and `stored: {window, conductivity}`.

## Testing and CI

Two layers, selected with pytest markers. The marker comes from the folder, so a test cannot sit
in the wrong layer.

| Layer | Folder / marker | What it tests | Run locally |
|---|---|---|---|
| Unit | `tests/unit/`, `-m unit` | D(τ) (uniform-disk limit, ring-width offset, slab vs infinite medium); the simulator against the analytic model; residual heat and its decay; the line fit recovering λ and κ on noiseless data across three decades; each residual check flagging a crafted bad case and passing white noise; ranking and tie rules; the physics-band fallback flag; candidate windows; power ratio and step cap; below-floor step; time lengthening stopping at the boundary; asymmetric shorten/lengthen; the rescale refusal; the Phase 1 hard stop; the Phase 2 clamp; retry waits; repeatability and IQR outliers; each acquisition check. | `pytest -m unit` |
| Integration | `tests/integration/`, `-m integration` | **Pipeline + simulated instrument:** accuracy on four presets (2 seeds each); foam as the documented failure; equilibration trend with and without equilibration; equilibration timeout warning; every fault kind retried; persistent fault dropped; all-fail clean error; random faults; power hard stop; rise-ceiling trip; Phase 2 clamp; heating off after driver errors and when disconnected; Stop mid-transient honoured by the worker thread. **Whole service on a live uvicorn server** (FastAPI + pipeline + simulator + SQLite + run folder): start over REST and follow over WebSocket to completion; stored result, events and files; forced WebSocket drop mid-run ending with every event exactly once; late client gets terminal state; unknown run → 4404; keepalive pings; health responsive and `busy` during a run; second start → 409; Stop over REST mid-transient; safety stop end to end; injected disconnect recovered; request validation; history filter; offline re-analysis giving the same window and λ as the live run; web page served; process shutdown turning heating off. **CLI:** the one-command demo and a benchmark case. | `pytest -m integration` |

All checks, as CI runs them:

```bash
python scripts/check_clean_room.py && ruff check . && mypy && \
pytest -m unit --cov=thermolab && pytest -m integration --cov=thermolab --cov-append --cov-report=term-missing
```

`.github/workflows/ci.yml` runs on every push and pull request (Python 3.12, pip cache). Each step
must pass before the next one runs:
1. install;
2. clean-room name check;
3. ruff;
4. mypy (`--strict` on the analysis module);
5. unit tests;
6. integration tests, with a coverage report in the log.

Last local run (2026-12-16, macOS, Python 3.12.12): 43 unit and 41 integration tests passed;
combined line coverage 93%. The full suite was run three times in a row with no flaky failures,
about 33 s each.

## Settings

Every tunable number lives in `thermolab/settings.py`, each with a one-line reason; simulator
defaults live in `SimulatorDefaults` in the same file. The main ones:
- **Target rise and band** (2 K; 1.2–3.5 K): large against 1–20 mK noise, small enough that
  temperature-dependent properties would not matter.
- **Rise ceiling** (10 K): 5× the target.
- **Power ceiling** (20 W): above the most conductive preset's need of about 12 W.
- **Check limit** (|z| = 3): about 0.3% false alarms per check under white noise.
- **SE tie tolerance** (10%): the uncertainty of an RMS estimated from about 50 points.
- **Probing depth** (≤ 90% of the distance to the faces) and **τ_end** (≥ 0.3): see the physics
  band above.
- **Time compression** (2000×): demo runs finish in seconds; tests and the benchmark use "as fast
  as possible".

## Demo choices and limits

- **UI stack:** one HTML file with vanilla JS and canvas charts, no build step, instead of
  React + TypeScript. This keeps the demo runnable with Python alone. The JS reconnect logic is the
  same algorithm as `client.py`, which the integration tests exercise. The page itself has no
  automated test.
- **SQLite calls** are short and made on the event loop under a lock. A production service would
  move them off the loop or use an async driver.
- **One simulated instrument per process.** The driver interface is the extension point for a real
  one. History already filters simulated and real runs.
- **No notification webhook:** the spec lists it as optional, and it was left out.
- **Physics:** the sample is a laterally infinite slab with isothermal faces, so the lateral edge is
  not modelled. The sensor's heat capacity is a lumped lag rather than the full coupled solution.

## Sources (accessed 2026-12-16)

- S. E. Gustafsson, "Transient plane source techniques for thermal conductivity and thermal
  diffusivity measurements of solid materials", *Rev. Sci. Instrum.* 62(3), 797–804 (1991).
  https://doi.org/10.1063/1.1142087
- ISO 22007-2, *Plastics: Determination of thermal conductivity and thermal diffusivity, Part 2:
  Transient plane heat source method*, public description:
  https://www.iso.org/standard/81025.html
- H. S. Carslaw, J. C. Jaeger, *Conduction of Heat in Solids*, 2nd ed., Oxford (1959): ring-source
  kernel (I₀), method of images.
- Wald–Wolfowitz runs test: https://en.wikipedia.org/wiki/Wald%E2%80%93Wolfowitz_runs_test
- Durbin–Watson statistic: https://en.wikipedia.org/wiki/Durbin%E2%80%93Watson_statistic
- Material property values are rounded, typical handbook-type values chosen for the demo; they are
  not measurement data.
