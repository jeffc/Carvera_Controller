"""Kivy-free bridge over all 9 3D Touch Probing operation families.

Provides catalog metadata (operations, icons matching ProbingPopup.kv,
parameters, defaults, hints, and tooltips), config persistence via
ConfigUtils, and validation/G-code generation via the existing
carveracontroller.addons.probing.operations modules.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from carveracontroller.addons.probing.operations.Angle.AngleOperationType import AngleOperationType
from carveracontroller.addons.probing.operations.Angle.AngleParameterDefinitions import AngleParameterDefinitions
from carveracontroller.addons.probing.operations.Bore.BoreOperationType import BoreOperationType
from carveracontroller.addons.probing.operations.Bore.BoreParameterDefinitions import BoreParameterDefinitions
from carveracontroller.addons.probing.operations.Boss.BossOperationType import BossOperationType
from carveracontroller.addons.probing.operations.Boss.BossParameterDefinitions import BossParameterDefinitions
from carveracontroller.addons.probing.operations.Calibration.CalibrationOperationType import (
    CalibrationOperationType,
)
from carveracontroller.addons.probing.operations.Calibration.CalibrationParameterDefinitions import (
    CalibrationParameterDefinitions,
)
from carveracontroller.addons.probing.operations.ConfigUtils import ConfigUtils, get_machine_config_hint
from carveracontroller.addons.probing.operations.FourthAxis.FourthAxisOperationType import FourthAxisOperationType
from carveracontroller.addons.probing.operations.FourthAxis.FourthAxisParameterDefinitions import (
    FourthAxisParameterDefinitions,
)
from carveracontroller.addons.probing.operations.InsideCorner.InsideCornerOperationType import (
    InsideCornerOperationType,
)
from carveracontroller.addons.probing.operations.InsideCorner.InsideCornerParameterDefinitions import (
    InsideCornerParameterDefinitions,
)
from carveracontroller.addons.probing.operations.OperationsBase import OperationsBase, ProbeSettingDefinition
from carveracontroller.addons.probing.operations.OutsideCorner.OutsideCornerOperationType import (
    OutsideCornerOperationType,
)
from carveracontroller.addons.probing.operations.OutsideCorner.OutsideCornerParameterDefinitions import (
    OutsideCornerParameterDefinitions,
)
from carveracontroller.addons.probing.operations.ProbeTip.ProbeTipOperationType import ProbeTipOperationType
from carveracontroller.addons.probing.operations.ProbeTip.ProbeTipParameterDefinitions import (
    ProbeTipParameterDefinitions,
)
from carveracontroller.addons.probing.operations.SingleAxis.SingleAxisProbeOperationType import (
    SingleAxisProbeOperationType,
)
from carveracontroller.addons.probing.operations.SingleAxis.SingleAxisProbeParameterDefinitions import (
    SingleAxisProbeParameterDefinitions,
)

_DOCS_URL = "https://carvera-community.gitbook.io/docs/firmware/features/3d-probe-support"
_SELF_CAL_DOCS_URL = "https://carvera-community.gitbook.io/docs/firmware/supported-commands/mcodes/self-calibration"


@dataclass(frozen=True)
class _ParamMeta:
    attr: str
    ui_label: str
    hint: str
    tooltip: str
    input_type: str = "number"  # 'number', 'bool', 'select'
    options: tuple[tuple[str, str], ...] = ()
    tooltip_image: str = ""
    hidden: bool = False


@dataclass(frozen=True)
class _OpMeta:
    key: str | None  # None represents an empty grid spacer (for 3x3 Single Axis layout)
    label: str
    image: str
    tooltip: str = ""
    tooltip_image: str = ""
    requires_anchor2: bool = False


@dataclass(frozen=True)
class _CategorySpec:
    id: str
    title: str
    config_file: str
    enum_cls: type
    param_defs_cls: type
    order: tuple[str, ...]
    grid_cols: int
    operations: tuple[_OpMeta, ...]
    params: tuple[_ParamMeta, ...]
    docs_url: str = _DOCS_URL


_S_CORNER_OPTIONS = (("0", "Disabled"), ("1", "X/Y"), ("2", "X/Y/Z"))
_S_SINGLE_AXIS_OPTIONS = (("0", "Disabled"), ("2", "X/Y/Z"))

_STANDARD_ORDER = ("X", "Y", "J", "D", "H", "F", "K", "L", "R", "C", "Q", "E", "S", "I")
_SINGLE_AXIS_ORDER = ("X", "Y", "Z", "J", "D", "H", "F", "K", "L", "R", "C", "Q", "E", "S", "I")
_ANGLE_ORDER = ("X", "Y", "E", "J", "D", "H", "F", "K", "L", "R", "C", "Q", "V", "S", "I")
_FOURTH_ORDER = ("Y", "H", "F", "K", "L", "R", "V", "S")


_CATEGORIES: tuple[_CategorySpec, ...] = (
    _CategorySpec(
        id="outside_corner",
        title="Outside Corners",
        config_file="outside-corner-settings.json",
        enum_cls=OutsideCornerOperationType,
        param_defs_cls=OutsideCornerParameterDefinitions,
        order=_STANDARD_ORDER,
        grid_cols=2,
        operations=(
            _OpMeta("TopLeft", "Top Left (X+ Y-)", "icons_1024x768/outside_corner/X+Y-.png"),
            _OpMeta("TopRight", "Top Right (X- Y-)", "icons_1024x768/outside_corner/X-Y-.png"),
            _OpMeta("BottomLeft", "Bottom Left (X+ Y+)", "icons_1024x768/outside_corner/X+Y+.png"),
            _OpMeta("BottomRight", "Bottom Right (X- Y+)", "icons_1024x768/outside_corner/X-Y+.png"),
        ),
        params=(
            _ParamMeta("XAxisDistance", "X :", "required", "X distance to probe"),
            _ParamMeta("YAxisDistance", "Y :", "required", "Y distance to probe"),
            _ParamMeta(
                "ProbeTipDiameter",
                "Tip Dia (D):",
                "config",
                "Effective Diameter of Probe Tip. Measure with M460",
                tooltip_image="icons_1024x768/general_parameters/probe_parameter_d.png",
            ),
            _ParamMeta(
                "PocketProbeDepth",
                "Pocket Depth (H):",
                "0",
                "Distance to probe straight down before performing remainder of probing operations",
            ),
            _ParamMeta("FastFeedRate", "Feed Rate (F):", "300", "Optional probing feed rate override"),
            _ParamMeta("RapidFeedRate", "Rapid (K):", "800", "Optional rapid feed rate override"),
            _ParamMeta("RepeatOperationCount", "Repeat (L):", "1", "Number of times to repeat the probing operation"),
            _ParamMeta(
                "EdgeRetractDistance",
                "Edge Retract (R):",
                "1.5",
                "Distance away from surface to retract before double tapping the probe",
            ),
            _ParamMeta(
                "BottomSurfaceRetract",
                "Btm Retract (C):",
                "2",
                "If Pocket Depth is enabled, how far above the surface to raise before continuing the operation",
            ),
            _ParamMeta(
                "QAngle",
                "Angle (Q):",
                "0",
                "Degrees to rotate the XY coordinate plane when probing.",
                tooltip_image="icons_1024x768/general_parameters/probe_parameter_q.png",
            ),
            _ParamMeta("ProbeDepth", "Probe Depth (E)", "0", "Distance along secondary axis to probe"),
            _ParamMeta(
                "ZeroXYPosition",
                "Zero WCS Axis (S):",
                "",
                "This switch will set your current WCS to the corner you are probing",
                input_type="select",
                options=_S_CORNER_OPTIONS,
            ),
            _ParamMeta(
                "UseProbeNormallyClosed",
                "Normally Closed (I):",
                "",
                "Enable this switch if you have a normally closed probe instead of a normally open one",
                input_type="bool",
            ),
        ),
    ),
    _CategorySpec(
        id="inside_corner",
        title="Inside Corners",
        config_file="inside-corner-settings.json",
        enum_cls=InsideCornerOperationType,
        param_defs_cls=InsideCornerParameterDefinitions,
        order=_STANDARD_ORDER,
        grid_cols=2,
        operations=(
            _OpMeta("TopLeft", "Top Left (X+ Y-)", "icons_1024x768/inside_corner/inX+Y-.png"),
            _OpMeta("TopRight", "Top Right (X- Y-)", "icons_1024x768/inside_corner/inX-Y-.png"),
            _OpMeta("BottomLeft", "Bottom Left (X+ Y+)", "icons_1024x768/inside_corner/inX+Y+.png"),
            _OpMeta("BottomRight", "Bottom Right (X- Y+)", "icons_1024x768/inside_corner/inX-Y+.png"),
        ),
        params=(
            _ParamMeta("XAxisDistance", "X :", "required", "X distance to probe"),
            _ParamMeta("YAxisDistance", "Y :", "required", "Y distance to probe"),
            _ParamMeta(
                "ProbeTipDiameter",
                "Tip Dia (D):",
                "config",
                "Effective Diameter of Probe Tip. Measure with M460",
                tooltip_image="icons_1024x768/general_parameters/probe_parameter_d.png",
            ),
            _ParamMeta(
                "PocketProbeDepth",
                "Pocket Depth (H):",
                "0",
                "Distance to probe straight down before performing remainder of probing operations",
            ),
            _ParamMeta("FastFeedRate", "Feed Rate (F):", "300", "Optional probing feed rate override"),
            _ParamMeta("RapidFeedRate", "Rapid (K):", "800", "Optional rapid feed rate override"),
            _ParamMeta("RepeatOperationCount", "Repeat (L):", "0", "Number of times to repeat the probing operation"),
            _ParamMeta(
                "EdgeRetractDistance",
                "Edge Retract (R):",
                "1.5",
                "Distance away from surface to retract before double tapping the probe",
            ),
            _ParamMeta(
                "BottomSurfaceRetract",
                "Btm Retract (C):",
                "2",
                "If Pocket Depth is enabled, how far above the surface to raise before continuing the operation",
            ),
            _ParamMeta(
                "QAngle",
                "Angle (Q):",
                "0",
                "Degrees to rotate the XY coordinate plane when probing.",
                tooltip_image="icons_1024x768/general_parameters/probe_parameter_q.png",
            ),
            _ParamMeta(
                "ZeroXYPosition",
                "Zero WCS Axis (S):",
                "",
                "This switch will set your current WCS to the corner you are probing",
                input_type="select",
                options=_S_CORNER_OPTIONS,
            ),
            _ParamMeta(
                "UseProbeNormallyClosed",
                "Normally Closed (I):",
                "",
                "Enable this switch if you have a normally closed probe instead of a normally open one",
                input_type="bool",
            ),
        ),
    ),
    _CategorySpec(
        id="single_axis",
        title="Single Axis",
        config_file="single-axis-probe-settings.json",
        enum_cls=SingleAxisProbeOperationType,
        param_defs_cls=SingleAxisProbeParameterDefinitions,
        order=_SINGLE_AXIS_ORDER,
        grid_cols=3,
        operations=(
            _OpMeta(None, "", ""),
            _OpMeta("Top", "Y- (Top)", "icons_1024x768/single_axis/Y-.png"),
            _OpMeta(None, "", ""),
            _OpMeta("Left", "X+ (Left)", "icons_1024x768/single_axis/X+.png"),
            _OpMeta("WorkpieceTop", "Z- (Top)", "icons_1024x768/single_axis/Z-.png"),
            _OpMeta("Right", "X- (Right)", "icons_1024x768/single_axis/X-.png"),
            _OpMeta(None, "", ""),
            _OpMeta("Bottom", "Y+ (Bottom)", "icons_1024x768/single_axis/Y+.png"),
            _OpMeta(None, "", ""),
        ),
        params=(
            _ParamMeta("XAxisDistance", "X :", "required", "X distance to probe"),
            _ParamMeta("YAxisDistance", "Y :", "required", "Y distance to probe"),
            _ParamMeta("ZAxisDistance", "Z :", "required", "Z distance to probe"),
            _ParamMeta(
                "ProbeTipDiameter",
                "Tip Dia (D):",
                "config",
                "Effective Diameter of Probe Tip. Measure with M460",
                tooltip_image="icons_1024x768/general_parameters/probe_parameter_d.png",
            ),
            _ParamMeta("FastFeedRate", "Feed Rate (F):", "300", "Optional probing feed rate override"),
            _ParamMeta("RepeatOperationCount", "Repeat (L):", "0", "Number of times to repeat the probing operation"),
            _ParamMeta(
                "EdgeRetractDistance",
                "Edge Retract (R):",
                "1.5",
                "Distance away from surface to retract before double tapping the probe",
            ),
            _ParamMeta(
                "QAngle",
                "Angle (Q):",
                "0",
                "Degrees to rotate the XY coordinate plane when probing.",
                tooltip_image="icons_1024x768/general_parameters/probe_parameter_q.png",
            ),
            _ParamMeta(
                "ZeroXYPosition",
                "Zero WCS Axis (S):",
                "",
                "Set current WCS to the surface you are probing (only sets the selected axis)",
                input_type="select",
                options=_S_SINGLE_AXIS_OPTIONS,
            ),
            _ParamMeta(
                "UseProbeNormallyClosed",
                "Normally Closed (I):",
                "",
                "Enable this switch if you have a normally closed probe instead of a normally open one",
                input_type="bool",
            ),
        ),
    ),
    _CategorySpec(
        id="bore",
        title="Bore/Pocket",
        config_file="bore-probe-settings.json",
        enum_cls=BoreOperationType,
        param_defs_cls=BoreParameterDefinitions,
        order=_STANDARD_ORDER,
        grid_cols=2,
        operations=(
            _OpMeta(
                "CenterX",
                "Center X",
                "icons_1024x768/inside_center/inside_center_rectangular_pocket_x.png",
                tooltip_image="icons_1024x768/inside_center/inside_center_motion_overview.png",
            ),
            _OpMeta(
                "CenterY",
                "Center Y",
                "icons_1024x768/inside_center/inside_center_rectangular_pocket_y.png",
                tooltip_image="icons_1024x768/inside_center/inside_center_motion_overview.png",
            ),
            _OpMeta(
                "CenterBore",
                "Circular Bore",
                "icons_1024x768/inside_center/inside_center_circular_bore.png",
                tooltip_image="icons_1024x768/inside_center/inside_center_motion_overview.png",
            ),
            _OpMeta(
                "CenterPocket",
                "Rectangular Pocket",
                "icons_1024x768/inside_center/inside_center_rectangular_pocket.png",
                tooltip_image="icons_1024x768/inside_center/inside_center_motion_overview.png",
            ),
        ),
        params=(
            _ParamMeta("XAxisDistance", "X :", "required", "Radial X distance to probe"),
            _ParamMeta("YAxisDistance", "Y :", "required", "Radial Y distance to probe"),
            _ParamMeta(
                "ProbeTipDiameter",
                "Tip Dia (D):",
                "config",
                "Effective Diameter of Probe Tip. Measure with M460",
                tooltip_image="icons_1024x768/general_parameters/probe_parameter_d.png",
            ),
            _ParamMeta(
                "PocketProbeDepth",
                "Pocket Depth (H):",
                "0",
                "Distance to probe straight down before performing remainder of probing operations",
                tooltip_image="icons_1024x768/inside_center/inside_center_parameter_h.png",
            ),
            _ParamMeta("FastFeedRate", "Feed Rate (F):", "300", "Optional probing feed rate override"),
            _ParamMeta("RapidFeedRate", "Rapid (K):", "800", "Optional rapid feed rate override"),
            _ParamMeta("RepeatOperationCount", "Repeat (L):", "1", "Number of times to repeat the probing operation"),
            _ParamMeta(
                "EdgeRetractDistance",
                "Edge Retract (R):",
                "1.5",
                "Distance away from surface to retract before double tapping the probe",
            ),
            _ParamMeta(
                "BottomSurfaceRetract",
                "Btm Retract (C):",
                "2",
                "If Pocket Depth is enabled, how far above the surface to raise before continuing the operation",
                tooltip_image="icons_1024x768/inside_center/inside_center_parameter_c.png",
            ),
            _ParamMeta(
                "QAngle",
                "Angle (Q):",
                "0",
                "Degrees to rotate the XY coordinate plane when probing.",
                tooltip_image="icons_1024x768/general_parameters/probe_parameter_q.png",
            ),
            _ParamMeta(
                "ZeroXYPosition",
                "ZeroXY (S):",
                "",
                "This switch will set your current WCS to the center of the bore/pocket you are probing",
                input_type="bool",
            ),
            _ParamMeta(
                "UseProbeNormallyClosed",
                "Normally Closed (I):",
                "",
                "Enable this switch if you have a normally closed probe instead of a normally open one",
                input_type="bool",
            ),
        ),
    ),
    _CategorySpec(
        id="boss",
        title="Boss/Block",
        config_file="Boss-probe-settings.json",
        enum_cls=BossOperationType,
        param_defs_cls=BossParameterDefinitions,
        order=_STANDARD_ORDER,
        grid_cols=2,
        operations=(
            _OpMeta(
                "CenterX",
                "Center X",
                "icons_1024x768/outside_center/outside_center_rect_boss_x.png",
                tooltip_image="icons_1024x768/outside_center/outside_center_motion_overview.png",
            ),
            _OpMeta(
                "CenterY",
                "Center Y",
                "icons_1024x768/outside_center/outside_center_rect_boss_y.png",
                tooltip_image="icons_1024x768/outside_center/outside_center_motion_overview.png",
            ),
            _OpMeta(
                "CenterBoss",
                "Circular Boss",
                "icons_1024x768/outside_center/outside_center_circular_boss.png",
                tooltip_image="icons_1024x768/outside_center/outside_center_motion_overview.png",
            ),
            _OpMeta(
                "CenterBlock",
                "Rectangular Block",
                "icons_1024x768/outside_center/outside_center_rect_boss.png",
                tooltip_image="icons_1024x768/outside_center/outside_center_motion_overview.png",
            ),
        ),
        params=(
            _ParamMeta("XAxisDistance", "X :", "required", "Boss Diameter in X"),
            _ParamMeta("YAxisDistance", "Y :", "required", "Boss Diameter in Y"),
            _ParamMeta(
                "ProbeClearance",
                "Extra Distance (J):",
                "4",
                "Added to X and Y values when moving outside the boss (defaults to 4mm)",
            ),
            _ParamMeta(
                "ProbeTipDiameter",
                "Tip Dia (D):",
                "config",
                "Effective Diameter of Probe Tip. Measure with M460",
                tooltip_image="icons_1024x768/general_parameters/probe_parameter_d.png",
            ),
            _ParamMeta(
                "PocketProbeDepth",
                "Pocket Depth (H):",
                "0",
                "Distance to probe straight down before performing remainder of probing operations",
            ),
            _ParamMeta("FastFeedRate", "Feed Rate (F):", "300", "Optional probing feed rate override"),
            _ParamMeta("RapidFeedRate", "Rapid (K):", "800", "Optional rapid feed rate override"),
            _ParamMeta("RepeatOperationCount", "Repeat (L):", "0", "Number of times to repeat the probing operation"),
            _ParamMeta(
                "EdgeRetractDistance",
                "Edge Retract (R):",
                "1.5",
                "Distance away from surface to retract before double tapping the probe",
            ),
            _ParamMeta(
                "BottomSurfaceRetract",
                "Btm Retract (C):",
                "2",
                "If Pocket Depth is enabled, how far above the surface to raise before continuing the operation",
            ),
            _ParamMeta(
                "QAngle",
                "Angle (Q):",
                "0",
                "Degrees to rotate the XY coordinate plane when probing.",
                tooltip_image="icons_1024x768/general_parameters/probe_parameter_q.png",
            ),
            _ParamMeta(
                "ProbeDepth",
                "Probe Depth (E)",
                "required",
                "How far below the top surface to move down in order to probe on each side",
            ),
            _ParamMeta(
                "ZeroXYPosition",
                "Zero WCS Axis (S):",
                "",
                "Set current WCS to the center of the block/boss",
                input_type="select",
                options=_S_CORNER_OPTIONS,
            ),
            _ParamMeta(
                "UseProbeNormallyClosed",
                "Normally Closed (I):",
                "",
                "Enable this switch if you have a normally closed probe instead of a normally open one",
                input_type="bool",
            ),
        ),
    ),
    _CategorySpec(
        id="angle",
        title="Angle",
        config_file="Angle-probe-settings.json",
        enum_cls=AngleOperationType,
        param_defs_cls=AngleParameterDefinitions,
        order=_ANGLE_ORDER,
        grid_cols=2,
        operations=(
            _OpMeta("XAbove", "X Above", "icons_1024x768/angle/probe_angle_x_above.png"),
            _OpMeta("YLeft", "Y Left", "icons_1024x768/angle/probe_angle_y_left.png"),
            _OpMeta("XBelow", "X Below", "icons_1024x768/angle/probe_angle_x_below.png"),
            _OpMeta("YRight", "Y Right", "icons_1024x768/angle/probe_angle_y_right.png"),
        ),
        params=(
            _ParamMeta("XAxisDistance", "X :", "required", "Distance between probe points on X axis"),
            _ParamMeta("YAxisDistance", "Y :", "required", "Distance between probe points on Y axis"),
            _ParamMeta("ProbeDepth", "Probe Depth (E)", "2", "Distance along secondary axis to probe"),
            _ParamMeta(
                "ProbeTipDiameter",
                "Tip Dia (D):",
                "config",
                "Effective Diameter of Probe Tip. Measure with M460",
                tooltip_image="icons_1024x768/general_parameters/probe_parameter_d.png",
            ),
            _ParamMeta(
                "PocketProbeDepth",
                "Pocket Depth (H):",
                "0",
                "Distance to probe straight down before performing remainder of probing operations",
            ),
            _ParamMeta("FastFeedRate", "Feed Rate (F):", "300", "Optional probing feed rate override"),
            _ParamMeta("RapidFeedRate", "Rapid (K):", "800", "Optional rapid feed rate override"),
            _ParamMeta("RepeatOperationCount", "Repeat (L):", "0", "Number of times to repeat the probing operation"),
            _ParamMeta(
                "EdgeRetractDistance",
                "Edge Retract (R):",
                "1.5",
                "Distance away from surface to retract before double tapping the probe",
            ),
            _ParamMeta(
                "BottomSurfaceRetract",
                "Btm Retract (C):",
                "2",
                "If Pocket Depth is enabled, how far above the surface to raise before continuing the operation",
            ),
            _ParamMeta(
                "QAngle",
                "Angle (Q):",
                "0",
                "Degrees to rotate the XY coordinate plane when probing.",
                tooltip_image="icons_1024x768/angle/probe_angle_arbitrary_negative.png",
            ),
            _ParamMeta(
                "VisualizeDistance",
                "V Visualize:",
                "0",
                "If set, the probe will trace the probed angle after the operation finishes",
            ),
            _ParamMeta(
                "ZeroXYPosition",
                "S Set WCS Rotation:",
                "",
                "This switch will set your current WCS rotation to the probed rotation angle",
                input_type="bool",
            ),
            _ParamMeta(
                "UseProbeNormallyClosed",
                "Normally Closed (I):",
                "",
                "Enable this switch if you have a normally closed probe instead of a normally open one",
                input_type="bool",
            ),
        ),
    ),
    _CategorySpec(
        id="probe_tip",
        title="ProbeTip",
        config_file="ProbeTip-probe-settings.json",
        enum_cls=ProbeTipOperationType,
        param_defs_cls=ProbeTipParameterDefinitions,
        order=_ANGLE_ORDER,
        grid_cols=2,
        operations=(
            _OpMeta(
                "Bore",
                "Known Bore",
                "icons_1024x768/calibration/Calibrate_BoreX.png",
                tooltip="Calibrate probe tip using a known bore diameter",
            ),
            _OpMeta(
                "BossX",
                "Boss X",
                "icons_1024x768/calibration/Calibrate_BossX.png",
                tooltip="Calibrate probe tip using a known boss in the X direction",
            ),
            _OpMeta(
                "Anchor2",
                "Anchor 2",
                "icons_1024x768/calibration/Calibrate_On_Anchor_2.png",
                tooltip="Calibrate probe tip using anchor 2 (uses config Anchor Width)",
                requires_anchor2=True,
            ),
            _OpMeta(
                "BossY",
                "Boss Y",
                "icons_1024x768/calibration/Calibrate_BossY.png",
                tooltip="Calibrate probe tip using a known boss in the Y direction",
            ),
        ),
        params=(
            _ParamMeta("XAxisDistance", "X :", "required", "Distance from center along X to move before probing back"),
            _ParamMeta("YAxisDistance", "Y :", "required", "Distance from center along Y to move before probing back"),
            _ParamMeta(
                "ProbeClearance",
                "Extra Distance (J):",
                "4",
                "Added to X and Y values when moving outside the bore or boss (defaults to 4mm)",
            ),
            _ParamMeta(
                "ProbeDepth",
                "Probe Depth (E)",
                "required",
                "How far below start height to move down for probing sides (required for bosses)",
            ),
            _ParamMeta(
                "PocketProbeDepth",
                "Pocket Depth (H):",
                "0",
                "Distance to probe straight down before performing remainder of probing operations",
            ),
            _ParamMeta("FastFeedRate", "Feed Rate (F):", "300", "Optional probing feed rate override"),
            _ParamMeta("RapidFeedRate", "Rapid (K):", "800", "Optional rapid feed rate override"),
            _ParamMeta("RepeatOperationCount", "Repeat (L):", "1", "Number of times to repeat the probing operation"),
            _ParamMeta(
                "EdgeRetractDistance",
                "Edge Retract (R):",
                "1.5",
                "Distance away from surface to retract before double tapping the probe",
            ),
            _ParamMeta(
                "BottomSurfaceRetract",
                "Btm Retract (C):",
                "2",
                "If Pocket Depth is enabled, how far above the surface to raise before continuing the operation",
            ),
            _ParamMeta(
                "QProbeTip",
                "Q ProbeTip:",
                "0",
                "Degrees to rotate the XY coordinate plane when probing.",
                tooltip_image="icons_1024x768/angle/probe_angle_arbitrary_negative.png",
            ),
            _ParamMeta(
                "UseProbeNormallyClosed",
                "Normally Closed (I):",
                "",
                "Enable this switch if you have a normally closed probe instead of a normally open one",
                input_type="bool",
            ),
            _ParamMeta(
                "ZeroXYPosition",
                "S Save to Config:",
                "",
                "Save calibrated value (desktop note: check/save config if needed)",
                input_type="bool",
            ),
        ),
    ),
    _CategorySpec(
        id="calibration",
        title="Calibration",
        config_file="Calibration-probe-settings.json",
        enum_cls=CalibrationOperationType,
        param_defs_cls=CalibrationParameterDefinitions,
        order=_ANGLE_ORDER,
        grid_cols=2,
        docs_url=_SELF_CAL_DOCS_URL,
        operations=(
            _OpMeta(
                "FourthY",
                "4th Axis Center (M469.6)",
                "icons_1024x768/calibration/Calibrate_4th_Axis_M469.6_Top.png",
                tooltip="Calibrate 4th Axis Center (M469.6)",
                tooltip_image="icons_1024x768/calibration/Calibrate_4th_Axis_M469.6_Front.png",
            ),
            _OpMeta(
                "FourthZ",
                "4th Axis Z (M469.5)",
                "icons_1024x768/calibration/Calibrate_4th_Axis_Z.png",
                tooltip="Calibrate 4th Axis Z offset (M469.5)",
            ),
            _OpMeta(
                "Anchor1",
                "Anchor 1 (M469.1)",
                "icons_1024x768/calibration/Calibrate_Anchor_1.png",
                tooltip="Calibrate Machine Anchor 1 Position",
            ),
            _OpMeta(
                "Anchor2",
                "Anchor 2 (M469.2)",
                "icons_1024x768/calibration/Calibrate_Anchor_2.png",
                tooltip="Calibrate Machine Anchor 2 Position",
                requires_anchor2=True,
            ),
        ),
        params=(
            _ParamMeta(
                "XAxisDistance",
                "X :",
                "config",
                "How far to move along X before probing toward pin when calibrating 4th axis Z offset",
            ),
            _ParamMeta(
                "YAxisDistance",
                "Y :",
                "config",
                "Distance to each side when calibrating X offset (optional)",
            ),
            _ParamMeta(
                "ProbeTipDiameter",
                "Tip Dia (D):",
                "config",
                "Effective Diameter of Probe Tip. Measure with M460",
                tooltip_image="icons_1024x768/general_parameters/probe_parameter_d.png",
            ),
            _ParamMeta(
                "ClearanceY",
                "Clearance (C):",
                "0",
                "M469.6: radial clearance during arc moves. M469.5: Z lift between probes",
            ),
            _ParamMeta(
                "PocketProbeDepth",
                "Pocket Depth (H):",
                "config",
                "Used in calibrating 4th axis X offset (optional)",
            ),
            _ParamMeta(
                "PinDiameter",
                "Pin Diameter (R):",
                "required",
                "Diameter of pin used for 4th axis Z calibration",
            ),
            _ParamMeta("ZeroXYPosition", "S WIP:", "", "Work in progress", input_type="bool", hidden=True),
            _ParamMeta(
                "UseProbeNormallyClosed",
                "Normally Closed (I):",
                "",
                "Enable this switch if you have a normally closed probe instead of a normally open one",
                input_type="bool",
            ),
        ),
    ),
    _CategorySpec(
        id="fourth_axis",
        title="4th Axis",
        config_file="fourth-axis-settings.json",
        enum_cls=FourthAxisOperationType,
        param_defs_cls=FourthAxisParameterDefinitions,
        order=_FOURTH_ORDER,
        grid_cols=1,
        docs_url=_SELF_CAL_DOCS_URL,
        operations=(
            _OpMeta(
                "Level",
                "Probe 4th Axis (M465.1)",
                "icons_1024x768/calibration/Calibrate_4th_Axis_Level_02.png",
                tooltip="Probe 4th Axis (A-Axis) stock to determine angular position (M465.1)",
                tooltip_image="icons_1024x768/calibration/Calibrate_4th_Axis_Level_03.png",
            ),
        ),
        params=(
            _ParamMeta(
                "YTotalDistance",
                "Y Probing Distance (Y):",
                "required",
                "Total probing distance; machine moves to +Y/2 and -Y/2 from current position",
            ),
            _ParamMeta(
                "ProbeHeight",
                "Probe Height (H):",
                "required",
                "Distance to probe down from current position",
            ),
            _ParamMeta("FeedRate", "Feed Rate (F):", "300", "Feed rate for probing (mm/min)"),
            _ParamMeta("RapidFeedRate", "Rapid (K):", "800", "Rapid feed rate for positioning (mm/min)"),
            _ParamMeta("RepeatCount", "Repeat (L):", "1", "Number of probe cycles to repeat"),
            _ParamMeta("RetractDistance", "Retract (R):", "1.5", "Retract distance from touched surface (mm)"),
            _ParamMeta(
                "RotateAfterProbe",
                "Rotate A to Level (V):",
                "",
                "Rotate A axis after probe to make it level",
                input_type="bool",
            ),
            _ParamMeta(
                "SaveAOffset",
                "Save A to WCS (S):",
                "",
                "Save the A axis offset after probing",
                input_type="bool",
            ),
        ),
    ),
)

_CATEGORY_MAP: dict[str, _CategorySpec] = {cat.id: cat for cat in _CATEGORIES}


def _order_config(spec: _CategorySpec, raw_config: dict[str, Any]) -> dict[str, str]:
    """Order and normalize probing config keys identically to desktop *Settings.order_config."""
    ordered: dict[str, str] = {}
    for code in spec.order:
        if code in raw_config:
            ordered[code] = "" if raw_config[code] is None else str(raw_config[code])
    return ordered


def _load_category_config(spec: _CategorySpec) -> dict[str, str]:
    """Load persisted category config and seed any missing parameter defaults."""
    loaded = ConfigUtils.load_config(spec.config_file)
    if not isinstance(loaded, dict):
        loaded = {}
    config: dict[str, Any] = dict(loaded)
    for p in spec.params:
        definition: ProbeSettingDefinition | None = getattr(spec.param_defs_cls, p.attr, None)
        if definition is not None and definition.code not in config:
            config[definition.code] = definition.default
    return _order_config(spec, config)


def get_catalog() -> dict[str, Any]:
    """Return full schema + current persisted values for all 9 probing operation families."""
    tip_diameter_hint = get_machine_config_hint("zprobe.probe_tip_diameter")
    categories_out: list[dict[str, Any]] = []

    for spec in _CATEGORIES:
        current_values = _load_category_config(spec)
        params_out: list[dict[str, Any]] = []
        for p in spec.params:
            if p.hidden:
                continue
            definition: ProbeSettingDefinition | None = getattr(spec.param_defs_cls, p.attr, None)
            if definition is None:
                continue
            hint = p.hint
            if p.attr == "ProbeTipDiameter" and tip_diameter_hint:
                hint = tip_diameter_hint
            params_out.append(
                {
                    "attr": p.attr,
                    "code": definition.code,
                    "label": p.ui_label,
                    "description": p.tooltip or definition.description,
                    "default": definition.default,
                    "hint": hint,
                    "is_required": bool(definition.is_required),
                    "input_type": p.input_type,
                    "options": [{"value": val, "label": lbl} for val, lbl in p.options],
                    "tooltip_image": f"/assets/probing/{p.tooltip_image}" if p.tooltip_image else "",
                }
            )

        ops_out: list[dict[str, Any]] = []
        for op_meta in spec.operations:
            if op_meta.key is None:
                ops_out.append({"spacer": True})
                continue
            op_obj: OperationsBase = spec.enum_cls[op_meta.key].value
            ops_out.append(
                {
                    "spacer": False,
                    "key": op_meta.key,
                    "title": op_obj.title,
                    "label": op_meta.label,
                    "image": f"/assets/probing/{op_meta.image}" if op_meta.image else "",
                    "tooltip": op_meta.tooltip,
                    "tooltip_image": f"/assets/probing/{op_meta.tooltip_image}" if op_meta.tooltip_image else "",
                    "requires_anchor2": op_meta.requires_anchor2,
                }
            )

        categories_out.append(
            {
                "id": spec.id,
                "title": spec.title,
                "grid_cols": spec.grid_cols,
                "docs_url": spec.docs_url,
                "operations": ops_out,
                "params": params_out,
                "config": current_values,
            }
        )

    return {"categories": categories_out}


def save_category_config(category: str, config: dict[str, Any]) -> dict[str, str]:
    """Validate keys, normalize order, and persist a probing category config to disk."""
    spec = _CATEGORY_MAP.get(category)
    if spec is None:
        raise KeyError(f"Unknown probing category: {category}")

    # Merge incoming overrides onto existing config so partial updates stay safe
    merged = dict(_load_category_config(spec))
    valid_codes = set(spec.order)
    for k, v in (config or {}).items():
        if k in valid_codes:
            merged[k] = "" if v is None else str(v)

    ordered = _order_config(spec, merged)
    ConfigUtils.save_config(ordered, spec.config_file)
    return ordered


def _prepare_config_for_operation(spec: _CategorySpec, overrides: dict[str, Any] | None) -> dict[str, str]:
    """Merge optional client overrides with persisted config for validation/generation."""
    cfg = _load_category_config(spec)
    if overrides:
        valid_codes = set(spec.order)
        for k, v in overrides.items():
            if k in valid_codes:
                cfg[k] = "" if v is None else str(v)
    return cfg


def preview_operation(category: str, operation_key: str, config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validate parameters and generate exact M46x probing G-code without Kivy."""
    spec = _CATEGORY_MAP.get(category)
    if spec is None:
        raise KeyError(f"Unknown probing category: {category}")
    try:
        op_member = spec.enum_cls[operation_key]
    except KeyError as exc:
        raise KeyError(f"Unknown operation '{operation_key}' in category '{category}'") from exc

    operation: OperationsBase = op_member.value
    cfg = _prepare_config_for_operation(spec, config)

    missing_def = operation.get_missing_config(cfg)
    if missing_def is not None:
        return {
            "ok": False,
            "title": operation.title,
            "gcode": "",
            "command": "",
            "note": "",
            "missing_param": {
                "code": missing_def.code,
                "label": missing_def.label,
                "description": missing_def.description,
            },
            "error": f"Missing required parameter {missing_def.label}",
        }

    raw_gcode = operation.generate(cfg)
    lines = [ln.strip() for ln in raw_gcode.splitlines() if ln.strip()]
    command = lines[0] if lines else ""
    note = "\n".join(lines[1:]) if len(lines) > 1 else ""

    return {
        "ok": True,
        "title": operation.title,
        "gcode": raw_gcode,
        "command": command,
        "note": note,
        "missing_param": None,
        "error": "",
    }
