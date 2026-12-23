---
name: pypowsybl-security-analysis
description: How to run and read an N-1 security analysis with the PyPowsybl MCP server - choose the contingency set (auto_contingencies or a named list), filter the violations server-side, read post_contingency and ranked_violations, get the full table as a file, and drill into one contingency in a variant. Use for "is the grid N-1 secure?", "which contingencies cause overloads?", "what happens if line X trips?".
metadata:
  long_running: "true"
---

# Skill: running and reading a security analysis

`run_security_analysis` runs an AC N-1 analysis: it solves the N state itself,
then each single-element contingency. It uses pypowsybl's default
security-analysis provider and parameters, not the session's load-flow
settings (`get_loadflow_provider_info` does not apply to it).

## 1. Base case first

Run `run_loadflow()` on the working variant. If it does not converge, the N-1
cannot be assessed: report that and stop. Violations already present in N show
up in `pre_contingency`. They are N findings, not N-1 ones: report them
separately.

## 2. Choose the contingency set

* **A full N-1, or "every line above X kV"**: pass `auto_contingencies`, for
  example `{"element_type": "line", "min_nominal_voltage": 225}`. One element
  type per call: `line`, `two_windings_transformer`, `generator` or
  `hvdc_line`. Run it again for another type.
* **A short named list** (up to about 50 elements):
  `contingencies=[{"element_id": "L1", "contingency_id": "L1"}, ...]`.
* `create_contingencies_list` previews or counts a set. Do not copy a large
  list from it into `contingencies`: pass the same filter as
  `auto_contingencies` instead.

A branch is kept by a voltage filter on its higher nominal voltage, an HVDC
line on the AC side of its converter stations. Only single-element
contingencies exist; build an N-2 by hand (step 5 with two outages).

## 3. Run with server-side filters

```
run_security_analysis(
    auto_contingencies={"element_type": "line", "min_nominal_voltage": 63},
    limit_type="CURRENT",      # or "LOW_VOLTAGE,HIGH_VOLTAGE"
    top_violations=20,
)
```

* `limit_type` keeps one kind of violation: `"CURRENT"` for a thermal question,
  `"LOW_VOLTAGE,HIGH_VOLTAGE"` for a voltage one.
* `threshold_percent` keeps current violations above a loading. A violation
  is reported only once the element is over its limit, so every current
  violation is already above 100 %. A threshold of 100 or more isolates the
  serious ones (120, say). A value below 100 changes nothing: near-limit
  branches never appear in a security analysis. For those in N, use
  `check_current_violations(threshold_percent=90)`.

## 4. Read the answer

* **Contingencies without a solution first**: `post_contingency.not_converged`
  counts them, `not_converged_contingencies` names them (at most `top_k`). They
  have no violation listed because nothing could be computed, not because the
  grid holds. Never call them secure, nor a remedial action validated by them:
  report them as a possible voltage collapse, before the overloads.
* **Network-wide figures** come from `post_contingency`: `total_contingencies`,
  `contingencies_with_violations`, `total_violations` (after the filters),
  `violation_types_breakdown` and `all_violations_count` (before them). Never
  recount them from the ranked lists, which are capped.
* **`ranked_violations`** is the worst-first table across every contingency,
  with each element's loading and overload in percent. The worst is the
  furthest past its limit: for a low voltage, the lowest loading (75 % is worse
  than 99 %, and its overload is negative). A monitored element that appears
  under several contingencies is a structural weak point.
* The limit reported can be a temporary limit, not only the permanent one.
* An empty `ranked_violations` with violations still counted: the problems are
  voltage ones (or filtered out). Look at `violation_types_breakdown`.
* `mode="detail"` lists `contingencies_with_violations` (paginated with `limit`
  and `cursor`, capped by `detail_limit`). For a full study, pass
  `return_as="artifact_csv"`: every violation of every contingency goes to a
  file, one row per violation with its `contingency_id`, and the answer keeps
  the counts and a link.

## 5. Drill into one contingency

For one contingency the user names, or one that clearly dominates (see the
`pypowsybl-variants` skill):

1. `get_working_variant()` names the variant the analysis ran on, `<base>`.
   `clone_variant("n1_<element>", base_variant_id="<base>")` (without it, the
   clone is a copy of `InitialState`), then `set_working_variant("n1_<element>")`.
2. Take the element out: `set_line_status("<line>", False)` for a line. For a
   transformer, open its breakers with `set_switch_status`.
3. `run_loadflow()`.
4. `check_current_violations(limit_kind="temporary")` and
   `check_voltage_violations()`.
5. `set_working_variant("<base>")`, and `remove_variant("n1_<element>")`
   unless the user wants to keep working from it.

## 6. API questions

For security-analysis features the tool does not expose (other contingency
types, monitored elements, result fields), use
`get_online_resource(class_object="security")` (see the `pypowsybl-remote-resource`
skill). Do not rely on prior knowledge.
