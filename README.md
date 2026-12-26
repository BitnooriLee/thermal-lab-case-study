# Automated thermal measurement software: case study

**Lab software that finds its own settings, measures thermal conductivity and analyses the result, plus a from-scratch demo you can run on a laptop.**

[![CI](https://github.com/BitnooriLee/thermal-lab-case-study/actions/workflows/ci.yml/badge.svg)](https://github.com/BitnooriLee/thermal-lab-case-study/actions/workflows/ci.yml)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)

[Full case study](docs/case-study.md) · [Demo](demo/README.md) · [What stays private](#what-stays-private)

This is the case study of the measurement and analysis software I led for my employer's own lab. A scientist starts a run without choosing heating settings, and the software finds them, measures and analyses the result. The product's source code stays private; `demo/` is a personal reimplementation written from scratch on a simulated instrument, with no employer code.

## At a glance

| | |
|---|---|
| **Setup time** | 30–60 minutes → under 30 seconds |
| **Validation** (2026-10-17/18) | thermal conductivity within 5% of reference values on all five reference samples, across a ~1000× conductivity range; repeatability (coefficient of variation) 0.1–0.9% on four of them |
| **Use** | about 15 measurements a day, unattended, overnight included |
| **Users** | the lab's scientists; an internal tool, not delivered to external customers |
| **Scope growth** | extended to more sensor types and to a new instrument |
| **My role** | project lead: I organised the requirements and proposed the design, then built, tested and deployed the software |
| **Team** | I was the only software engineer in a three-person team, with a materials-science project manager and a lab scientist |
| **Stack** | Python, FastAPI, asyncio, React PWA, PyVISA, WebSocket, pytest, GitHub Actions, PyInstaller |
| **Public demo** | from-scratch reimplementation: 43 unit and 41 integration tests, 93% combined line coverage (local run, 2026-12-16), CI on every push |

## Results

### In the lab

| | Before | After |
|---|---|---|
| Operator setup | 30–60 minutes (choosing parameters, setting up the instrument, re-measuring if the first setup was wrong) | under 30 seconds |
| Heating power and measurement time | chosen by the operator | found by a settings search |
| Volumetric heat capacity | entered by the operator | estimated by the software |
| Analysis window | set by hand | selected from the fit residuals |

- Automatic initial parameter setting was the main reason setup time fell.
- Optimising the window raised accuracy against theoretical values and values established by earlier experiments.
- I planned and measured the validation (see "At a glance").

### In the demo

The simulated sample's true conductivity is known, so the demo scores its own answers: 5 samples × 6 cases (noise 1, 5 and 20 mK, with and without drift), fixed seeds, the same settings for every case; tolerance ±3% for noise ≤ 5 mK (set before the first benchmark run).

| Sample | True λ (W/(m·K)) | Error range (6 cases) |
|---|---:|---:|
| foam | 0.035 | -11.34% to -8.26% |
| pmma (acrylic) | 0.19 | -0.47% to +0.04% |
| glass | 1.14 | -0.61% to -0.10% |
| steel | 16.2 | -0.14% to +0.23% |
| brass | 110 | -0.50% to -0.14% |

**Foam is outside ±3% in every case (-11.34% to -8.26%).** The sensor's heat capacity is comparable to that of the foam it probes, so it bends the whole curve; the residual checks still pass, and the window selection cannot detect it. The demo leaves this bias visible instead of tuning it away ([discussion](demo/README.md), [plot](demo/docs/benchmark.png)).

## How it works

| Stage | What happens |
|---|---|
| 1. Settings search | optimises heating power and measurement time from the first result |
| 2. Equilibration | waits for the sample to return to thermal equilibrium before the next heating |
| 3. Precision measurement | repeats the measurement as a precision series |
| 4. Analysis | selects the analysis window from the fit residuals and estimates the volumetric heat capacity |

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

Each run is one asyncio task; instrument steps run in order in a worker thread, so the UI stays live. Details: [architecture](docs/case-study.md#architecture) and [algorithms](docs/case-study.md#how-the-algorithms-work).

## The demo

![Demo run on the simulated instrument: settings search and precision series (left), residuals and the selected window (right)](demo/docs/run-example.png)

*Demo run on the simulated instrument, not the production UI.*

```bash
cd demo
python3 -m venv .venv && source .venv/bin/activate
pip install -e .
python -m thermolab demo
```

The last command starts the service and measures three samples end to end on a laptop. More options: [`demo/README.md`](demo/README.md).

## Read more

- [How I worked](docs/case-study.md#how-i-worked): process, tools, difficulties, decisions and stakeholders
- [What I would do differently](docs/case-study.md#what-i-would-do-differently), and which of it the demo implements
- [The demo in detail](docs/case-study.md#the-demo-in-this-repo): simulated instrument, pipeline, tests

## What stays private

The production software's source code and tests; instrument scripts, the instrument protocol and the analysis-software interface; file formats and file names; constants, thresholds, limits and retry counts; real measurement data, calibration data and sample names; screenshots of the real UI.
