# 01 -- Conversation Protocol

Elicitation, defaulting, and confirmation algorithm (`SIM1`--`SIM2`).

## Elicitation algorithm

```
P1  Extract every explicitly stated parameter from the user's message against the Required and Default tables.
P2  Classify each missing Required parameter:
      - If a clear scientific ambiguity exists (e.g., "simulate a VLA observation" with no band or source) ->
        group ALL genuinely missing required items into ONE short plain-text question (<= T.max_ask_turns).
      - If the user asks for a generic test ("simple VLA test MS") -> fill sensible defaults, state them in the
        parameter summary, and do not stall with extra questions.
P3  Fill every unspecified optional parameter from the Default table.
      - Match feed basis and Stokes products to the telescope (VLA/uGMRT: RR LL; MeerKAT: XX YY).
      - If user requests polarization calibration or D-term leakage -> upgrade Stokes to full-pol (4 products).
      - Never default to /tmp for persistent work; default output path to ./sim_<telescope>_<band>.ms unless the
        user supplies a path or directory.
P4  Check physics / realism flags against the Pushback table; warn once if triggered (e.g., size > 1 GB,
    source below horizon for observatory latitude, wrong feed basis, or disabled sm.setbandpass).
P5  Print the compact Parameter summary below.
      - If user said "just do it" / "go ahead" -> proceed straight to SIM3 without waiting.
      - Otherwise wait for confirmation before writing or running the script.
```

## Parameters

### Required (ask only if ambiguous)

| Parameter | Why it matters | Default if user says "generic / simple test" |
|---|---|---|
| Telescope / array | Sets antenna positions, dish diameter, feed basis, latitude | VLA C-config |
| Frequency / band | Sets wavelength, resolution, SEFD, primary beam | L-band (`1.5 GHz`) |
| Sky model | Point source, calibrator, Gaussian, or multi-source field | `1 Jy` point source at phase center |

### Defaulted (fill silently, show in summary)

| Parameter | Default | Override when |
|---|---|---|
| Observation duration | `1 hour` (`-0.5h` to `+0.5h` around transit) | User gives duration, HA range, or scan cadence |
| Integration time | `10 s` | User gives dump time, or size `> 1 GB` |
| Channels | `64` channels (`1 MHz` width for L/P/UHF; `2 MHz` for S/C/X/Ku/K/Ka/Q) | User specifies continuum/spectral-line setup |
| Polarization | Dual parallel (`RR LL` for VLA/uGMRT; `XX YY` for MeerKAT) | User asks for full-pol / polarization calibration / leakage |
| Thermal noise | `simplenoise` matching band radiometer SEFD (`~0.1 Jy` default) | User asks for noiseless, explicit sigma, or `tsys-atm` |
| Calibration errors | None | User asks for "realistic" or names gain / leakage / bandpass / trop |
| Reference date | `2026/01/01/00:00:00` UTC | User specifies date/epoch |
| Source coordinates | Overhead at observatory (`Dec ~ +34 deg` VLA, `-30 deg` MeerKAT, `+19 deg` uGMRT) | User gives source name or RA/Dec |
| Output path | `./sim_<telescope>_<band>.ms` (in current working directory) | User specifies output path |

## Parameter summary template

Show before generating code (unless user asked to run immediately):

```text
Simulation Plan:
  Array:        <Telescope> <Config> (<N_ant> antennas, <D> m, <feed>)
  Frequency:    <band> (<freq_start> - <freq_end>, <n_chan> x <df>, <stokes>)
  Sources:      <name> (<RA>, <Dec>, <flux> Jy, <shape>, intent=<obs_mode>)
  Schedule:     <duration> (<start> to <stop>), integration <t_int>, <usehourangle mode>
  Corruption:   <thermal noise mode/level>; <optional errors or none>
  Est. size:    <MB/GB> (<N_bl> baselines x <N_chan> ch x <N_pol> pol x <N_time> dumps)
  Output:       <ms_path> (script: <script_path>)
```

## Pushback triggers

| Condition | Action |
|---|---|
| `bytes > 1 GB` (`N_bl * N_chan * N_pol * N_time * 16`) | Warn about disk/runtime; offer longer integration time, fewer channels, or shorter track. |
| Source never rises (`\|Dec - lat\| >= 90 deg`, e.g., `Dec = -60 deg` at VLA `lat = +34 deg`) | Flag unreachable elevation; suggest visible declination or southern array (MeerKAT). |
| `VLA` + linear feeds (`XX YY`) or `MeerKAT` + circular feeds (`RR LL`) | Note native feed mismatch; confirm whether intentional or switch to native basis. |
| Multiple sources separated by `> 1 h` in RA | Note that `usehourangle=True` puts the second source at wrong HA/elevation; use `usehourangle=False` with per-source transit offsets (`05-execution.md`). |
| Bandpass corruption requested | Note that `sm.setbandpass()` is disabled in CASA 6.7; confirm injecting per-antenna/channel bandpass directly on `DATA` via `casatools.table`. |
| Unfamiliar custom array with no observatory coordinates | Ask for reference lat/lon/altitude or default to VLA site and state the assumption. |
