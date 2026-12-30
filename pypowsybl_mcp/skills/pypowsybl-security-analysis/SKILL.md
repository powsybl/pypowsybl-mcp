---
name: pypowsybl-security-analysis
description: How to run and read an N-1 security analysis with the PyPowsybl MCP server - choose the contingency set (auto_contingencies or a named list), filter the violations server-side, read post_contingency and ranked_violations, get the full table as a file, drill into one contingency in a variant, and check a remedial action (redispatch, taps, splitting a substation into two nodes) against a contingency. Use for "is the grid N-1 secure?", "which contingencies cause overloads?", "what happens if line X trips?", "does this action solve the N-1 overload?".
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
separately. They come back, with `new` false, under each contingency that makes
them worse: it does not cause them. An overload comes back only when its current
rises by more than 10 %: when it is not listed again, it can be relieved, unchanged
or up to 10 % worse. Never report it as solved by the contingency.

## 2. Choose the contingency set

* **A full N-1, or "every line above X kV"**: pass `auto_contingencies`, for
  example `{"element_type": "line", "min_nominal_voltage": 225}`. One element
  type per call: `line`, `two_windings_transformer`, `generator` or
  `hvdc_line`. Run it again for another type.
* **The N-1 of a country or of an RTE region**: add `country` or `regionCvg` to
  that filter, `{"element_type": "line", "min_nominal_voltage": 225,
  "regionCvg": "TOULOUSE"}`, whatever the number of elements. An element with one
  side in the region is kept. Every violation of the network is still reported,
  in the region or not. `region_ignorable` in `contingency_filter` means that the
  network has no regions: nothing was analyzed.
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
* **The contingencies that cause a violation** are those with a
  `new_violation_count` above 0, first in `top_violating_contingencies` and
  counted by `contingencies_with_new_violations`. Replay, list or fix these, not
  every one of `contingencies_with_violations`. In a file, keep the rows where
  `new` is true. A row with `new` false can still be worse than before the fault:
  compare its `value` with its `n_value`, and report a clear worsening apart.
* **`not_analyzed`** counts the contingencies left out of the analysis, most often
  because the element is not connected to the main grid. Give their number with
  the total when you state what was covered.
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

`get_outage_groups(["<element>"])` tells what the outage cuts off from the main
grid, with the load and generation lost, without a load flow. The security analysis
does not report it: a contingency without any violation can still lose a load.

For one contingency the user names, or one that clearly dominates (see the
`pypowsybl-variants` skill):

1. `get_working_variant()` names the variant the analysis ran on, `<base>`.
   `clone_variant("n1_<element>", base_variant_id="<base>")` (without it, the
   clone is a copy of `InitialState`), then `set_working_variant("n1_<element>")`.
2. Take the element out: `set_line_status("<id>", False)`, for a line or a
   transformer. The network needs no switch for that.
3. `run_loadflow()`.
4. `check_current_violations` with `limit_kind="permanent"`, then
   `"temporary"`, and `check_voltage_violations()`. Over its permanent limit but
   under the temporary one, a branch holds for a limited time only: say so. With
   `threshold_percent=90`, the first also lists the branches close to their limit.
5. `set_working_variant("<base>")`, and `remove_variant("n1_<element>")`
   unless the user wants to keep working from it.

**Replaying contingencies with the tap changers** (or any other control): same
steps for each one, with `update_loadflow_params(transformer_voltage_control_on=True)`
before the first and its former value set back after the last.

* A control that clears a high voltage can push another node, or another busbar of
  the same substation, under its low limit. After each `run_loadflow`, run
  `check_voltage_violations()` on the whole network, not only a read of the nodes
  that were in violation, and compare it with the violations of N.
* Report for each contingency what the control clears and what it creates, on both
  limits. A replay that creates a violation is not a success: name the node, its
  voltage and its limit in the answer, not only in a file.

## 6. Check a remedial action

Test it in its own variant. When it acts decides how:

* **Preventive** (in place before the fault): clone the base case, apply the
  action, then `run_security_analysis` on the contingency. The action must
  create no new violation in N either: read `pre_contingency` too.
* **Curative** (applied after the fault): clone the variant of section 5, where
  the element is already out, apply the action, then `run_loadflow` and the
  checks. Rank the levers with sensitivities computed there: the fault changes
  the flows, and sometimes the direction in which a lever helps. The temporary
  limits only give the time to act: once the action is applied, every branch must
  be back under its **permanent** limit. If one is not, the action is partial:
  give its loading on both limits, and do not call the action validated.

A case that does not converge validates nothing (section 4). Without any switch in
the network, a substation cannot be split: say so and go on with the other levers
(opening or closing a line, taps, redispatch), which need none.

### Splitting a substation into two nodes

Opening the coupler between two busbars splits a voltage level into two
electrical nodes, which redirects the flows.

1. `get_network_element_data(element_type="switch")`, filtered on
   `voltage_level_id`, gives the switches. The coupler is the breaker between
   two busbar sections, often named so. There may be several.
2. Choose what goes on each node. To move a feeder to the other busbar, close
   its disconnector on that busbar first, then open the one it leaves.
3. Open one coupler: `set_switch_status("<coupler>", True)`. Then read this
   voltage level with `element_type="bus"`, the `variant_id` and
   `main_component="none"` (by default, a node cut off from the main grid is left
   out). One more row than before confirms the split, and the bus ids of the
   lines, loads and generators tell which node each one is on. As many rows as
   before: another coupler still ties the busbars, open it too and count again.
   Do not open them all at once, which can make three nodes.
4. In the rows of the two nodes, `connected_component` and
   `synchronous_component` must be 0. Otherwise the split has cut a node off from
   the main grid, and `run_loadflow` can converge without mentioning it: the
   action is not valid. Then `run_loadflow()`.
5. Each node now has fewer lines. Run the security analysis on the contingencies
   around the substation, not only on the one to solve.

## 7. API questions

For security-analysis features the tool does not expose (other contingency
types, monitored elements, result fields), use
`get_online_resource(class_object="security")` (see the `pypowsybl-remote-resource`
skill). Do not rely on prior knowledge.
