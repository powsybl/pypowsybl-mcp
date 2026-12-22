---
name: pypowsybl-sensitivity
description: How to run and read the sensitivity tools of the PyPowsybl MCP server - pick between DC/AC sensitivity, PTDF, PSDF, DCDF and the custom analysis, find the ids they need (branches, generators, phase shifters, HVDC lines, buses), define zones, read the matrices, and check a lever by simulation. Use for "which generators / phase shifters / HVDC links act on line X?", "PTDF between two countries", "how much redispatch relieves this overload?".
---

# Skill: sensitivity analyses

A sensitivity is the linear change of an output (a branch flow, a bus voltage)
per unit change of an input (an injection, a phase-shifter angle, an HVDC
setpoint). It ranks the levers and estimates their size; it proves nothing.
Every lever you recommend must then be simulated (section 4).

## 1. Pick the tool

| Question | Tool | Unit |
| -------- | ---- | ---- |
| Which generators or loads act on a branch flow | `run_dc_sensitivity_analysis(branches_ids, variables_ids)` | MW of flow per MW |
| Which phase shifters act on a branch flow | `run_psdf_analysis(branches_ids, phase_shifter_ids)` | MW per degree |
| Which HVDC links act on a branch flow | `run_dcdf_analysis(branches_ids, hvdc_line_ids)` | MW per MW |
| Effect of a transfer between two zones (cross-border, NTC) | `run_ptdf_analysis(branches_ids, source_zone, target_zone)` | MW per MW transferred |
| Voltage levers, or AC flows | `run_ac_sensitivity_analysis(bus_voltage_factors=..., branch_flow_factors=...)` | kV per kV of target voltage |
| Any other output/input pair (reactive flow, a shunt, ...) | `run_custom_sensitivity_analysis` | depends on the pair |

All of them use pypowsybl's default load-flow parameters, not the session's;
the DC tool only takes `distributed_slack`.

The matrices are always those of the N state, even with the `contingencies`
argument of `run_dc_sensitivity_analysis` and `run_custom_sensitivity_analysis`:
never report them as post-contingency values. For the sensitivities after an
outage, take the element out in a cloned variant (see the `pypowsybl-variants`
skill) and run the analysis there.

For the accepted values of `sensitivity_function_type` and
`sensitivity_variable_type` in the custom analysis, fetch
`get_online_resource(class_object="sensitivity")` (see the `pypowsybl-remote-resource`
skill). Do not guess the enum names.

## 2. Find the ids

* **Branches**: the constrained ones, from `check_current_violations` or a
  filtered `get_network_element_data(element_type="line", conditions=...)`.
* **Generators or loads**: `get_network_element_data(element_type="generator",
  get_only_ids=True)`. On a large grid, filter them (by `country`, with
  `attach=["geotags"]`) rather than passing thousands of ids.
* **Phase shifters**: `get_network_element_data(element_type="phase_tap_changer",
  get_only_ids=True)` returns exactly the transformers that are phase
  shifters; their transformer ids are what `run_psdf_analysis` expects.
* **HVDC lines**: `get_network_element_data(element_type="hvdc_line",
  get_only_ids=True)`.
* **Buses** (AC voltage factors): `get_network_element_data(element_type="bus",
  get_only_ids=True)`.

## 3. Zones (PTDF and DC sensitivity)

A zone is a dict:

```
{"id": "FR", "type": "country", "country": "FR", "key_type": "GENERATOR_TARGET_P"}
```

* `type`: `"country"` (every injection of a country, weighted by `key_type`:
  `GENERATOR_TARGET_P`, `GENERATOR_MAX_P` or `LOAD_P0`) or `"empty"` (only the
  `injections` listed, DC sensitivity only).
* A PTDF needs two country zones. A bare string gives an empty zone, with no
  injection, so every PTDF would be 0.

## 4. Read and check

* Without `limit`, the answer is markdown: the **reference matrix** (the base
  flows, in MW) and the **sensitivity matrix** (one row per variable, one
  column per branch). With `limit`, the same matrices come as paginated JSON.
* The sign follows the branch's reference direction (side 1 to side 2). To
  relieve a branch, lower an injection with a positive sensitivity and raise
  one with a negative sensitivity by the same amount, so the balance does not
  move.
* First estimate: the injection change needed is about the flow reduction
  divided by the absolute sensitivity. It is a linear estimate only.
* Check every candidate by simulation, each in its own variant (see the
  `pypowsybl-variants` skill): apply it with `modify_network` (generator
  `target_p`, HVDC line `target_p`) or `set_tap_position(..., tap_changer_type="phase")`,
  run `run_loadflow`, read the branch again with `variant_id`, and check that no
  new violation appears (`check_current_violations`, `check_voltage_violations`).
  Keep redispatch within each unit's `min_p` / `max_p`.
