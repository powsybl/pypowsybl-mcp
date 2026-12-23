---
name: pypowsybl-variants
description: How to run a what-if on the PyPowsybl MCP server without losing the reference state - clone a variant, switch to it, edit the state (setpoints, line and switch status, taps), read it with variant_id, compare two variants with compare_variants, and clean up. Also what a variant does not isolate (created or removed equipment, a line's r and x, an HVDC line's max_p). Use for "what if line X is out?", "compare base case and outage case", "what changed between A and B?", or before any edit the user may want to undo.
---

# Skill: variants and what-if studies

A variant holds the **state** of a network: injections, setpoints, line and
switch status, tap positions, and the load-flow results. It does not hold its
**structure**: every variant shares the same equipment and its characteristics
(section 3).

## 1. Which variant a tool works on

* Edits (`modify_network`, `set_line_status`, `set_switch_status`,
  `set_tap_position`) and analyses (`run_loadflow`, the checks, the security
  and sensitivity analyses) act on the **working variant**.
  `get_working_variant()` names it; `list_variants()` lists them all.
* `get_network_element_data` and `get_network_extension_data` read
  **`InitialState` unless given `variant_id`**. After switching variants, always
  pass `variant_id`, or you report the base case by mistake.
* `set_working_variant` clears the cached load-flow results: run
  `run_loadflow` again before reading flows.

## 2. A what-if on the state

1. `clone_variant("<purpose>")` copies `InitialState`; pass `base_variant_id`
   to build on another variant. Name the variant after what it holds:
   `outage_L1`, `redispatch_G2_-50`.
2. `set_working_variant("<purpose>")`.
3. Apply the change. Never edit `InitialState` for a what-if: it is the
   reference for every comparison.
4. `run_loadflow()`, then read with `variant_id="<purpose>"`.
5. When done, `set_working_variant` back to the variant the user was on, and
   `remove_variant("<purpose>")` unless the user wants to keep it. Removing the
   working variant switches back to `InitialState`.

## 3. Changes a variant does not isolate

Creating, removing or reconnecting equipment (`create_network_element(s)`,
`remove_network_elements`, `modify_network_topology`) changes the structure,
which every variant shares. Cloning a variant first protects nothing, so do
not present such a change as made "in a dedicated variant". Read the reference
results before the change; reloading the network is the only way back (see
the `pypowsybl-grid-extension` skill).

`modify_network` on a line's `r` or `x`, or on an HVDC line's `max_p`, also
changes every variant, `InitialState` included. Only the load-flow results stay
separate. For a what-if on one of them:

1. Note the old value and run `run_loadflow` on the reference variant.
2. Clone it, switch to the clone, change the value and run `run_loadflow`.
3. Compare the flows with `compare_variants`. Do not solve the reference again
   before that: it would use the new value too. The edited value itself never
   shows up as a difference.
4. Set the old value back, unless the user wants to keep the change, and run
   `run_loadflow` again.

## 4. Comparing two variants

`compare_variants(element_type, variant_a, variant_b)` diffs one element table
between two variants of the same network and returns `added`, `removed` and
`changed` with the old and new values (B against the reference A).

* Solve both variants with the same load-flow type first, or the flow and
  voltage columns compare nothing. Topology and setpoint diffs need no solve.
* Run it once per type that matters: `line`, `two_windings_transformer`,
  `switch`, `generator`, `load`. `bus` is refused.
* An outage shows up in `changed` (`connected1` true to false), never in
  `removed`: a variant does not change the equipment list.
* `column_types="non_numeric"` gives the status changes only, free of flow
  noise. `column_types="numeric"` with a larger `rtol` keeps the significant
  flow changes only (the default `rtol=1e-4` already hides solver noise).
* `conditions` scopes the comparison on fields that do not change between
  variants (`country`, `regionCvg`, `nominal_v`, `substation_id`,
  `voltage_level_id`), e.g.
  `[{"field": "nominal_v", "op": ">=", "value": 225}]`.
* For a large diff, pass `return_as="artifact_csv"`: one row per change.

For voltage violations, run `check_voltage_violations` in each variant and
compare the two lists: new ones, resolved ones.

Two networks (two dates, a forecast and a snapshot) are not variants:
`compare_variants` cannot pair them. Load each one with its own `network_id`
and read the same columns from both.
