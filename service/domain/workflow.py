"""Connect measured operation evidence to incident reports and live decisions."""
from . import diagnostics, dispatches, inventory, observations
from . import hearing_pairs as rules
from . import joint_draw


def configure(db):
    inventory.configure(db)
    observations.configure(db)
    diagnostics.configure(db)
    dispatches.configure(db)
    joint_draw.configure(db)


def stage(db, data):
    return inventory.stage(db, data, rules.asset)


def record(db, data):
    frame = observations.append(db, data, rules.measurement)
    return diagnostics.report(db, frame, rules.analyze)


def recommend(db, data):
    return dispatches.compose(db, data, rules)


ACTIONS = {
    "stage-hearing-inventory": stage,
    "publish-hearing-inventory": inventory.publish,
    "measure-hearing-kit-stock": record,
    "recall-hearing-pairs": recommend,
    "release-hearing-set": dispatches.release,
    "inventory-history": inventory.history,
    "diagnose-incidents": diagnostics.review,
    "incident-history": diagnostics.events,
    "compare-invariant-residuals": diagnostics.drift,
    "list-inventory-incidents": diagnostics.open_by_inventory,
    "list-measurement-frames": observations.history,
    "list-measurement-streams": observations.streams,
    "inspect-measurements-at": observations.by_time,
    "compare-measurement-frames": observations.difference,
    "inspect-recommendation": dispatches.inspect,
    "inspect-release": dispatches.receipt_detail,
    "list-releases": dispatches.release_history,
    **getattr(rules, "ACTIONS", {}),
    **joint_draw.ACTIONS,
}

REPLAY_ACTIONS = set()
