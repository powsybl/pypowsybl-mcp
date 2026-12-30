---
name: pypowsybl-loadflow
description: How to run and read a load flow with the PyPowsybl MCP server - check the provider and parameters, run AC (DC only as a fallback), recover from a non-convergence, then find overloaded or near-limit branches, voltage violations and main transits server-side. Use for "run a load flow", "state of the grid", "any overloads or voltage problems?", "main flows", or before reading any flow or voltage.
---

# Skill: running and reading a load flow

## 1. Provider and parameters

1. `get_loadflow_provider_info()`: `session_provider` is the engine this session
   uses (an empty string means the system default). To change it,
   `set_loadflow_provider(name)`, then call `get_loadflow_provider_info()` again
   to confirm: a provider that rejects the session's parameters is not set.
2. `get_loadflow_params()` shows the session's parameters.
   `update_loadflow_params(...)` changes them. `restore_default_loadflow_param()`
   resets them all, and the provider too, to the server's configuration. When a call returns `provider_warnings` (parameters the provider
   ignores or replaces), mention them in the answer.

Only `run_loadflow`, `check_voltage_violations` and `check_current_violations`
use the session's provider and parameters. `run_security_analysis` and the
sensitivity tools run with pypowsybl's defaults. If the user changed the
parameters, say so when you report their results.

**Put back what you change.** A parameter changed for one study
(`transformer_voltage_control_on` to replay faults with the tap changers, say)
stays changed for every later load flow of the session. Note its value from
`get_loadflow_params()` first, set it back with `update_loadflow_params` once the
study is done, before the answer, and check it in `current_params`. Leave it changed
only if the user asked for the setting itself, and say so.

## 2. Run

* `run_loadflow()` runs an AC load flow on the working variant of the current
  network. Use `dc=True` only when the user asks for it, or as a fallback when
  AC does not converge and an active-power picture is enough. Say in the
  answer that the result is DC.
* A result is valid only when `converged` is true. If it is false, report
  `failed_components` and do not report flows. Then offer a retry:
  * `update_loadflow_params(voltage_init_mode="DC_VALUES")`;
  * a small island (behind an HVDC link, say) that fails on its own:
    `update_loadflow_params(component_mode="MAIN_SYNCHRONOUS")`;
  * to diagnose, `use_reactive_limits=False`.

  Afterwards, put back what you changed (section 1). Do not use
  `restore_default_loadflow_param()` for this: it would also discard the user's
  other parameters and provider.
* `run_loadflow` returns only 10 sample buses (`v_mag` in kV). They are not the
  voltage picture of the grid. Use the checks below.

## 3. Read the results server-side

Never fetch every element to filter it yourself. Ask the server for the rows
that matter:

| Question | Call |
| -------- | ---- |
| Overloaded branches in N | `check_current_violations()`. It solves a fresh AC load flow, checks lines and two- and three-winding transformers against their permanent limit, and lists them worst first |
| Near-limit branches | `check_current_violations(threshold_percent=90)` |
| Against the temporary limit | `check_current_violations(limit_kind="temporary")` |
| Voltage violations | `check_voltage_violations()`. Report `limit_source` (the network's own limits or the p.u. band) and `evaluated_buses` |
| Any other filter or sort | `get_network_element_data(element_type, conditions=[...], order_by=..., variant_id=<working variant>)` |
| Main transits | `get_top_active_power_transit_lines(k=10)` |

`check_current_violations` also returns `unrated`: branches that carry a
current on a terminal with no permanent limit. They are unmonitored, not safe;
report them as a coverage gap.

`get_network_element_data` never solves. It reads `InitialState` unless given
`variant_id`, and its flows are those of the last load flow on that variant.
When its answer carries a `reliability` field, run `run_loadflow` on that variant
and ask again:

* `STALE_LOADFLOW`: the variant was edited after its last load flow. The columns
  named in `warnings` are from before the edit; the others are current.
* `UNVERIFIED_LOADFLOW`: `conditions` or `order_by` use a flow or voltage field,
  and no load flow backs its values.

For example, lines above 90 % of their permanent limit, worst first:

```
get_network_element_data(element_type="line", variant_id="outage_L1",
    conditions=[{"field": "loading_percent", "op": ">=", "value": 90}],
    order_by="-loading_percent")
```

Scope a check with `min_nominal_voltage` / `max_nominal_voltage`, `country` or
`regionCvg`. On a large grid, pass `return_as="artifact_csv"` (or
`"artifact_json"`) to get every row as a download link instead of a long
answer.

**Balance and losses.** There is no balance tool. On a small grid, sum `p` over
`generator` and `load` rows of `get_network_element_data`; losses are
generation minus load. Terminal `p` follows the load sign convention, so a
producing generator has a negative `p`. On a large grid, skip it and say so.

## 4. After any change

Every tool that edits the network (`modify_network`, `set_line_status`,
`set_switch_status`, `set_tap_position`, the creation, removal and topology
tools) clears the cached load-flow results, and so does `set_working_variant`.
Run `run_loadflow` again before reading a flow or a voltage. `list_networks`
marks a network whose results are current with `[LF✓]`.
