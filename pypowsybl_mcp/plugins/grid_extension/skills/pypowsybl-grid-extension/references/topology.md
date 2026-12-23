# Changing how lines and busbars are connected

## Inserting a substation on an existing line

When a new site is connected **on** an existing line rather than by a new line
to an existing substation (a "loop-in"), build the
substation and its voltage level, at the line's nominal voltage, with
`create_network_elements`, then cut the line at its busbar:

```
modify_network_topology("connect_voltage_level_on_line",
    {"bbs_or_bus_id": "VL_NEW_1_1", "line_id": "LINE_A_B",
     "position_percent": 30})
```

* The line is replaced by `LINE_A_B_1` (from its side 1 to the new busbar) and
  `LINE_A_B_2` (from the busbar to side 2), unless `line1_id` / `line2_id` name
  them; its impedance is split at `position_percent` (from side 1, 50 by
  default) and its limits are copied to both halves.
* **A line cannot change voltage**: a busbar at another nominal voltage is
  refused. Connect at another voltage with a transformer: see
  `references/transformers.md`.
* A **tee connection** -- a new line tapped from a point along the existing
  one, without a substation there -- is `create_line_on_line`, with the new
  line's `new_line_id`, `new_line_r` and `new_line_x`. The tapped line has **no
  limits**: rate it with `loading_limits`. A tee can later become a real
  connection with `replace_tee_point_by_voltage_level_on_line`.
* `create_coupling_device` couples two busbars of one voltage level, with a
  breaker and its disconnectors. A new voltage level with N busbars needs N-1
  of them -- busbar 1 to each other one, in any one section, since the sections
  along a busbar are already joined.
* `revert_connect_voltage_level_on_line` and `revert_create_line_on_line` merge
  the halves back into one line; the switches left without equipment are
  removed with them. If that empties a voltage level, pypowsybl removes it and
  its substation, and the reply says so in `notes`. In a bus/breaker voltage
  level, pypowsybl cannot remove the bus it created for a cut or a tap: it
  stays, empty, and a line tapped there and reverted cannot be tapped there
  again (the bus is named after the line).
* If pypowsybl fails part way, the failure reply lists in `created_ids` and
  `removed_ids` what it had already changed: check those before going on.

The same rule applies as for building: only when the user asked for this
change. Opening a line is `set_line_status`, and switching busbars apart is
`set_switch_status`; neither is a topology modification.
