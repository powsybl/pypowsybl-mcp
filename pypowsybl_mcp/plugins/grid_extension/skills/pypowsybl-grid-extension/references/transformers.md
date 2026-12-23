# Connecting a site at another voltage

A transformer links two voltages, and powsybl only accepts one **inside a single
substation**, so the site has two voltage levels in the same substation:

```json
create_network_elements(items=[
  {"element_type": "substation", "id": "SUB_DC", "country": "FR"},
  {"element_type": "voltage_level", "id": "VL_135", "substation_id": "SUB_DC",
   "nominal_v": 135.0},
  {"element_type": "voltage_level", "id": "VL_63", "substation_id": "SUB_DC",
   "nominal_v": 63.0},
  {"element_type": "two_windings_transformer", "id": "TR_DC",
   "bus_or_busbar_section_id_1": "VL_135_1_1",
   "bus_or_busbar_section_id_2": "VL_63_1_1", "r": 0.05, "x": 1.2,
   "rated_s": 400.0},
  {"element_type": "load", "id": "DATACENTER",
   "bus_or_busbar_section_id": "VL_63_1_1", "p0": 100.0, "q0": 20.0},
  {"element_type": "line", "id": "LINE_B4_DC", "bus_or_busbar_section_id_1": "B4",
   "bus_or_busbar_section_id_2": "VL_135_1_1", "r": 0.5, "x": 5.0},
  {"element_type": "loading_limits", "element_id": "TR_DC",
   "permanent_limit": 1800.0},
  {"element_type": "ratio_tap_changer", "element_id": "TR_DC",
   "regulating": true, "target_v": 63.0}
])
```

`rated_u1` / `rated_u2` default to the nominal voltages of the two ends, which is
what sets the ratio. `r` and `x` are in ohms **referred to side 2**, so `x` is
roughly `usc% / 100 * rated_u2^2 / rated_s`: 1.2 Ohm for the 400 MVA, 12 %
transformer above, whose side 2 is at 63 kV. Its limits rate side ONE in amps
(1800 A at 135 kV, about the 400 MVA rating), which is what `loading_limits`
does when no `side` is given: the overload checks derive side TWO from the ratio.
Side ONE is the `voltage_level1_id` end -- here `bus_or_busbar_section_id_1`,
the 135 kV one -- but on an existing transformer it is not always the
high-voltage end: on many grids side 1 is high voltage and the ratings are
given for the low-voltage winding. Amps belong to the winding they were rated
on, so read `voltage_level1_id` / `voltage_level2_id` with
`get_network_element_data(element_type='two_windings_transformer')` first, and
pass `side='TWO'` for amps of the `voltage_level2_id` end.
`side='BOTH'` is refused on a transformer, as the same amps on the 63 kV winding
would report it overloaded at a fraction of its rating; a three-windings
transformer takes one call per leg (`side` ONE, TWO or THREE). A
created transformer has **no tap changer** until a `ratio_tap_changer` (voltage)
or `phase_tap_changer` (active power) is added, and until then
`set_tap_position()` has nothing to move. Their steps are generated as a ladder
(+/-10% over 17 positions, or +/-10 degrees), starting on the neutral middle
step; pass `steps` explicitly to describe them yourself. A transformer can have
both, but **only one may regulate**: a regulating one is refused while the other
regulates. To hand the regulation over, create the regulating one again with
`regulating: false` first.
