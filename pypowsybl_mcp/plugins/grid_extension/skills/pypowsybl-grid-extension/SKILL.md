---
name: pypowsybl-grid-extension
description: How to add equipment to a network with create_network_element / create_network_elements (substations, voltage levels, loads, generators, batteries, shunts, SVCs, lines, transformers, HVDC links, operational limits, reactive limits, tap changers), how to remove it again with remove_network_elements, how to insert a substation on an existing line, tap a line or couple busbars with modify_network_topology, and how to run a connection study - for instance connecting a new datacenter to the grid. Use when asked to connect, add, attach or build a new load, new generation, storage, compensation, a new site, a line or a transformer, to rate a branch or add a tap changer, to remove, delete or retire an element, to cut a line into a new substation (loop-in / insertion), tap a line (tee connection), couple two busbars or undo those, or when a creation call answered that a bus or busbar section could not be used.
---

# Skill: extending a grid and running a connection study

Five tools cover every element type and the topology around them:

| Tool | What it does |
| ---- | ------------ |
| `describe_element_creation(element_type)` | What a type needs: required attributes, units, accepted values, rules, guidance. With no argument, the list of creatable types |
| `create_network_element(element_type, attributes)` | Creates one element |
| `create_network_elements(items)` | Creates several in one call, ordered so containers come before what they contain |
| `remove_network_elements(element_ids)` | The inverse: removes elements of any type by id |
| `modify_network_topology(operation, attributes)` | Reconnects existing lines: inserts a substation on a line, taps a line into another, couples busbars, and reverts those |

The attributes of each type are read from the installed pypowsybl, so
`describe_element_creation` is the truth of the running version. **Errors carry
that description**: a rejected call comes back with the required attributes,
their units and the accepted values, so read the error rather than guessing
twice.

## Files to read when the task needs them

This page covers the rules for every task and the most common one, a new site on
its own line. Read the file for the task **before** the first call it describes:

| Task | File |
| ---- | ---- |
| Connect at another voltage, create a transformer, rate it, add a tap changer | `references/transformers.md` |
| Create a generator, battery, shunt, SVC, HVDC link, boundary or tie line, or a type without a profile (bus, busbar section, switch, three-windings transformer, area) | `references/element-types.md` |
| Insert a substation on a line, tap a line, couple busbars, or undo those | `references/topology.md` |
| Remove or replace anything | `references/removal.md` |

They are files of this skill, also served as resources:
`skill://pypowsybl-grid-extension/references/removal.md`.

## Never build or delete equipment on your own initiative

**These tools change the structure of the grid model, so they are only ever
called when the user explicitly asked for that change.** Adding a load, a
generator, a line, a transformer or a substation -- or removing any of them --
must correspond to a request the user actually made, in their own words:
"connect this datacenter", "add a second circuit", "what if we build a plant
here", "remove that line from the model".

They are **long-term study tools**: connection studies, network development and
planning scenarios, "what would we have to build" questions. They are **not** a
way to make a case behave better:

* Never create generation, a line or a transformer to fix a constraint, an
  overload, a voltage violation or a non-convergent load flow. A constraint on
  a real-time or operational case is a **result**, and it is reported as such --
  the remedial actions available there are the operational ones
  (`modify_network` to redispatch, `set_line_status` / `set_switch_status` for
  topology, `set_tap_position` for taps), never building new equipment.
* Never delete an element to make a violation, an overload or a divergence go
  away, and never "clean up" a network by removing what looks unused.
* Never invent equipment to complete a network that looks incomplete: report
  what is missing instead.

If extending or reducing the grid looks like the answer to the question and the
user did not ask for it, say so and ask -- describing what you would build or
remove -- rather than doing it.

## The one rule about connection points

Equipment is never attached to a voltage level, it is attached to a **bus or
busbar section**, named in `bus_or_busbar_section_id` (or `..._id_1` / `..._id_2`
for a line or a transformer). Only one family of ids works:

* **`NODE_BREAKER` voltage level** -> a **busbar section** id
  (`get_network_element_data(element_type='busbar_section')`).
* **`BUS_BREAKER` voltage level** -> a **configured bus** id, i.e. a bus of the
  bus/breaker view
  (`get_network_element_data(element_type='bus_from_bus_breaker_view')`).

The bus ids that appear in load-flow results, in `check_voltage_violations` or
in `get_network_element_data(element_type='bus')` belong to the **bus view**.
They are computed from the topology (`VL1_0`, `S1VL2_0`, ...) and **cannot host
an element**. On an IEEE test case, `VL1_0` is a bus-view bus while `B1` is the
configured bus to connect to. When a creation is rejected for this reason the
message lists the ids that would have worked in that voltage level -- use them.

You never pass a `node` number, a `voltage_level_id` or a feeder position for an
injection: the bay that attaches it is built for the topology of the hosting
voltage level, and the engine fills those in. Passing them is an error.

Attachments -- `loading_limits`, `minmax_reactive_limits`,
`reactive_capability_curve_point`, `ratio_tap_changer`, `phase_tap_changer` --
are addressed by the id of the element they attach to, as `element_id`.

## Workflow: connecting a new datacenter

A 300 MW datacenter connected to a 135 kV grid, in one call:

```json
create_network_elements(items=[
  {"element_type": "substation", "id": "SUB_DC", "country": "FR"},
  {"element_type": "voltage_level", "id": "VL_DC", "substation_id": "SUB_DC",
   "nominal_v": 135.0, "low_voltage_limit": 128.0, "high_voltage_limit": 145.0},
  {"element_type": "load", "id": "DATACENTER",
   "bus_or_busbar_section_id": "VL_DC_1_1", "p0": 300.0, "q0": 60.0},
  {"element_type": "line", "id": "LINE_B4_DC", "bus_or_busbar_section_id_1": "B4",
   "bus_or_busbar_section_id_2": "VL_DC_1_1", "r": 0.5, "x": 5.0},
  {"element_type": "loading_limits", "element_id": "LINE_B4_DC",
   "permanent_limit": 800.0}
])
```

Around it:

1. `get_network_info()` and `run_loadflow()` **before** the extension, so the
   impact can be attributed to it.
2. The call above. Items may be listed in any order. A new voltage level
   generates its connection points and the reply gives their ids
   (`VL_DC_1_1` here) -- the pattern is `<voltage level>_<busbar>_<section>`, and
   later items in the same call can reference them. With several busbars
   (`aligned_buses_or_busbar_count` above 1) they come **uncoupled**: each busbar
   is a separate node, and equipment on busbar 2 is cut off from a line arriving
   on busbar 1. The reply says so in `notes`; couple them with
   `create_coupling_device` (`references/topology.md`) when they should work as one node.
3. `run_loadflow()` -- does it still converge?
4. `check_current_violations()` and `check_voltage_violations()` -- acceptable in N?
5. `run_security_analysis()` -- still acceptable after an N-1?
   `set_line_status('LINE_B4_DC', False)` checks the site is not left alone on a
   single circuit.
6. `visualize_network()` or `plot_substation_single_line_diagram('SUB_DC')` to
   show it, `export_network()` to keep it.

Choosing values: `q0` around `0.2 * p0` is a 0.98 power factor; copy `r`/`x`
from a comparable existing line (`get_network_element_data(element_type='line')`)
rather than inventing them -- at 400 kV, r ~ 0.03 Ohm/km and x ~ 0.3 Ohm/km.

**Do not skip the limits.** A branch with no operational limits can never be
reported as overloaded: it is invisible to `check_current_violations()`, to
`loading_percent` and to the current-limit violations of a security analysis, so
without them steps 4 and 5 conclude nothing about the new line.

## Before removing anything

Removal is **not undoable** in the session, and `clone_variant()` does not protect
from it: call `duplicate_session()` first, or reload the file afterwards. To take
a line out for a study, open it with `set_line_status(line_id, False)` instead. A
voltage level or a substation takes everything it contains with it: show the user
what the refusal lists before passing `cascade=True`. The rest is in
`references/removal.md`.

## Practical notes

* Every creation, removal and topology change that changes the network clears the cached
  load-flow results: re-run `run_loadflow()` before reading any flow or voltage.
  A rejected call leaves them in place.
* Ids must be free across the whole network, whatever the element type.
* `create_network_elements` checks every item against its schema before creating
  anything -- attribute names, required attributes, types, accepted values and
  table rows such as tap-changer steps, and ids used twice in the batch (an
  element and its limits or tap changers share an id, which is fine) -- so such a
  mistake leaves the network untouched. A failure that only the
  network can detect (an id already in the network, a connection point that does not
  exist) stops the batch there; the reply says how far it got (`stopped_at`,
  and the `status` of each item).
* Everything happens in memory. `export_network()` saves the extended grid.
* `describe_element_creation()` with no argument lists every type that can be
  created. If a type is not there, say so instead of inventing an
  `element_type`; `generate_python_script()` can produce pypowsybl code for what
  the server does not expose. `docs/grid_extension.md` carries
  the full supported / not-supported table.
* Whether a regulating tap changer or SVC is actually simulated depends on the
  load-flow parameters (transformer voltage control, phase shifter regulation,
  see `get_loadflow_params()`).
