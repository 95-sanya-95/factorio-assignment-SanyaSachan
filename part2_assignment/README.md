# ERP.AI Part 2 – Factory & Belts

This repository contains the deliverables for the ERP.AI “Factory Steady State & Bounded Belts” assessment. Two standalone CLI tools read JSON on stdin and emit JSON on stdout:

- `factory/main.py` – steady-state production planning with machine and raw-material constraints.
- `belts/main.py` – bounded-flow feasibility on a directed conveyor network.

Both tools are deterministic, side-effect free, and finish well under the 2 s target on the supplied samples.

## Factory Solver

### Model overview

- **Variables** – crafts-per-minute `x_r ≥ 0` for every recipe. Machine usage is derived as `x_r / eff_rate(machine)`.
- **Effective rates** – the effective crafts/min for recipe `r` on machine `m` is  
  `machines[m].crafts_per_min * (1 + modules[m].speed) * 60 / time_s(r)`.  
  Productivity multiplies outputs only (`out * (1 + modules[m].prod)`), matching the assessment spec.
- **Item balance** – for every intermediate item we enforce  
  `Σ out_r[i]·(1+prod_m)·x_r − Σ in_r[i]·x_r = 0`.  
  The target item’s balance equals the requested production rate.
- **Raw supplies** – for each raw item with a cap, we add  
  `total_prod − total_cons ≤ 0` and `total_cons − total_prod ≤ cap`.
- **Machine caps** – per-machine-type usage inequality: `Σ x_r / eff_rate(r) ≤ max_machines[m]`.

All constraints are linear, so the steady-state search is solved with a single LP minimising total machine usage (`Σ x_r / eff_rate`). Tiny lexicographic penalties (`1e-6`) break ties deterministically across recipe names.

### Cycles, by-products, and raw balance

Cycles and by-products fall out naturally from the conservation equations: every non-raw, non-target item has net zero balance. Productivity reduces the crafts needed for a target, consequently lowering input usage—precisely mirroring Factorio’s productivity behaviour.

### Infeasibility handling

If the requested rate is infeasible, we binary-search the target rate, repeatedly resolving the LP until infeasibility appears. The highest feasible rate (within `1e-6`) is reported together with hints, driven by tight raw-supply or machine-capacity constraints. The JSON response includes the candidate craft plan even in the infeasible case to aid diagnostics.

### Numerical notes

- Solver: `scipy.optimize.linprog(method="highs")`.
- Tolerances: `1e-9` on equality checks, `1e-6` for inequality slack and hint detection.
- Determinism: fixed recipe ordering and tie-breaking in the objective ensure repeatable outputs.

## Belts Solver

### Model overview

The belts problem is also expressed as a linear program:

- **Variables** – edge flows `f_e`, per-source slack `unused_s ≥ 0`, and an aggregate delivered flow `z`.
- **Edge bounds** – enforced via variable bounds `[lower, upper]`.
- **Node conservation** – for every node we enforce  
  `Σ_out f_e − Σ_in f_e + unused_s = supply` (source),  
  `Σ_out f_e − Σ_in f_e + z = 0` (sink), or  
  `Σ_out f_e − Σ_in f_e = 0` (intermediate).  
  Slack variables let the LP reduce source usage when the network cannot absorb the entire supply while still maximising sink throughput.
- **Node caps** – optional `throughput`, `in`, and `out` caps are encoded as `A_ub` rows on incoming or outgoing flow totals.
- **Objective** – maximise delivered flow `z` (implemented as minimising `-z` with small positive tie-breaking coefficients to keep HiGHS deterministic).

### Feasibility, certificates, and residuals

- When `z` equals the total supply within tolerance, the run is marked `status="ok"` and non-zero flows are returned.
- Otherwise the solver reports `status="infeasible"` with:
  - `max_flow_per_min = z`,
  - `cut_reachable`: nodes reachable from a synthetic super-source in the residual graph,
  - `tight_nodes`: nodes whose caps are saturated on the reachable side,
  - `tight_edges`: saturated edges crossing the reachable/unreachable cut, annotated with the remaining demand deficit.
- Residual exploration uses forward residual capacity `upper − f` and backward residual `f − lower`, plus synthetic supply edges capturing unused source capacity.

### Numerical notes

- Solver: `scipy.optimize.linprog(method="highs")`.
- Tolerances: `1e-9` for feasibility checks, `1e-6` for identifying tight nodes/edges.
- Determinism: fixed edge ordering plus `1e-6` lexicographic penalties on the objective.

## Failure modes & mitigations

- **Conflicting lower/upper bounds** – detected upfront (`upper < lower` throws). Solver infeasibility is surfaced as `"status": "error"` with the message.
- **Disconnected subgraphs** – handled naturally by the LP. Residual analysis pinpoints unreachable nodes and saturated constraints.
- **Degenerate recipes/edges** – zero-capacity or unused flows are pruned in the output.
- **Floating-point drift** – all post-processing clips tiny negative numbers (`<1e-9`) to zero before emitting JSON.

## Repository tour

```
part2_assignment/
├─ factory/main.py          # factory CLI (stdin JSON -> stdout JSON)
├─ belts/main.py            # belts CLI
├─ run_samples.py           # convenience runner for the sample fixtures
├─ requirements.txt         # SciPy dependency
├─ tests/
│  ├─ data/                 # sample and regression fixtures
│  ├─ test_factory.py
│  └─ test_belts.py
├─ README.md                # this document
└─ RUN.md                   # exact run commands
```

## Getting started

1. Create a virtual environment (recommended) and install dependencies:  
   `python -m pip install -r requirements.txt`
2. Run samples:  
   `python run_samples.py "python factory/main.py" "python belts/main.py"`
3. Execute the automated tests:  
   `FACTORY_CMD="python factory/main.py" BELTS_CMD="python belts/main.py" pytest -q`
