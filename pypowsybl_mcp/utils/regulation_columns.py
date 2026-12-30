#  Copyright (c) 2026, RTE (http://www.rte-france.com)
#  This Source Code Form is subject to the terms of the Mozilla Public
#  License, v. 2.0. If a copy of the MPL was not distributed with this
#  file, You can obtain one at http://mozilla.org/MPL/2.0/.
#  SPDX-License-Identifier: MPL-2.0

"""One set of names for the regulation of a device.

Since 1.17, pypowsybl gives the regulation of a device twice: under its old column
names (``target_v``, ``voltage_regulator_on``...) and under those of its new model
(``local_target_v``, ``regulating``...). A table holding both is about a third
longer and says the same thing twice. The tools show the old names, which are also
those ``modify_network`` takes.
"""

import pandas as pd

_SETPOINTS = ("local_target_v", "local_target_q", "regulation_value")
_ON_OFF = ("regulating", "regulation_mode")

# element type -> its new columns, and the regulation modes its old ones describe
NEW_COLUMNS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "generator": ((*_SETPOINTS, *_ON_OFF), ("VOLTAGE",)),
    "vsc_converter_station": ((*_SETPOINTS, *_ON_OFF), ("VOLTAGE",)),
    "shunt_compensator": (
        ("local_target_v", "regulation_value", *_ON_OFF, "regulated_element_id"),
        ("VOLTAGE",),
    ),
    "static_var_compensator": ((*_SETPOINTS, "slope"), ("VOLTAGE", "REACTIVE_POWER")),
    # the old columns of a battery have no regulation at all
    "battery": ((*_SETPOINTS, *_ON_OFF, "regulated_element_id"), ()),
    "ratio_tap_changer": (
        ("regulation_value", "regulation_mode", "regulated_element_id"),
        ("VOLTAGE",),
    ),
}


def repeated_regulation_columns(df: pd.DataFrame, element_type: str) -> list[str]:
    """The columns of `df` that only repeat others under their new names.

    None when a device regulates in a mode the old names cannot describe, such as
    the slope of an SVC: the table then keeps both.
    """
    new_columns, described_modes = NEW_COLUMNS.get(element_type, ((), ()))
    if {"regulating", "regulation_mode"} <= set(df.columns):
        undescribed = ~df["regulation_mode"].isin(described_modes)
        if (df["regulating"].eq(True) & undescribed).any():
            return []
    return [column for column in new_columns if column in df.columns]
