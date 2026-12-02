"""ChemEx v0.2.0 depiction layer (W2-A).

Three deterministic operations over the frozen ``Mol``/``Template``/``RenderRequest``
wire types:

* :func:`~chemex_local.depiction.render.render_native` — draw the coordinates a
  document already has; never recompute them (``basis="native"``). Only a
  structure with no usable 2D conformer gets generated coordinates
  (``basis="generated"``).
* :func:`~chemex_local.depiction.align.align_to_template` — orient a structure the
  way the paper drew its template (substructure match first, then a 2 s MCS), and
  store the result as an *independent derived* molblock.
* :func:`~chemex_local.depiction.pose.apply_pose` — quarter turns and mirrors
  around the geometric centre, with the chemical stereo identity round-tripped
  and an explicit error (never a silent save) when it drifts.

``register_depiction_routes(app, workspace)`` is the single HTTP integration
point; it owns ``POST /api/v2/chem/render`` including the ``alignment != null``
path that W1-A used to answer 501.
"""

from __future__ import annotations

from .align import AlignResult, align_to_template
from .molblocks import DepictionError, has_native_2d_conformer, prepare_depiction
from .pose import PoseInvariantError, apply_pose, apply_pose_to_structure, stereo_signature
from .render import render_native, render_reaction_card
from .routes import register_depiction_routes

__all__ = [
    "AlignResult",
    "DepictionError",
    "PoseInvariantError",
    "align_to_template",
    "apply_pose",
    "apply_pose_to_structure",
    "has_native_2d_conformer",
    "prepare_depiction",
    "register_depiction_routes",
    "render_native",
    "render_reaction_card",
    "stereo_signature",
]
