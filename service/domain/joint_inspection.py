"""Compatibility alias for the joint-inspection (联检) domain module."""
from .joint_draw import (  # noqa: F401
    SLIP_COUNT, RED, GREEN, ACTIONS, configure, parse_request, parse_color,
    slip_number, plan_spec, plan, enumerate_patterns, materialize_slips,
    evaluate, pareto_front, open_session, preview, inspect, list_sessions,
    lamp_history, record_lamp, record_lamp_batch, draw_slip, review_inbound,
)

build_joint_inspection = plan
open_joint_inspection = open_session
inspect_joint_inspection = inspect
record_inspection_lamp = record_lamp
draw_inspection_slip = draw_slip
review_inspection_batches = review_inbound
