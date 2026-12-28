### Grid extension plugin

A plugin shipped with [pypowsybl-mcp](../README.md) that **creates and removes network elements**: substations, voltage levels,
loads, generators, lines, transformers, limits, tap changers and the rest of what pypowsybl can create, with the
switching equipment they need. It also **changes how they are connected**: inserting a substation on a line, tapping
a line into another, coupling busbars. It serves long-term studies — connecting a datacenter, a plant or a new site,
developing the grid — and has no use in others, such as real-time studies, which is why it is a plugin rather than a
set of built-in tools.

[element_creation_and_removal.md](element_creation_and_removal.md) explains how it works.

---

#### Activation

The plugin is a module of the server, `pypowsybl_mcp/plugins/grid_extension/`, loaded through the standard mechanism of
[plugins.md](plugins.md): `pypowsybl-mcp` declares the entry point `grid_extension` in both `pypowsybl_mcp.plugins.v1`
(tools) and `pypowsybl_mcp.resources.v1` (skill).

- **Active by default.** Installing the server installs it, and the server loads it at startup:
  `Loaded plugin 'grid_extension'.`
- **Turned off** without uninstalling it, for a deployment that never builds equipment:

  ```bash
  MCP_DISABLED_PLUGINS=grid_extension pypowsybl-mcp
  ```

  The tools, the skill and the admin route below then all disappear, keeping the tool list a model sees smaller.

Once loaded, it adds:

| What                                   | Name                                                                                         |
|----------------------------------------|----------------------------------------------------------------------------------------------|
| Tools                                  | `describe_element_creation`, `create_network_element`, `create_network_elements`, `remove_network_elements`, `modify_network_topology` |
| Skill (resources and prompt)           | `pypowsybl-grid-extension` (`skill://pypowsybl-grid-extension/SKILL.md` and its `references/` files, listed by `skills/list`) |
| Admin route (token-protected)          | `GET /admin/creation-coverage` (see [monitoring.md](monitoring.md))               |

---

#### Tools

##### Creation

| Tool                        | Description                                                                                            |
|-----------------------------|----------------------------------------------------------------------------------------------------------|
| `describe_element_creation` | List the element types that can be created, or describe the attributes, rules and units of one of them. |
| `create_network_element`    | Create one element of any type from `element_type` and an `attributes` object.                          |
| `create_network_elements`   | Create several elements in one call, ordered so that containers come before what they contain.          |

One generic tool creates every element type. The attributes a type takes are read from the
installed `pypowsybl` (its own creation metadata), and a small declarative profile per type adds what that metadata does
not say: which attributes are required, their units and accepted values, and the conditional rules. The pypowsybl call
itself is observed too: an element connected to a bus goes through its bay helper, anything else through its
`Network.create_*` method, both found by watching what pypowsybl calls. Injections and branches go through the *bay* helpers, so the switching equipment the hosting
topology requires is built automatically and the caller only ever names a bus or busbar section.

The creatable types that have no profile yet are not refused: they are created **from their schema only**, through the
plain `Network.create_*` call. Attribute names and types are checked, everything else is left to pypowsybl, and no
switching equipment is built; `describe_element_creation` marks them `checked: schema only`. The tables at the end of
this page list which types fall in each group.

Since the arguments are an open object rather than a typed signature, three things replace the per-tool JSON schema: a
cheat sheet of the most-used types inlined in the tool description, `describe_element_creation` for everything else, and
**errors that carry the descriptor** — a rejected call comes back with the required attributes, units and accepted
values of that element type, so it can be corrected without a further lookup.
The three mutation tools answer in JSON with the same keys whatever the outcome — `success`, the ids created,
updated or removed, one entry per item, `errors` with a hint each, a one-line `message` and `loadflow_invalidated`.
[element_creation_and_removal.md](element_creation_and_removal.md) explains how creation and removal work, and the
replies in §10.

##### Removal

| Tool                      | Description                                                                                            |
|---------------------------|----------------------------------------------------------------------------------------------------------|
| `remove_network_elements` | Remove any elements by id: feeders go with their bays, voltage levels and substations cascade (opt-in). |

Removal is generic for the same reason creation is: an id is all it takes, the type is read from the network and the
matching pypowsybl removal is applied. Removing a voltage level or a substation requires `cascade=True`, since it also
deletes everything they contain (a voltage level holding no equipment, only its buses or busbar sections, needs no
confirmation); without it the tool reports what *would* be removed, including what lies beyond the
voltage level (branches, HVDC links with their far-end converter station, tie lines). Unlike `set_line_status`, a
removed element no longer exists in the network at all.

##### Topology

| Tool                      | Description                                                                                            |
|---------------------------|----------------------------------------------------------------------------------------------------------|
| `modify_network_topology` | Couple two busbars, insert a substation on a line, tap a line into another, replace a tee point, or revert a cut or a tap. |

One tool for pypowsybl's six topology modifications, named after them; the description lists each with its required
attributes, and a rejected call's hint gives the optional ones.
Before pypowsybl is called, the server checks what it would otherwise accept and get wrong: a position along the line
between 0 and 100 %, a busbar at the line's nominal voltage (a line cannot change voltage), lines and busbars that
exist, and the ids pypowsybl would derive for what it creates are free (on most of them pypowsybl fails, when taken,
after it has cut the line). A revert also removes the switches pypowsybl leaves with nothing behind them; in
bus/breaker, the empty bus they led to stays, since pypowsybl cannot remove a bus, and the reply names it. The reply has
the keys of the creation replies, with the switches built and removed; a failure lists whatever pypowsybl had already
changed. See §14 of [element_creation_and_removal.md](element_creation_and_removal.md).

---

#### Coverage of the pypowsybl creation API

The tables below are generated by `scripts/creation_coverage.py --write`, which also records them in
`pypowsybl_mcp/plugins/grid_extension/creation/coverage_snapshot.json`. The server compares the installed pypowsybl with that
snapshot at startup and disables any profile or topology operation that no longer matches; the report is on
`/admin/creation-coverage`.

<!-- begin generated creation coverage -->

Generated from the profiles and from pypowsybl `1.18.0` by `scripts/creation_coverage.py`.

**20 element types have a profile**: required attributes, units, accepted values and rules are checked, and injections and branches are created with their switching equipment.

| `element_type` | pypowsybl call behind it | What it is |
|----------------|--------------------------|------------|
| `battery` | `pp.network.create_battery_bay` | A storage unit: produces when target_p is positive, absorbs when negative. |
| `boundary_line` | `pp.network.create_boundary_line_bay` | A line to a point outside the modeled network (a border X-node), with the exchange at its far end. |
| `generator` | `pp.network.create_generator_bay` | A production unit: a plant, a wind or solar farm. |
| `ground` | `Network.create_grounds` | An earthing connection on a bus. |
| `hvdc_line` | `Network.create_hvdc_lines` | A DC link between two converter stations that already exist. |
| `lcc_converter_station` | `pp.network.create_lcc_converter_station_bay` | The AC end of a line-commutated HVDC link. |
| `line` | `pp.network.create_line_bays` | An AC line between two connection points, with a bay at each end. |
| `load` | `pp.network.create_load_bay` | A consumption point: a datacenter, a factory, an extra demand. |
| `loading_limits` | `Network.create_loading_limits` | The current (or power) ratings of a branch, without which it can never be overloaded. |
| `minmax_reactive_limits` | `Network.create_minmax_reactive_limits` | A constant reactive capability range for a generator, battery or converter. |
| `phase_tap_changer` | `Network.create_phase_tap_changers` | Active-power control on a two-windings transformer (phase shifter). |
| `ratio_tap_changer` | `Network.create_ratio_tap_changers` | Voltage regulation on a two-windings transformer (on-load tap changer). |
| `reactive_capability_curve_point` | `Network.create_curve_reactive_limits` | A reactive capability curve Q(P), as a list of points. |
| `shunt_compensator` | `pp.network.create_shunt_compensator_bay` | A capacitor bank (positive susceptance) or a reactor (negative). |
| `static_var_compensator` | `pp.network.create_static_var_compensator_bay` | Continuous reactive control between b_min and b_max. |
| `substation` | `Network.create_substations` | A geographical site holding voltage levels; no equipment of its own. |
| `tie_line` | `Network.create_tie_lines` | A line joining two boundary lines, typically across a border. |
| `two_windings_transformer` | `pp.network.create_2_windings_transformer_bays` | A transformer between two voltage levels of one substation. |
| `voltage_level` | `Network.create_voltage_levels`, `pp.network.create_voltage_level_topology` | The busbar system of a site at one nominal voltage, created with the connection points equipment attaches to. |
| `vsc_converter_station` | `pp.network.create_vsc_converter_station_bay` | The AC end of a voltage-source HVDC link. |

**10 element types have no profile and are created from their schema only**: attribute names and types are checked, the rest is left to pypowsybl, and no switching equipment is built.

| `element_type` | pypowsybl call behind it | What it is |
|----------------|--------------------------|------------|
| `area` | `Network.create_areas` | Create areas. |
| `area_boundaries` | `Network.create_areas_boundaries`, `Network.get_areas_boundaries` | Define boundaries of (existing) areas. |
| `area_voltage_levels` | `Network.create_areas_voltage_levels`, `Network.get_areas_voltage_levels` | Associate voltage levels to (existing) areas. |
| `bus` | `Network.create_buses` | Creates buses in bus-breaker voltage levels. |
| `busbar_section` | `Network.create_busbar_sections` | Creates bus bar sections. |
| `droop_curve_segment` | `Network.create_droop_curve_segments` | Creates AC/DC converter droop curve segments. |
| `internal_connection` | `Network.create_internal_connections` | Creates internal connections. |
| `overload_management_system` | `Network.create_overload_management_systems` | Create overload management systems. |
| `switch` | `Network.create_switches` | Creates switches. |
| `three_windings_transformer` | `Network.create_3_windings_transformers` | Creates three-winding transformers. |

**6 element types can be created by pypowsybl but are knowingly not offered**:

- `dc_ground`, `dc_line`, `dc_node`, `dc_switch`, `voltage_source_converter`: part of the detailed DC model (DC nodes and what connects to them): once one exists, every AC load flow fails until OpenLoadFlow's acDcNetwork parameter is set, which update_loadflow_params() cannot do, and the model then also needs a converter controlling the DC voltage (V_DC). Model an HVDC link with vsc_converter_station or lcc_converter_station and hvdc_line instead.
- `voltage_angle_limits`: a limit pypowsybl can create but not remove or update: once an element it names is removed or replaced (a removal, a cut, a tap), it points at a removed terminal and every AC load flow fails ('Cannot access bus of removed equipment') for the rest of the session. Elements named by a voltage angle limit loaded with a network cannot be removed or replaced for the same reason.

**1 element type expose creation metadata but no `Network.create_*` call**, so `create_network_element` does not support them yet:

```
alias
```

Giving a schema-only type a profile is an entry in `pypowsybl_mcp/plugins/grid_extension/creation/profiles.py`, not a new tool; the profile then takes over from the fallback.

**6 topology operations** are offered by `modify_network_topology`, each checked before pypowsybl applies it:

| `operation` | pypowsybl call behind it | What it does |
|-------------|--------------------------|--------------|
| `connect_voltage_level_on_line` | `pp.network.connect_voltage_level_on_line` | Cuts a line and connects both halves to a busbar: inserts a substation on the line. |
| `create_coupling_device` | `pp.network.create_coupling_device` | Couples two busbar sections (or buses) of one voltage level, with a breaker and its disconnectors. |
| `create_line_on_line` | `pp.network.create_line_on_line` | Taps a new line into an existing one: a tee point on the line, the new line running from it to a busbar. |
| `replace_tee_point_by_voltage_level_on_line` | `pp.network.replace_tee_point_by_voltage_level_on_line` | Replaces a tee point by a connection at a voltage level: the two line sections then end at its busbar, and the tapped branch goes. |
| `revert_connect_voltage_level_on_line` | `pp.network.revert_connect_voltage_level_on_line` | Merges two lines back into one at the voltage level they meet, undoing connect_voltage_level_on_line. |
| `revert_create_line_on_line` | `pp.network.revert_create_line_on_line` | Undoes a tee: merges the two line sections back into one and removes the tapped line. |

<!-- end generated creation coverage -->

---

#### Development

```bash
uv sync --all-extras                                    # installs the server, editable, with its entry points
uv run pytest tests/plugins/grid_extension              # the plugin's tests
uv run python scripts/creation_coverage.py --write      # after changing a profile or pypowsybl
uv run python scripts/creation_enums.py --check         # after upgrading pypowsybl: enum values vs powsybl-core
```

The enum check also runs in CI and in the Docker image build, and the offline part of it at server startup after a
pypowsybl upgrade; see §15 of [element_creation_and_removal.md](element_creation_and_removal.md). The whole upgrade
procedure is in [upgrading_pypowsybl.md](upgrading_pypowsybl.md).
