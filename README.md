# Automated thermal measurement software: case study

This is the case study of the measurement and analysis software I led for my employer's own lab. A scientist starts a run without choosing heating settings, and the software finds them, measures and analyses the result.
Setup went from 30–60 minutes to under 30 seconds. As project lead I organised the requirements and proposed the design, then built, tested and deployed the software.

This page is a public case study. The product's source code stays private. The `demo/` folder holds a personal reimplementation of the approach, written from scratch on a simulated instrument, with no employer code (see "The demo in this repo").

## At a glance

- **Users:** the lab's scientists. It is an internal tool and is not delivered to external customers.
- **Team:** I was the only software engineer in a three-person team, with a materials-science project manager and a lab scientist.
- **Use:** about 15 measurements a day, unattended, overnight included.
- **Validation, 2026-10-17/18:** thermal conductivity within 5% of reference values on all five reference samples, across a ~1000× conductivity range; repeatability (coefficient of variation) 0.1–0.9% on four of them. I planned and measured the validation.
- **Scope growth:** extended to more sensor types and to a new instrument.

## The problem

The lab measures thermal conductivity with the Transient Plane Source (TPS) method, a published technique standardised in ISO 22007-2: a flat sensor heats the sample with a power step and records its own temperature rise over time.

Before this software, a good result depended on the operator:
- The operator chose the heating power and the measurement time from their knowledge of the sample's material.
- The operator also entered the sample's volumetric heat capacity.
- A wrong choice meant measuring again.

The 30–60 minutes covered choosing the parameters, setting up the instrument, and re-measuring when the first setup was wrong.

## What it does

A measurement run goes through these stages:
1. **Settings search.** Starting from settings suited to a very low-conductivity sample, an algorithm optimises heating power and measurement time from the first result.
2. **Equilibration.** It waits for the sample to return to thermal equilibrium before the next heating.
3. **Precision measurement.** It repeats the measurement as a precision series.
4. **Analysis.** It selects the analysis window from the fit residuals and estimates the volumetric heat capacity, so the operator enters neither.

Around that core:
- Uploaded measurement files go through the same window selection and appear on a dashboard.
- Every run leaves an audit trail: inputs, results, event log and instrument logs.
- A mock-data mode runs the full app without the instrument.

Automatic initial parameter setting was the main reason setup time fell.

## Architecture

```mermaid
flowchart LR
  ui[Browser: React PWA]
  app[FastAPI app on the lab PC]
  run[Run: one asyncio task]
  worker[Worker thread: instrument steps in order]
  inst[Instruments on the LAN]
  ana[Existing analysis software over TCP/IP]
  store[(Numbered event log and run records)]

  ui -- REST and WebSocket --> app
  app --> run
  run --> worker --> inst
  run --> ana
  run --> store
  store -- live events and replay --> ui
```

- **Where it runs.** On the Windows lab PC where the existing analysis software is installed, as a standalone executable with a local-only mode and no login.
- **Backend and UI.** Python and FastAPI behind a React progressive web app. Instrument control uses PyVISA over the LAN. The existing analysis software is driven over TCP/IP.
- **Concurrency.** Each measurement run is one asyncio task. The instrument steps of a run execute in order in one worker thread, so the event loop keeps serving the UI, the WebSocket and health checks. Pre-flight checks run concurrently.
- **Live updates.** Every run event gets a sequence number and is stored before it is sent. When the page loads or remounts, it fetches the events it missed and rebuilds the timeline.
- **Safety.** Heating stops at the end of the planned heating time. A request above the power ceiling is refused before heating starts. Any error, a Stop, or an unusable acquisition ends the instrument session, and the session exit turns the output off. The temperature-rise ceiling is checked on the analysed result after the measurement.
- **Release.** A GitHub Actions release pipeline builds the executable with PyInstaller and publishes it on a version tag. Lint and tests (ruff, pytest) run locally.

## How the algorithms work

These are search and statistics, not machine learning. The descriptions are at concept level; the real limits and constants stay private.

### Settings search
- The first run uses settings suited to a very low-conductivity sample, so the operator types nothing.
- The temperature rise grows in proportion to heating power, so the next power is rescaled from the measured rise toward a target band.
- Each change is capped, so one noisy reading cannot cause a large jump. If the rise is too small to measure, the power steps up by a fixed factor instead.
- The measurement time is chosen from the first result as well.
- If the search would need more power than the ceiling, the run stops with a safety error and a suggested action. At the start of the precision series the power is clamped to the ceiling instead.

### Equilibration
- Leftover heat from one measurement biases the next, so a precision series waits for thermal equilibrium between repeats.
- The wait ends when the sensor's resting resistance is back near its starting value, not after a fixed time; a timeout lets the run continue with a warning.

### Window selection from residuals
- The fit model holds only over part of the record. Early points are distorted by the sensor itself; late points by the sample's boundary. So the analysis window decides the answer.
- For each candidate window, the software fits the model and tests whether the residuals look like random noise. It selects the window where they are most random.
- Four statistical checks test the residuals of each window:
  - **Runs test:** counts how often the residuals switch between above and below their median. Too few switches means long stretches on one side, so the curve bends away from the line; too many means a regular alternating pattern. Either way the errors are not random.
  - **Durbin–Watson statistic:** measures how strongly each residual predicts the next one. Strong correlation means a smooth shape is left over that the line did not capture.
  - **Heteroscedasticity check:** tests whether the size of the residuals grows or shrinks along the window. A changing spread suggests the window reaches into a part of the curve where the model holds less well.
  - **Trend test:** tests for leftover slope or curvature in the residuals along the window. A trend means the model misses part of the signal, often because the window includes distorted early or late points.
- Windows are ranked by checks passed, then by the fit's standard error, with near-ties going to the earlier and longer window.
- The volumetric heat capacity is then estimated, so the operator no longer enters it.
- Optimising the window raised accuracy against theoretical values and values established by earlier experiments.

### Unusable acquisitions
- In unattended runs an acquisition can stall or come back incomplete. The software detects it, retries, and keeps the data batches ready for analysis.
- Each failure is classified in a structured fault taxonomy.

## How I worked

### Process
1. **Start from real users.** The project started from real users' feedback on what made measurements inconvenient. I ran measurements with the existing software from the user's point of view to understand the pain points.
2. **Propose.** I proposed the features, including automatic initial parameter setting and automatic selection of the best analysis window. The project manager approved going ahead.
3. **Organise requirements and design.** I organised the requirements and proposed the design.
4. **Build and ship early.** After the first deployment I kept testing and updating the software in the lab.
5. **Test.** pytest unit tests, plus scripted checks against the real instruments (preflight and dry runs). When the instrument was not involved, mock data let me test the rest of the pipeline.
6. **Validate.** I planned and measured the validation on five reference samples. Results are in "At a glance".

### Tools
- Python, FastAPI, AsyncIO; React progressive web app.
- PyVISA for instrument control; TCP/IP integration with the existing analysis software.
- WebSocket telemetry with stored, numbered events.
- pytest, ruff, preflight and dry-run scripts, mock data.
- GitHub Actions and PyInstaller for the Windows executable.
- Cursor as an AI coding assistant.

### Difficulties and fixes
- **Blocking instrument calls versus a live UI.** Instrument and analysis calls block. Fix: each run is one asyncio task, its instrument steps run in order in a worker thread, and the event loop stays free for the UI, the WebSocket and health checks.
- **Long unattended runs.** Overnight, no one is at the PC to restart a stalled acquisition. Fix: stall detection and retry that keep batches analysis-ready, and a structured fault taxonomy that classifies each failure.
- **Leftover heat in a series.** Repeats that start warm give biased results. Fix: equilibration before each repeat.
- **Heating with no one watching.** Fix: output-off on every fault path, tied to the instrument session, and a power ceiling checked before heating.
- **Following a run from another screen.** Fix: numbered events stored before sending, so a reloaded page catches up from its last sequence number.

### Decisions, reasons and alternatives
1. **Run on the lab PC, not as a cloud service.**
   - Reason: the lab server had no file-transfer path to the PC that runs the analysis software.
   - Alternative: an earlier cloud-style design that shared files over a network drive.
   - Result: one executable, a local-only mode, and no login, which one lab PC did not need.
2. **Choose the window from the residuals, not by hand.**
   - Reason: random residuals mean the model has no systematic misfit over that stretch.
   - Alternative: the operator's hand-set window.
   - Result: higher accuracy against reference values.
3. **A worker thread inside asyncio, not parallel instrument commands.**
   - Reason: a measurement is a strict sequence of steps on the instruments; what needs to run alongside it is the UI, live updates and health checks.
   - Alternative: issuing commands to the instruments in parallel.
4. **Hard stop during the search, clamp at the precision series.**
   - Reason: during the search there is no measured result at the requested power, so a person should decide; by the precision series the search has measured the sample.
   - Alternative: clamp and continue everywhere.
5. **Store each event, then send it.**
   - Reason: one numbered log serves as the run's audit trail and as the replay source after a reload.
   - Alternative: send live only, and lose what a closed page missed.

### Stakeholder communication
- **Real users:** their feedback set the starting point, and I reproduced their pain points by measuring the way they do.
- **Project manager:** I proposed the features and the PM approved going ahead. I implemented them and produced the results, and they passed the criteria.
- **Accuracy bar:** ±5% against reference values is the usual bar for an accurate result in this field. The validation results are inside it.
- **Lab scientists:** they are the daily users of an internal tool, at about 15 measurements a day.

## What I would do differently

These are my reflections, not features of the production software.

- **Tests in CI.** The release pipeline builds and publishes; tests run locally. I would make lint and tests a required step, so a release cannot be built from a failing commit.
- **Refetch on every reconnect.** Missed events are replayed on reload or remount; an in-page drop gets one reconnect without a refetch. I would reconnect with backoff and fetch from the last sequence number every time.
- **A live temperature check.** The temperature-rise ceiling is checked after the measurement. I would also check each reading during heating and turn the output off at once.
- **Per-step timeouts and a stop flag.** Instrument steps run in a worker thread, and a thread cannot be cancelled from outside. I would add a timeout to each instrument step and a stop flag that the thread checks between steps.

## The demo in this repo

`demo/` is a personal reimplementation of the approach above, written from scratch. It is not the production software's code and contains no employer code, data, constants, file formats or protocol. Every number in it is a demo choice, documented in `demo/README.md`.

What it does:
- **Simulated instrument.** A Transient Plane Source sensor modelled from public physics: Gustafsson's dimensionless function D(τ) for a sensor of concentric ring sources, plus a finite sample, residual heat between pulses, contact and sensor-lag effects, noise, drift and injected faults (Gustafsson 1991, https://doi.org/10.1063/1.1142087; ISO 22007-2, https://www.iso.org/standard/81025.html; both accessed 2026-12-16).
- **Pipeline.** One asyncio task per run: settings search, equilibration on the resting resistance, a precision series, then a consensus window across the iterations. Driver calls run in a worker thread behind an instrument-driver interface.
- **Window selection.** The temperature rise is fitted as a straight line against Gustafsson's D(τ). The four residual checks above, the same ranking idea, and a physics band that keeps the window inside the sample.
- **Service and UI.** FastAPI with REST and WebSocket, SQLite and a per-run folder, offline re-analysis of a saved run file, and a web page in plain HTML and JavaScript with canvas charts (no build step).
- **Tests.** 43 unit and 41 integration tests, with 93% combined line coverage in the last local run (2026-12-16). A GitHub Actions workflow runs a clean-room name check, ruff, mypy and both test layers on every push and pull request.

Which of the four changes from "What I would do differently" it implements:
- **Tests in CI:** yes. Tests and lint run on every push and pull request. The demo has no release build.
- **Refetch on every reconnect:** yes. Clients reconnect with exponential backoff and jitter, fetch every event after the last sequence number, and merge without duplicates. An integration test drops the connection mid-run and checks every event arrives exactly once.
- **Live temperature check:** yes. The simulated driver checks each reading during heating and turns heating off at once above the rise ceiling; the analysed rise is checked again afterwards.
- **Stop flag and timeouts:** partly. Stop sets a flag the worker thread checks between samples, and task cancellation is only a fallback after a grace period. A stalled acquisition is detected and retried. There is no general timeout on every driver call.

Because the simulated sample's true conductivity is known, the demo scores its own answers. Benchmark: five samples, noise 1, 5 and 20 mK, with and without drift, fixed seeds, the same settings for every case. The accuracy tolerance, ±3% for noise ≤ 5 mK, was set before the first benchmark run.

| sample | true λ (W/(m·K)) | error range (6 cases) |
|---|---|---|
| foam | 0.035 | -11.34% to -8.26% |
| pmma (acrylic) | 0.19 | -0.47% to +0.04% |
| glass | 1.14 | -0.61% to -0.10% |
| steel | 16.2 | -0.14% to +0.23% |
| brass | 110 | -0.50% to -0.14% |

- **Foam fails the tolerance: −8% to −11%, in every case.** The sensor's heat capacity is comparable to that of the foam volume it probes, so the lag bends the whole curve, not only its start. The bent curve still looks like a clean straight line, all four residual checks pass, and the window selection cannot detect it. The demo leaves this bias visible instead of tuning it away.
- Full table, plot and discussion: [`demo/README.md`](demo/README.md) and [`demo/docs/benchmark.png`](demo/docs/benchmark.png).

**Run it:** follow the quick start in [`demo/README.md`](demo/README.md); one command (`python -m thermolab demo`) starts the service and measures three samples end to end on a laptop.

Anything the demo does beyond the facts on this page is a feature of the demo, not a claim about the production software.

## What stays private

- The production software's source code and its tests.
- Instrument scripts, the instrument protocol and the analysis-software interface.
- File formats and file names.
- Constants, thresholds, limits and retry counts.
- Real measurement data, calibration data and sample names.
- Screenshots of the real UI.
