# Element types beyond loads, lines and transformers

## Types with a profile

* `generator` -- `target_v` is in **kV**, not per-unit. A regulating unit with
  no reactive limits holds its setpoint with unlimited MVAr, which flatters a
  study: add `minmax_reactive_limits` or a
  `reactive_capability_curve_point` list.
* `battery` -- `min_p` defaults to `-max_p`, a symmetric charge/discharge range.
* `shunt_compensator` -- identical sections: `b_per_section` (and
  `max_section_count`); sections that differ: `sections` as a list of `{b, g}`,
  where each `b` is the total with that section and the ones before it in. For
  a bank rated Q MVAr at U kV, `b = Q / U^2`. Positive is a capacitor, negative
  a reactor.
* `static_var_compensator` -- continuous reactive control; there is no `OFF`
  mode in this pypowsybl version, use `regulating: false`.
* `hvdc_line` -- create the two `vsc_converter_station` (or
  `lcc_converter_station`) first, then the link naming them; one
  `create_network_elements` call does all three in the right order. Each
  station ends one HVDC line only: to carry more power between two stations
  already linked, raise the existing line's `max_p` with `modify_network`
  instead of adding a line.
* `boundary_line` -- the equivalent of what lies beyond a border: `p0`/`q0` is
  the exchange at its far end. Add a generation part (`min_p`, `max_p`,
  `target_p`, optionally regulating with `target_v`) when the outside can
  produce. Two boundary lines sharing a `pairing_key` can then be joined into a
  `tie_line`, in the same batch.

## Types without a profile

Some types -- `bus`, `busbar_section`, `switch`, `internal_connection`,
`three_windings_transformer`, the `area*` types -- have no profile. They are marked
`checked: schema only` in `describe_element_creation()` and created straight
from the pypowsybl schema:

* only attribute names and types are checked; required attributes, accepted
  values and topology rules are pypowsybl's, and its refusal comes back as is;
* **no switching equipment is built** and no connection point is resolved: give
  `voltage_level_id` with `bus_id` (bus/breaker) or `node` (node/breaker), the
  way pypowsybl takes them;
* a `switch` in a bus/breaker voltage level must name two buses of that voltage
  level (`bus1_id`, `bus2_id`); any other is refused before pypowsybl sees it,
  as pypowsybl would keep a broken switch under that id;
* a `busbar_section` cannot be added to a node/breaker voltage level created
  here, nor to any whose sections have a position: every later feeder bay in
  it would fail. Create the voltage level with the busbars and sections it
  needs (`aligned_buses_or_busbar_count`, `section_count`) instead;
* an `area_voltage_levels` or `area_boundaries` item adds one entry to the
  area, keeping the ones it has; a voltage level belongs to at most one area
  of each type;
* in a batch each one takes its place after what it names -- buses after
  their voltage level, switches after their buses, area boundaries after the
  equipment they name -- so they too can be listed in any order.

Prefer a profiled type whenever one does the job.

The detailed DC model -- `dc_node`, `dc_line`, `dc_ground`,
`voltage_source_converter` -- is not offered at all: once one of them exists,
every AC load flow fails until an OpenLoadFlow parameter (`acDcNetwork`) is set
that `update_loadflow_params()` cannot reach. Model an HVDC link with two
`vsc_converter_station` (or `lcc_converter_station`) and an `hvdc_line`.
