#  Copyright (c) 2026, RTE (http://www.rte-france.com)
#  This Source Code Form is subject to the terms of the Mozilla Public
#  License, v. 2.0. If a copy of the MPL was not distributed with this
#  file, You can obtain one at http://mozilla.org/MPL/2.0/.
#  SPDX-License-Identifier: MPL-2.0

"""Constraints a creation must satisfy, expressed as data.

These are the checks the pypowsybl metadata cannot express: a field required
only under a condition, an ordering between three values, a reactance that must
not be zero. Each rule names the fields it touches, so a test can verify that
they still exist in the introspected schema, and each one can describe itself,
so ``describe_element_creation`` explains the constraint before it is hit
rather than only when it fails.

Rules run after defaults and derivations, on the fully assembled attributes.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import pairwise

from pypowsybl_mcp.plugins.grid_extension.creation.context import (
    BUS_BREAKER,
    CreationContext,
    CreationError,
    with_article,
)


def _entries(count: int) -> str:
    return f"{count} entry" if count == 1 else f"{count} entries"


class Rule:
    """Base class: a constraint over the attributes of one creation."""

    #: attribute names the rule refers to, checked against the schema by a test
    fields: tuple[str, ...] = ()
    #: whether the rule reads the network or the connection points; the others
    #: also run in the pre-check of a batch, before anything is created
    needs_network: bool = False

    def describe(self) -> str:  # pragma: no cover - overridden everywhere
        raise NotImplementedError

    def apply(self, context: CreationContext) -> None:  # pragma: no cover
        raise NotImplementedError


@dataclass(frozen=True)
class RequiredIf(Rule):
    """``field`` must be given when ``when`` is true."""

    field: str
    when: str
    because: str = ""

    @property
    def fields(self) -> tuple[str, ...]:
        return (self.field, self.when)

    def describe(self) -> str:
        return f"'{self.field}' is required when '{self.when}' is true{self._why()}"

    def _why(self) -> str:
        return f" ({self.because})" if self.because else ""

    def apply(self, context: CreationContext) -> None:
        if context.truthy(self.when) and not context.has(self.field):
            raise CreationError(
                f"'{self.field}' is required when '{self.when}' is true{self._why()}"
            )


@dataclass(frozen=True)
class DefaultUnless(Rule):
    """Give ``field`` a value when it is missing and ``unless`` is false."""

    field: str
    value: object
    unless: str

    @property
    def fields(self) -> tuple[str, ...]:
        return (self.field, self.unless)

    def describe(self) -> str:
        return f"'{self.field}' defaults to {self.value} when '{self.unless}' is false"

    def apply(self, context: CreationContext) -> None:
        if not context.truthy(self.unless) and not context.has(self.field):
            context.attributes[self.field] = self.value


@dataclass(frozen=True)
class Ordered(Rule):
    """Values must be non-decreasing, e.g. ``min_p <= target_p <= max_p``."""

    names: tuple[str, ...]

    @property
    def fields(self) -> tuple[str, ...]:
        return self.names

    def describe(self) -> str:
        return " <= ".join(f"'{name}'" for name in self.names)

    def apply(self, context: CreationContext) -> None:
        given = [
            (name, context.attributes[name]) for name in self.names if context.has(name)
        ]
        for (low_name, low), (high_name, high) in pairwise(given):
            if low > high:
                raise CreationError(
                    f"'{low_name}' ({low}) must not be greater than "
                    f"'{high_name}' ({high}): "
                    + " <= ".join(f"'{name}'" for name in self.names)
                    + " is required"
                )


@dataclass(frozen=True)
class NonZero(Rule):
    """A value that would make the load flow singular."""

    field: str
    because: str = ""

    @property
    def fields(self) -> tuple[str, ...]:
        return (self.field,)

    def describe(self) -> str:
        return f"'{self.field}' must not be 0{self._why()}"

    def _why(self) -> str:
        return f" ({self.because})" if self.because else ""

    def apply(self, context: CreationContext) -> None:
        if context.has(self.field) and context.attributes[self.field] == 0:
            raise CreationError(f"'{self.field}' must not be 0{self._why()}")


@dataclass(frozen=True)
class Positive(Rule):
    """A value that only makes sense above zero."""

    field: str

    @property
    def fields(self) -> tuple[str, ...]:
        return (self.field,)

    def describe(self) -> str:
        return f"'{self.field}' must be positive"

    def apply(self, context: CreationContext) -> None:
        if context.has(self.field) and context.attributes[self.field] <= 0:
            raise CreationError(
                f"'{self.field}' must be positive, got {context.attributes[self.field]}"
            )


@dataclass(frozen=True)
class AtLeast(Rule):
    """An integer count with a floor, e.g. at least one busbar."""

    field: str
    minimum: int

    @property
    def fields(self) -> tuple[str, ...]:
        return (self.field,)

    def describe(self) -> str:
        return f"'{self.field}' must be at least {self.minimum}"

    def apply(self, context: CreationContext) -> None:
        if context.has(self.field) and context.attributes[self.field] < self.minimum:
            raise CreationError(
                f"'{self.field}' must be at least {self.minimum}, got "
                f"{context.attributes[self.field]}"
            )


@dataclass(frozen=True)
class AtMost(Rule):
    """A value bounded by another attribute, e.g. sections in service."""

    field: str
    bound: str

    @property
    def fields(self) -> tuple[str, ...]:
        return (self.field, self.bound)

    def describe(self) -> str:
        return f"'{self.field}' must not exceed '{self.bound}'"

    def apply(self, context: CreationContext) -> None:
        if (
            context.has(self.field)
            and context.has(self.bound)
            and context.attributes[self.field] > context.attributes[self.bound]
        ):
            raise CreationError(
                f"'{self.field}' ({context.attributes[self.field]}) must not "
                f"exceed '{self.bound}' ({context.attributes[self.bound]})"
            )


class DistinctEnds(Rule):
    """The two ends of a branch must be two different connection points."""

    fields: tuple[str, ...] = ()
    needs_network = True

    def describe(self) -> str:
        return "the two ends must be distinct connection points"

    def apply(self, context: CreationContext) -> None:
        side1, side2 = context.connection(0), context.connection(1)
        if side1 is not None and side2 is not None and side1.id == side2.id:
            raise CreationError(
                f"Both ends point at '{side1.id}': a branch must connect two "
                "distinct connection points"
            )


class SameSubstation(Rule):
    """Both ends must sit in one substation, as powsybl requires for a transformer."""

    fields: tuple[str, ...] = ()
    needs_network = True

    def describe(self) -> str:
        return "both ends must belong to voltage levels of the same substation"

    def apply(self, context: CreationContext) -> None:
        side1, side2 = context.connection(0), context.connection(1)
        if side1 is None or side2 is None:
            return
        if side1.substation_id != side2.substation_id:
            raise CreationError(
                f"A two-windings transformer must stay inside one substation, but "
                f"'{side1.voltage_level_id}' belongs to '{side1.substation_id}' and "
                f"'{side2.voltage_level_id}' to '{side2.substation_id}'. Create both "
                "voltage levels in the same substation, or connect the two "
                "substations with a line"
            )


@dataclass(frozen=True)
class OneRegulatingTapChanger(Rule):
    """powsybl lets only one tap changer of a transformer regulate.

    pypowsybl checks it only after adding the tap changer, and leaves it in the
    network when it refuses: OpenLoadFlow then fails on that transformer
    ("Voltage and phase control on same branch is not yet supported"). Checked
    here, before anything is created.
    """

    other: str

    needs_network = True

    @property
    def fields(self) -> tuple[str, ...]:
        return ("regulating",)

    def describe(self) -> str:
        return (
            f"'regulating' cannot be true while the {self.other} of the same "
            "transformer regulates: only one tap changer of a transformer may"
        )

    def apply(self, context: CreationContext) -> None:
        if not context.attributes.get("regulating"):
            return
        table = {
            "phase_tap_changer": context.network.get_phase_tap_changers,
            "ratio_tap_changer": context.network.get_ratio_tap_changers,
        }[self.other]()
        if context.element_id not in table.index:
            return
        if not bool(table.loc[context.element_id, "regulating"]):
            return
        raise CreationError(
            f"'{context.element_id}' already has a regulating {self.other}, and "
            "powsybl lets only one tap changer of a transformer regulate "
            "(OpenLoadFlow cannot solve voltage and phase control on one branch "
            f"either). Create this {context.element_type} with regulating=false, "
            f"or first create the {self.other} again with regulating=false to hand "
            "the regulation over",
            hint={"regulating": False},
        )


@dataclass(frozen=True)
class BusesInVoltageLevel(Rule):
    """The buses an element names must belong to its bus/breaker voltage level.

    pypowsybl registers a switch's id before it looks its buses up, and keeps
    it when a bus is not found: the id can then be neither reused nor removed,
    and get_switches(all_attributes=True) fails. Checked here, before anything
    is created. A voltage level that does not exist, or a node/breaker one, is
    left to pypowsybl, which refuses those cleanly.
    """

    level: str
    buses: tuple[str, ...]

    needs_network = True

    @property
    def fields(self) -> tuple[str, ...]:
        return (self.level, *self.buses)

    def describe(self) -> str:
        return (
            f"{', '.join(repr(bus) for bus in self.buses)} must be buses of the "
            f"bus/breaker voltage level '{self.level}'"
        )

    def apply(self, context: CreationContext) -> None:
        level = context.attributes.get(self.level)
        given = [
            (name, context.attributes[name])
            for name in self.buses
            if context.attributes.get(name)
        ]
        if not level or not given:
            return
        levels = context.network.get_voltage_levels(all_attributes=True)
        if (
            level not in levels.index
            or levels.loc[level, "topology_kind"] != BUS_BREAKER
        ):
            return
        known = list(context.network.get_bus_breaker_topology(level).buses.index)
        for name, bus in given:
            if bus not in known:
                raise CreationError(
                    f"'{name}' is '{bus}', which is not a bus of voltage level "
                    f"'{level}': {with_article(context.element_type)} joins buses "
                    f"of its own voltage level. Buses of '{level}': "
                    + ", ".join(known[:20])
                    + (f" (and {len(known) - 20} more)" if len(known) > 20 else ""),
                    hint={name: known[:20]},
                )


@dataclass(frozen=True)
class NoSectionAmongPlacedOnes(Rule):
    """No busbar section where the voltage level's sections have a position.

    The feeder bay helpers read the position of every section of a voltage
    level whose sections have one, and fail with a bare NullPointerException on
    a section without: every later load, generator or line there would fail. A
    section created here has none, as its position is a separate extension
    (busbarSectionPosition) this tool does not create. A voltage level whose
    sections have no position at all, as in many grid files, works without.
    """

    level: str

    needs_network = True

    @property
    def fields(self) -> tuple[str, ...]:
        return (self.level,)

    def describe(self) -> str:
        return (
            f"the voltage level '{self.level}' must not lay out its busbar sections "
            "by position, as every node/breaker voltage level created here does"
        )

    def apply(self, context: CreationContext) -> None:
        level = context.attributes.get(self.level)
        if not level:
            return
        network = context.network
        sections = network.get_busbar_sections(attributes=["voltage_level_id"])
        names = sections.index[sections["voltage_level_id"] == level]
        positions = network.get_extensions("busbarSectionPosition")
        if not len(names) or positions.empty or not positions.index.isin(names).any():
            return
        raise CreationError(
            f"'{level}' lays out its busbar sections by position (busbar and "
            "section index), as every node/breaker voltage level created here "
            "does, and a section created here has none: every later feeder bay in "
            "the voltage level would then fail. "
            "Create the voltage level with the busbars and sections it needs "
            "instead (aligned_buses_or_busbar_count, section_count), or connect "
            "the equipment to one of its existing sections: "
            + ", ".join(list(names)[:20])
            + "."
        )


@dataclass(frozen=True)
class OneAreaPerType(Rule):
    """A voltage level belongs to at most one area of each type.

    pypowsybl refuses a second one, but only after listing the voltage level in
    the new area, which it then belongs to twice. Checked here, before anything
    is changed. The area is the element's own id.
    """

    level: str

    needs_network = True

    @property
    def fields(self) -> tuple[str, ...]:
        return (self.level,)

    def describe(self) -> str:
        return (
            f"'{self.level}' must not already be in another area of the same type "
            "as this one"
        )

    def apply(self, context: CreationContext) -> None:
        area = context.element_id
        level = context.attributes.get(self.level)
        if not area or not level:
            return
        areas = context.network.get_areas(attributes=["area_type"])
        if area not in areas.index:
            return
        kind = areas.loc[area, "area_type"]
        members = context.network.get_areas_voltage_levels()
        holders = [
            holder
            for holder in members.index[members["voltage_level_id"] == level]
            if holder != area and areas.loc[holder, "area_type"] == kind
        ]
        if holders:
            raise CreationError(
                f"Voltage level '{level}' is already in area '{holders[0]}', of the "
                f"same type '{kind}' as '{area}': a voltage level belongs to at "
                "most one area of each type, so put it in an area of another type."
            )


@dataclass(frozen=True)
class FreeConverterStations(Rule):
    """An HVDC line joins two distinct converter stations of one kind, free of any other line.

    pypowsybl accepts the same station at both ends, a VSC station facing an
    LCC one, and a station that already ends another line, which then points
    at the new line only: the old one keeps a station that no longer knows it.
    """

    station1: str
    station2: str

    needs_network = True

    @property
    def fields(self) -> tuple[str, ...]:
        return (self.station1, self.station2)

    def describe(self) -> str:
        return (
            f"'{self.station1}' and '{self.station2}' must be two distinct converter "
            "stations of the same kind (both VSC or both LCC), neither of them "
            "already at an end of another HVDC line"
        )

    def apply(self, context: CreationContext) -> None:
        first = context.attributes.get(self.station1)
        second = context.attributes.get(self.station2)
        if not first or not second:
            return
        if first == second:
            raise CreationError(
                f"Both ends name converter station '{first}': an HVDC line joins two "
                "distinct converter stations"
            )
        network = context.network
        kinds = {
            station: kind
            for kind, table in (
                ("a voltage-source (VSC)", network.get_vsc_converter_stations()),
                ("a line-commutated (LCC)", network.get_lcc_converter_stations()),
            )
            for station in table.index
            if station in (first, second)
        }
        if len(kinds) == 2 and kinds[first] != kinds[second]:
            raise CreationError(
                f"'{first}' is {kinds[first]} converter station and '{second}' "
                f"{kinds[second]} one: an HVDC line joins two stations of the same "
                "kind"
            )
        lines = network.get_hvdc_lines(
            attributes=[self.station1, self.station2, "max_p"]
        )
        lines = lines[lines.index != context.element_id]
        ends = lines[self.station1].to_numpy(), lines[self.station2].to_numpy()
        same_pair = lines[
            ((ends[0] == first) & (ends[1] == second))
            | ((ends[0] == second) & (ends[1] == first))
        ]
        if not same_pair.empty:
            line = same_pair.index[0]
            raise CreationError(
                f"HVDC line '{line}' already joins '{first}' and '{second}', with "
                f"max_p {same_pair.loc[line, 'max_p']:g} MW. A converter station ends "
                "one HVDC line only: to carry more power between these stations, "
                f"raise the max_p of '{line}' with modify_network(element_type="
                f"'hvdc_line', element_id='{line}', parameter='max_p'), or create "
                "two new converter stations for a second link"
            )
        for station in (first, second):
            used = lines.index[(ends[0] == station) | (ends[1] == station)]
            if len(used):
                raise CreationError(
                    f"Converter station '{station}' already ends HVDC line "
                    f"'{used[0]}': a converter station ends one HVDC line only. "
                    "Create a new converter station for this link"
                )


class BusBreakerOnly(Rule):
    """The element has no bay creation upstream, so it needs a configured bus."""

    fields: tuple[str, ...] = ()
    needs_network = True

    def describe(self) -> str:
        return "only bus/breaker voltage levels are supported for this element type"

    def apply(self, context: CreationContext) -> None:
        point = context.connection(0)
        if point is not None and point.is_node_breaker:
            raise CreationError(
                f"Voltage level '{point.voltage_level_id}' is in "
                f"{point.topology_kind} topology, and pypowsybl provides no bay "
                f"creation for {with_article(context.element_type)}: it can only be "
                "created on "
                f"a bus of a {BUS_BREAKER} voltage level. Use "
                "generate_python_script() to build it with its own switching "
                "equipment"
            )


@dataclass(frozen=True)
class WarnIfDifferent(Rule):
    """Not an error: note it in the report when the two ends differ."""

    what: str
    message: str

    fields: tuple[str, ...] = ()
    needs_network = True

    def describe(self) -> str:
        return f"a note is added when the two ends have a different {self.what}"

    def apply(self, context: CreationContext) -> None:
        side1, side2 = context.connection(0), context.connection(1)
        if side1 is None or side2 is None:
            return
        if getattr(side1, self.what) != getattr(side2, self.what):
            context.notes.append(
                self.message.format(
                    side1=getattr(side1, self.what), side2=getattr(side2, self.what)
                )
            )


@dataclass(frozen=True)
class NoteIfGiven(Rule):
    """Not an error: note it in the report when an attribute is given a value.

    The value is looked for on the element and on every row of ``rows``, and a
    value equal to ``unless`` is left alone.
    """

    field: str
    message: str
    rows: str = ""
    unless: object = None

    @property
    def fields(self) -> tuple[str, ...]:
        return (self.field,)

    def describe(self) -> str:
        unless = f" to anything but '{self.unless}'" if self.unless else ""
        return f"a note is added when '{self.field}' is set{unless}"

    def apply(self, context: CreationContext) -> None:
        rows = context.attributes.get(self.rows) if self.rows else None
        values = [context.attributes.get(self.field)]
        if isinstance(rows, list):
            values += [row.get(self.field) for row in rows if isinstance(row, dict)]
        given = sorted({str(v) for v in values if v not in (None, "", self.unless)})
        if given:
            context.notes.append(self.message.format(value=", ".join(given)))


@dataclass(frozen=True)
class NoteIfMoreThan(Rule):
    """Not an error: note it in the report when a count is above ``limit``."""

    field: str
    limit: int
    message: str

    @property
    def fields(self) -> tuple[str, ...]:
        return (self.field,)

    def describe(self) -> str:
        return f"a note is added when '{self.field}' is more than {self.limit}"

    def apply(self, context: CreationContext) -> None:
        value = context.attributes.get(self.field)
        if value is not None and int(value) > self.limit:
            context.notes.append(self.message.format(value=value))


@dataclass(frozen=True)
class RequiredWhenEquals(Rule):
    """``field`` must be given when another attribute has a particular value."""

    field: str
    other: str
    value: object
    because: str = ""

    @property
    def fields(self) -> tuple[str, ...]:
        return (self.field, self.other)

    def describe(self) -> str:
        return f"'{self.field}' is required when '{self.other}' is '{self.value}'"

    def apply(self, context: CreationContext) -> None:
        if context.attributes.get(self.other) == self.value and not context.has(
            self.field
        ):
            because = f" ({self.because})" if self.because else ""
            raise CreationError(
                f"'{self.field}' is required when '{self.other}' is "
                f"'{self.value}'{because}"
            )


@dataclass(frozen=True)
class RemoteSetpoint(Rule):
    """A device regulating another element holds its setpoint in ``regulation_value``.

    When an SVC is created with ``regulated_element_id`` but no
    ``regulation_value``, pypowsybl 1.18 drops the element without an error, and
    the SVC regulates its own bus. The setpoint is moved, not copied: left in
    ``target_v``, it would also be kept as the setpoint of the SVC's own bus.
    """

    #: regulation mode -> the attribute its setpoint is given in
    setpoints: tuple[tuple[str, str], ...]

    needs_network = True

    @property
    def fields(self) -> tuple[str, ...]:
        names = (name for _, name in self.setpoints)
        return ("regulated_element_id", "regulation_mode", "regulation_value", *names)

    def describe(self) -> str:
        names = " or ".join(f"'{name}'" for _, name in self.setpoints)
        return (
            f"with 'regulated_element_id', {names} is the setpoint at that element "
            "(sent as 'regulation_value')"
        )

    def apply(self, context: CreationContext) -> None:
        regulated = context.attributes.get("regulated_element_id")
        if regulated in (None, context.element_id):
            return
        if regulated not in context.network.get_identifiables().index:
            raise CreationError(
                f"'regulated_element_id' is '{regulated}', which is not in the network"
            )
        name = dict(self.setpoints).get(context.attributes.get("regulation_mode"))
        if not context.has("regulation_value") and context.has(name):
            context.attributes["regulation_value"] = context.attributes.pop(name)


@dataclass(frozen=True)
class ExplicitRegulation(Rule):
    """The regulation fields of pypowsybl 1.17 and later leave no doubt.

    Once one of them is given, pypowsybl no longer reads the old on/off ``flag``
    and leaves the regulation off unless ``regulating`` is true: a device meant
    to regulate is created without regulating, often without an error.
    """

    #: the old on/off attribute, for the types that have one
    flag: str = ""

    NEW = ("regulating", "regulation_mode", "regulation_value")

    @property
    def fields(self) -> tuple[str, ...]:
        return (self.flag, *self.NEW) if self.flag else self.NEW

    def describe(self) -> str:
        required = "'regulating' is required when 'regulation_mode' is given"
        if not self.flag:
            return required
        names = ", ".join(f"'{name}'" for name in self.NEW)
        return f"'{self.flag}' cannot be combined with {names}; {required}"

    def apply(self, context: CreationContext) -> None:
        given = [name for name in self.NEW if context.has(name)]
        if given and self.flag and context.truthy(self.flag):
            raise CreationError(
                f"'{self.flag}' is ignored when '{given[0]}' is given. Give either "
                f"'{self.flag}' and 'target_v', or 'regulating', 'regulation_mode' "
                "and 'local_target_v' (to regulate another element: "
                "'regulated_element_id' and 'regulation_value' instead of "
                "'local_target_v')"
            )
        if "regulation_mode" in given and "regulating" not in given:
            raise CreationError(
                "'regulating' is required when 'regulation_mode' is given: true to "
                "regulate, false to leave the regulation off"
            )


@dataclass(frozen=True)
class RowsRequired(Rule):
    """A table-shaped attribute that cannot be empty, e.g. the steps of a tap changer."""

    attribute: str
    minimum: int = 1
    because: str = ""

    @property
    def fields(self) -> tuple[str, ...]:
        return ()

    def describe(self) -> str:
        return f"'{self.attribute}' needs at least {_entries(self.minimum)}"

    def apply(self, context: CreationContext) -> None:
        rows = context.attributes.get(self.attribute) or []
        if len(rows) < self.minimum:
            because = f" ({self.because})" if self.because else ""
            raise CreationError(
                f"'{self.attribute}' needs at least {_entries(self.minimum)}, got "
                f"{len(rows)}{because}"
            )


@dataclass(frozen=True)
class Exclusive(Rule):
    """Two ways of describing the same thing, of which only one may be used.

    E.g. the sections of a shunt compensator: identical sections (linear model)
    or one row per section (non-linear model), never both.
    """

    first: tuple[str, ...]
    second: tuple[str, ...]
    because: str = ""

    @property
    def fields(self) -> tuple[str, ...]:
        return (*self.first, *self.second)

    def describe(self) -> str:
        return (
            f"give either {self._names(self.first)} or {self._names(self.second)}, "
            "not both"
        )

    @staticmethod
    def _names(names: tuple[str, ...]) -> str:
        return " / ".join(f"'{name}'" for name in names)

    def apply(self, context: CreationContext) -> None:
        first = [name for name in self.first if context.has(name)]
        second = [name for name in self.second if context.has(name)]
        if first and second:
            because = f" ({self.because})" if self.because else ""
            raise CreationError(
                f"{self._names(tuple(first))} and {self._names(tuple(second))} "
                f"cannot be given together{because}"
            )


@dataclass(frozen=True)
class OptionalPart(Rule):
    """Attributes left out altogether, or given as a consistent whole.

    E.g. the generation part of a boundary line: none of its attributes means
    no generation, but once one is given, ``required`` must all be there, and
    ``defaults`` fill in the rest.
    """

    part: str
    names: tuple[str, ...]
    required: tuple[str, ...]
    defaults: tuple[tuple[str, object], ...] = ()

    @property
    def fields(self) -> tuple[str, ...]:
        return self.names

    def describe(self) -> str:
        required = ", ".join(f"'{name}'" for name in self.required)
        return (
            f"the {self.part} is optional; once one of its attributes is given, "
            f"{required} are required"
        )

    def apply(self, context: CreationContext) -> None:
        if not any(context.has(name) for name in self.names):
            return
        for name, value in self.defaults:
            if not context.has(name):
                context.attributes[name] = value
        missing = [name for name in self.required if not context.has(name)]
        if missing:
            raise CreationError(
                f"The {self.part} needs "
                + ", ".join(f"'{name}'" for name in missing)
                + " once any of "
                + ", ".join(f"'{name}'" for name in self.names)
                + " is given"
            )


@dataclass(frozen=True)
class ColumnRequired(Rule):
    """Every row of a table attribute must give ``column``."""

    attribute: str
    column: str

    @property
    def fields(self) -> tuple[str, ...]:
        return (self.attribute, self.column)

    def describe(self) -> str:
        return f"every row of '{self.attribute}' needs '{self.column}'"

    def apply(self, context: CreationContext) -> None:
        for position, row in enumerate(
            context.attributes.get(self.attribute) or [], start=1
        ):
            if row.get(self.column) is None:
                raise CreationError(
                    f"Row {position} of '{self.attribute}' has no '{self.column}': "
                    "every row needs one"
                )


@dataclass(frozen=True)
class AtMostRows(Rule):
    """A count that cannot exceed the number of rows of a table attribute."""

    field: str
    attribute: str

    @property
    def fields(self) -> tuple[str, ...]:
        return (self.field, self.attribute)

    def describe(self) -> str:
        return (
            f"'{self.field}' must not exceed the number of rows of '{self.attribute}'"
        )

    def apply(self, context: CreationContext) -> None:
        rows = context.attributes.get(self.attribute)
        if (
            rows
            and context.has(self.field)
            and context.attributes[self.field] > len(rows)
        ):
            raise CreationError(
                f"'{self.field}' ({context.attributes[self.field]}) must not exceed "
                f"the number of rows of '{self.attribute}' ({len(rows)})"
            )


@dataclass(frozen=True)
class Between(Rule):
    """A value strictly inside bounds, e.g. a position along a line in percent."""

    field: str
    low: float
    high: float
    because: str = ""

    @property
    def fields(self) -> tuple[str, ...]:
        return (self.field,)

    def describe(self) -> str:
        return f"'{self.field}' must be strictly between {self.low} and {self.high}"

    def apply(self, context: CreationContext) -> None:
        value = context.attributes.get(self.field)
        if value is not None and not self.low < value < self.high:
            because = f" ({self.because})" if self.because else ""
            raise CreationError(
                f"'{self.field}' must be strictly between {self.low} and "
                f"{self.high}, got {value}{because}"
            )
