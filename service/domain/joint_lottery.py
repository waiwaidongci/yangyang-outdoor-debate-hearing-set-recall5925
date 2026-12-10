"""Compatibility alias for the joint-inspection lottery domain module."""
from .joint_draw import (  # noqa: F401
    SLIP_COUNT, RED, GREEN, ACTIONS, configure, parse_request, parse_color,
    slip_number, plan_spec, plan, enumerate_patterns, materialize_slips,
    evaluate, pareto_front, selection_key, open_session, preview, inspect,
    list_sessions, lamp_history, record_lamp, record_lamp_batch, draw_slip,
    review_inbound,
)

# Descriptive aliases for callers that name the capability "lottery".
build_lottery_book = plan
create_lottery_session = open_session
query_lottery = inspect
register_lamp_reading = record_lamp
draw_lottery_slip = draw_slip
review_lottery_inbound = review_inbound
