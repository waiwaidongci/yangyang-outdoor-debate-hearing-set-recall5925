"""Joint-inspection lottery: fair twelve-slip books, red-lamp economics and inbound.

A session hands over the receivers under inspection and the factory batch of each
machine.  A printed book has exactly ``SLIP_COUNT`` numbered slips; every slip pairs
two distinct machines that can share one two-slot test rack.  Pairings may repeat
across slip numbers and every machine must appear the same number of times in the
book.

The field model is deliberately small:

* at most one factory batch of the session is wholly bad, or every batch is good;
* the shared rack lamp is red exactly when at least one of the two machines is bad;
* the lamp reports colour only, never which machine/batch is at fault.

The module is framework-free at the planning core (``parse_request`` /
``plan_spec``) so the combinatorial tables can be exercised directly, and the
action handlers below persist sessions, lamp readings and draws through the same
SQLite/Application transaction boundary as the rest of the service.
"""
from itertools import combinations
import json
import random
import re
import time

from ..codec import encode
from ..errors import ServiceError
from . import inventory as fields

SLIP_COUNT = 12
MAX_LABEL_LEN = 40
NODE_LIMIT = 2_000_000

_LABEL = re.compile(r"^[^\s+]{1,40}\Z")
_DIGITS = re.compile(r"\d+")

RED = "red"
GREEN = "green"
_RED_WORDS = {"red", "r", "红", "红灯", "lit", "on", "true", "1", "red-lit", "redlit"}
_GREEN_WORDS = {"green", "g", "绿", "绿灯", "off", "unlit", "false", "0", "none", "dark"}

PLANNING_ALIASES = ("plan-joint-draw", "preview-joint-draw", "analyze-joint-draw",
                    "plan-joint-inspection", "preview-joint-inspection",
                    "design-joint-slips", "calculate-joint-draw")
OPENING_ALIASES = ("create-joint-draw", "open-joint-draw", "start-joint-draw",
                   "compose-joint-draw", "issue-joint-slips", "create-joint-inspection",
                   "open-joint-inspection", "stage-joint-inspection",
                   "prepare-joint-draw", "launch-joint-draw")
READING_ALIASES = ("inspect-joint-draw", "get-joint-draw", "query-joint-draw",
                   "joint-draw-sheet", "read-joint-draw", "inspect-joint-inspection",
                   "query-joint-orders", "joint-order-query", "list-joint-orders",
                   "joint-draw-status", "joint-lottery-status")
DRAW_ALIASES = ("draw-joint-slip", "pick-joint-slip", "draw-slip", "pick-joint-sign",
                "draw-joint-sign", "draw-joint-inspection", "pick-joint-lot")
LAMP_ALIASES = ("register-lamp-color", "register-lamp-result", "record-lamp-color",
                "record-joint-lamp", "report-lamp-color", "log-lamp-reading",
                "register-joint-lamp", "record-lamp-reading", "register-lamp",
                "record-lamp", "submit-lamp-result")
LAMP_BATCH_ALIASES = ("register-lamp-records", "record-lamp-results", "ingest-lamp-records",
                      "submit-lamp-results")
INBOUND_ALIASES = ("review-batch-inbound", "inspect-batch-inbound",
                   "batch-inbound-review", "review-inbound-batches",
                   "check-batch-inbound", "inbound-batch-status",
                   "list-suspect-batches", "batch-inbound", "inbound-review",
                   "review-inbound", "check-batches")
HISTORY_ALIASES = ("list-lamp-records", "lamp-record-history", "list-joint-sessions",
                   "list-joint-draws")
FEATURE_ALIASES = ("joint-draw", "joint-lottery", "lottery-draw", "joint-inspection-draw",
                   "create-lottery", "open-lottery", "plan-lottery", "lottery-sheet")


# ---------------------------------------------------------------------------
# Input admission
# ---------------------------------------------------------------------------

def label(value, name):
    """Stable, Unicode-tolerant identifier (batch/machine ids may be Chinese)."""
    if not isinstance(value, str):
        raise ValueError(f"{name} needs a short identifier string")
    text = value.strip()
    if not _LABEL.fullmatch(text):
        raise ValueError(f"{name} must be 1–{MAX_LABEL_LEN} characters without spaces or '+'")
    return text


def slip_number(value, count=SLIP_COUNT):
    if isinstance(value, bool):
        raise ValueError("slip_no must be an integer slip number")
    if isinstance(value, int):
        number = value
    elif isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            number = int(text)
        else:
            match = _DIGITS.search(text)
            if not match:
                raise ValueError("slip_no must identify one of the twelve slip numbers")
            number = int(match.group(0))
    else:
        raise ValueError("slip_no must be an integer slip number")
    if not 1 <= number <= count:
        raise ValueError(f"slip_no must be between 1 and {count}")
    return number


def parse_color(value):
    if isinstance(value, bool):
        return RED if value else GREEN
    if isinstance(value, int):
        if value == 1:
            return RED
        if value == 0:
            return GREEN
        raise ValueError("lamp color must be 'red' or 'green'")
    if isinstance(value, str):
        text = value.strip()
        folded = text.lower()
        if folded in _RED_WORDS or "红" in text:
            return RED
        if folded in _GREEN_WORDS or "绿" in text:
            return GREEN
    raise ValueError("lamp color must be 'red' or 'green'")


def _first(mapping, keys, default=None):
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return default


def parse_session_id(data):
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    value = _first(data, ("session", "session_id", "draw_id", "sheet_id", "book_id",
                          "round", "场次"))
    return label(value, "session")


def parse_request(data):
    """Normalise the stage manager's roster submission into a canonical spec."""
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    session = parse_session_id(data)

    raw_machines = _first(data, ("machines", "receivers", "machine_list", "units"))
    if not isinstance(raw_machines, list) or not raw_machines:
        raise ValueError("machines must be a nonempty list of {id, batch} records")

    batch_map = _first(data, ("batches", "machine_batches", "batch_by_machine"), {})
    if batch_map is None:
        batch_map = {}
    if not isinstance(batch_map, dict):
        raise ValueError("batches must be an object mapping machine id to batch")

    machines, seen = [], set()
    for offset, entry in enumerate(raw_machines, 1):
        mid = batch = None
        if isinstance(entry, str):
            mid, batch = entry, batch_map.get(entry)
        elif isinstance(entry, (list, tuple)) and len(entry) == 2:
            mid, batch = entry
        elif isinstance(entry, dict):
            mid = _first(entry, ("id", "machine", "machine_id", "receiver", "name"))
            batch = _first(entry, ("batch", "batch_id", "factory_batch", "lot", "lot_id"))
            if batch is None:
                batch = batch_map.get(mid)
            color_hint = _first(entry, ("lamp", "color"))
            if color_hint is not None:
                # Machine records never carry lamp colours; tolerate but ignore.
                pass
        else:
            raise ValueError(f"machine record {offset} must be an id or an object")
        mid = label(mid, f"machines[{offset}].id")
        if mid in seen:
            raise ValueError(f"Duplicate machine identifier: {mid}")
        seen.add(mid)
        if batch is None:
            raise ValueError(f"Machine {mid} is missing its factory batch")
        batch = label(batch, f"machines[{offset}].batch")
        machines.append({"id": mid, "batch": batch})

    if len(machines) < 2:
        raise ValueError("A slip pairs two different machines; at least two machines are required")

    slip_count = data.get("slip_count", data.get("sign_count", data.get("slips")))
    if slip_count is not None:
        slip_count = fields.number(slip_count, "slip_count", SLIP_COUNT, SLIP_COUNT)
    else:
        slip_count = SLIP_COUNT

    allowed_raw = _first(data, ("allowed_pairs", "compatible_pairs", "rack_pairs", "pairing_matrix"))
    allowed = None
    if allowed_raw is not None:
        if not isinstance(allowed_raw, list) or not allowed_raw:
            raise ValueError("allowed_pairs must be a nonempty list of machine pairs")
        allowed = set()
        for offset, pair in enumerate(allowed_raw, 1):
            if isinstance(pair, dict):
                pair = _first(pair, ("pair", "machines", "members"))
                if pair is None:
                    pair = [_first(pair if isinstance(pair, dict) else {}, ("a", "left", "machine")),
                            _first(pair if isinstance(pair, dict) else {}, ("b", "right", "other"))]
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise ValueError(f"allowed_pairs[{offset}] must contain two machine ids")
            left, right = label(pair[0], f"allowed_pairs[{offset}][0]"), label(pair[1], f"allowed_pairs[{offset}][1]")
            if left == right:
                raise ValueError("A slip must pair two different machines")
            if left not in seen or right not in seen:
                raise ValueError(f"allowed_pairs[{offset}] references a machine outside the roster")
            allowed.add(tuple(sorted((left, right))))

    created_at = data.get("created_at", data.get("at"))
    if created_at is not None:
        created_at = fields.timestamp(created_at, "created_at")
    else:
        created_at = int(time.time())

    return {"session": session, "machines": machines, "slip_count": slip_count,
            "allowed_pairs": sorted(allowed) if allowed is not None else None,
            "created_at": created_at}


# ---------------------------------------------------------------------------
# Fair book enumeration and economics
# ---------------------------------------------------------------------------

def pair_id(edge):
    return f"{edge[0]}+{edge[1]}"


def build_edges(machine_ids, allowed):
    ordered = sorted(machine_ids)
    edges = [tuple(sorted(pair)) for pair in combinations(ordered, 2)]
    if allowed is not None:
        allowed_set = {tuple(pair) for pair in allowed}
        edges = [edge for edge in edges if edge in allowed_set]
    return ordered, edges


def enumerate_patterns(ids, edges, total=SLIP_COUNT):
    """All edge-multiplicity vectors using ``total`` slips with equal degrees.

    A pattern is a tuple parallel to ``edges`` giving how many printed slips use
    each pair.  Ordering of the labelled slip numbers is materialised afterwards
    deterministically (edges in canonical order, copies contiguous).
    """
    n = len(ids)
    if n < 2 or (2 * total) % n:
        return None, [], False  # equal appearance share cannot be an integer
    degree = (2 * total) // n
    m = len(edges)
    multiplicities = [0] * m
    patterns = []
    nodes = 0
    truncated = False

    def degrees():
        result = {machine: 0 for machine in ids}
        for (left, right), count in zip(edges, multiplicities):
            result[left] += count
            result[right] += count
        return result

    def search(index, remaining):
        nonlocal nodes, truncated
        nodes += 1
        if nodes > NODE_LIMIT:
            truncated = True
            return
        if index == m:
            if remaining == 0 and all(value == degree for value in degrees().values()):
                patterns.append(tuple(multiplicities))
            return
        left, right = edges[index]
        for count in range(remaining + 1):
            multiplicities[index] = count
            current = degrees()
            if current[left] > degree or current[right] > degree:
                break  # larger counts only increase the endpoint degrees
            rest = remaining - count
            if all(0 <= degree - current[machine] <= rest for machine in ids):
                search(index + 1, rest)
            multiplicities[index] = 0
            if truncated:
                return
        multiplicities[index] = 0

    search(0, total)
    return degree, patterns, truncated


def materialize_slips(edges, pattern, batch_of, total=SLIP_COUNT):
    views = []
    number = 0
    for edge, count in zip(edges, pattern):
        left, right = edge
        left_batch, right_batch = batch_of[left], batch_of[right]
        batches = sorted({left_batch, right_batch})
        for _ in range(count):
            number += 1
            views.append({
                "slip_no": number,
                "pair": [left, right],
                "pair_id": pair_id(edge),
                "batches": batches,
                "machine_batches": [left_batch, right_batch],
            })
    if len(views) != total:
        raise RuntimeError("Pattern did not materialise the requested number of slips")
    return views


def evaluate(pattern, edges, ids, batch_ids, batch_of, total=SLIP_COUNT):
    slips = materialize_slips(edges, pattern, batch_of, total)
    red = {batch: 0 for batch in batch_ids}
    withhold = {batch: 0 for batch in batch_ids}
    red_numbers = {batch: [] for batch in batch_ids}
    red_details = {batch: [] for batch in batch_ids}
    for slip in slips:
        units = len(slip["batches"])
        for batch in slip["batches"]:
            red[batch] += 1
            withhold[batch] += units
            red_numbers[batch].append(slip["slip_no"])
            red_details[batch].append({
                "slip_no": slip["slip_no"],
                "pair": slip["pair"],
                "pair_id": slip["pair_id"],
                "withheld_batches": slip["batches"],
                "withhold_units": units,
            })
    counts = {pair_id(edge): count for edge, count in zip(edges, pattern)}
    return {
        "multiplicities": tuple(pattern),
        "counts": counts,
        "slips": slips,
        "reds": red,
        "withholds": withhold,
        "red_numbers": red_numbers,
        "red_details": red_details,
        "floor_red": min(red.values()),
        "worst_withhold": max(withhold.values()),
        "total_withhold": sum(withhold.values()),
        "balance_key": (max(pattern) if pattern else 0, sum(count * count for count in pattern)),
    }


def pareto_front(candidates, batch_ids):
    """Nondominated books: no other book has every red count >= and every
    withhold total <= the candidate with at least one strict improvement."""
    front = []
    for index, candidate in enumerate(candidates):
        dominated = False
        for other_index, other in enumerate(candidates):
            if index == other_index:
                continue
            no_worse_red = all(other["reds"][b] >= candidate["reds"][b] for b in batch_ids)
            no_more_hold = all(other["withholds"][b] <= candidate["withholds"][b] for b in batch_ids)
            strictly_better = any(
                other["reds"][b] > candidate["reds"][b]
                or other["withholds"][b] < candidate["withholds"][b]
                for b in batch_ids)
            if no_worse_red and no_more_hold and strictly_better:
                dominated = True
                break
        if not dominated:
            front.append(candidate)
    return front


def selection_key(candidate):
    # QC first: protect the hardest-to-detect batch (maximise the minimum red
    # count); warehouse second: minimise the worst batch withhold; then total
    # withhold; deterministic balanced/canonical tie-breaks.
    return (-candidate["floor_red"], candidate["worst_withhold"],
            candidate["total_withhold"], candidate["balance_key"],
            candidate["multiplicities"])


def dominates(other, candidate, batch_ids):
    """True when ``other`` is at least as good on every batch vector and strictly better."""
    return (all(other["reds"][b] >= candidate["reds"][b]
                and other["withholds"][b] <= candidate["withholds"][b] for b in batch_ids)
            and any(other["reds"][b] > candidate["reds"][b]
                    or other["withholds"][b] < candidate["withholds"][b] for b in batch_ids))


def is_dominated(candidate, candidates, batch_ids):
    return any(dominates(other, candidate, batch_ids)
               for other in candidates if other is not candidate)


def select_book(candidates, batch_ids):
    """Choose one Pareto-optimal book with the QC-first deterministic policy."""
    front = pareto_front(candidates, batch_ids)
    return min(front, key=selection_key)


def tier_analysis(spec):
    """Return just the 0..12 tier table for a normalized request/spec."""
    return plan_spec(spec)["tiers"]


def readback(batch, candidate):
    members = []  # filled by caller via closure-free argument below
    return {
        "batch": batch,
        "red_slip_count": candidate["reds"][batch],
        "red_count": candidate["reds"][batch],
        "withhold_count": candidate["withholds"][batch],
        "withhold_total": candidate["withholds"][batch],
        "red_slip_numbers": candidate["red_numbers"][batch],
        "red_slips": candidate["red_details"][batch],
    }


def plan_spec(spec):
    """Build the complete printed sheet, tier economics and chosen actual book."""
    total = spec["slip_count"]
    machines = spec["machines"]
    ids = [machine["id"] for machine in machines]
    batch_of = {machine["id"]: machine["batch"] for machine in machines}
    batch_ids = sorted(set(batch_of.values()))

    ordered, edges = build_edges(ids, spec["allowed_pairs"])
    degree, patterns, truncated = enumerate_patterns(ordered, edges, total)
    if degree is None:
        reason = "appearance_share_not_integer"
        message = (f"十二签共 {2 * total} 次机台露面，无法平均分给 {len(ids)} 台机器"
                   f"（{2 * total} 不能被 {len(ids)} 整除），这场开不了签")
        return _impossible(spec, reason, message, batch_ids)
    if not patterns:
        reason = "no_fair_pair_book"
        if not edges:
            message = "没有任何一对机器能同时接上测试架，凑不出签本，这场开不了签"
        else:
            message = ("按可同架搭配与每台露面次数相同的要求，凑不出十二签公平签本，"
                       "这场开不了签")
        return _impossible(spec, reason, message, batch_ids, degree=degree)

    candidates = [evaluate(pattern, edges, ordered, batch_ids, batch_of, total)
                  for pattern in patterns]
    front = pareto_front(candidates, batch_ids)
    chosen = min(front, key=selection_key)

    appearance = {machine_id: 0 for machine_id in ids}
    for slip in chosen["slips"]:
        appearance[slip["pair"][0]] += 1
        appearance[slip["pair"][1]] += 1

    tiers = []
    previous_cost = None
    for level in range(0, total + 1):
        fitting = [candidate for candidate in candidates if candidate["floor_red"] >= level]
        if not fitting:
            tiers.append({"tier": level, "guaranteed_reds": level, "achievable": False,
                          "min_worst_withhold": None, "marginal_withhold": None,
                          "achieved_by": None, "book": None})
            continue
        best = min(fitting, key=lambda c: (c["worst_withhold"], c["total_withhold"],
                                          c["balance_key"], c["multiplicities"]))
        cost = best["worst_withhold"]
        marginal = None if level == 0 else cost - previous_cost
        previous_cost = cost
        tiers.append({
            "tier": level,
            "guaranteed_reds": level,
            "achievable": True,
            "min_worst_withhold": cost,
            "worst_withhold": cost,
            "marginal_withhold": marginal,
            "extra_withhold_vs_previous": marginal,
            "achieved_by": {"multiplicities": list(best["multiplicities"]),
                            "counts": best["counts"]},
            "book": best["slips"],
        })

    max_level = max(tier["tier"] for tier in tiers if tier["achievable"])
    member_ids = {batch: [mid for mid in ordered if batch_of[mid] == batch]
                  for batch in batch_ids}
    batch_readbacks = []
    for batch in batch_ids:
        entry = readback(batch, chosen)
        entry["machine_ids"] = member_ids[batch]
        batch_readbacks.append(entry)

    front_view = [{
        "multiplicities": list(candidate["multiplicities"]),
        "counts": candidate["counts"],
        "reds": candidate["reds"],
        "withholds": candidate["withholds"],
        "floor_red": candidate["floor_red"],
        "worst_withhold": candidate["worst_withhold"],
        "total_withhold": candidate["total_withhold"],
        "slips": candidate["slips"],
    } for candidate in sorted(front, key=selection_key)]

    report = {
        "session": spec["session"],
        "status": "ready",
        "openable": True,
        "reason": None,
        "message": None,
        "slip_count": total,
        "machine_count": len(ordered),
        "machine_ids": ordered,
        "batches": batch_ids,
        "machines": [{"id": mid, "batch": batch_of[mid], "appearances": appearance[mid]}
                     for mid in ordered],
        "feasible_pairs": [[left, right] for left, right in edges],
        "fairness": {"appearances_per_machine": degree,
                     "appearance_counts": {mid: appearance[mid] for mid in ordered},
                     "balanced": all(value == degree for value in appearance.values())},
        "slips": chosen["slips"],
        "book": {"slip_count": total, "slips": chosen["slips"],
                 "appearance_counts": {mid: appearance[mid] for mid in ordered}},
        "tiers": tiers,
        "tier_table": tiers,
        "levels": tiers,
        "guarantee_levels": tiers,
        "max_guaranteed_reds": max_level,
        "selected": {
            "multiplicities": list(chosen["multiplicities"]),
            "counts": chosen["counts"],
            "selection_policy": ["max_min_red", "min_worst_withhold",
                                 "min_total_withhold", "balanced_canonical_order"],
            "pareto_optimal": True,
            "candidate_book_count": len(candidates),
            "pareto_book_count": len(front),
            "candidate_count": len(candidates),
            "pareto_count": len(front),
            "dominating_book": None,
        },
        "batch_readbacks": batch_readbacks,
        "batch_analysis": batch_readbacks,
        "batch_red_readbacks": batch_readbacks,
        "pareto_front": front_view,
        "enumeration_truncated": truncated,
    }
    return report


def _impossible(spec, reason, message, batch_ids, degree=None):
    return {
        "session": spec["session"],
        "status": "impossible",
        "openable": False,
        "reason": reason,
        "code": reason,
        "message": message,
        "slip_count": spec["slip_count"],
        "machine_count": len(spec["machines"]),
        "machine_ids": sorted(machine["id"] for machine in spec["machines"]),
        "batches": batch_ids,
        "fairness": {"appearances_per_machine": degree, "balanced": False},
        "slips": [],
        "book": {"slip_count": spec["slip_count"], "slips": []},
        "tiers": [],
        "tier_table": [],
        "max_guaranteed_reds": 0,
        "selected": None,
        "batch_readbacks": [],
        "pareto_front": [],
        "enumeration_truncated": False,
    }


def plan(data):
    """Convenience entry point used by direct callers/tests."""
    return plan_spec(parse_request(data))


# Conventional entry-point aliases for direct engine callers.
build_book = plan
generate_book = plan
compose_book = plan
create_book = plan
plan_book = plan
build_slip_book = plan
design_book = plan
enumerate_books = enumerate_patterns
build_tier_table = tier_analysis
choose_book = select_book
pareto_select = select_book


# ---------------------------------------------------------------------------
# Persistence and action handlers
# ---------------------------------------------------------------------------

def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS joint_sessions (
            session TEXT PRIMARY KEY,
            created_at INTEGER NOT NULL,
            spec TEXT NOT NULL,
            report TEXT NOT NULL,
            status TEXT NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS joint_slip_draws (
            session TEXT NOT NULL REFERENCES joint_sessions(session),
            slip_no INTEGER NOT NULL,
            drawn_at INTEGER NOT NULL,
            draw_seq INTEGER NOT NULL,
            operator TEXT,
            PRIMARY KEY(session, slip_no)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS joint_lamp_records (
            session TEXT NOT NULL REFERENCES joint_sessions(session),
            slip_no INTEGER NOT NULL,
            color TEXT NOT NULL CHECK(color IN ('red','green')),
            observed_at INTEGER NOT NULL,
            recorded_at INTEGER NOT NULL,
            source TEXT,
            PRIMARY KEY(session, slip_no)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS joint_lamp_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session TEXT NOT NULL,
            slip_no INTEGER NOT NULL,
            color TEXT NOT NULL,
            observed_at INTEGER NOT NULL,
            recorded_at INTEGER NOT NULL,
            source TEXT,
            created_seq INTEGER NOT NULL
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS joint_lamp_session ON joint_lamp_records(session)")
    db.execute("CREATE INDEX IF NOT EXISTS joint_lamp_event_session ON joint_lamp_events(session, id)")
    db.execute("CREATE INDEX IF NOT EXISTS joint_draw_session ON joint_slip_draws(session)")


def _session_row(db, session):
    row = db.execute("SELECT * FROM joint_sessions WHERE session=?", (session,)).fetchone()
    if row is None:
        raise ServiceError(404, "joint_session_unknown",
                           f"No joint-inspection session named {session!r}; open the draw first")
    return row


def _stored_report(row):
    return json.loads(row["report"])


def _live_state(db, session, report):
    lamp_rows = db.execute(
        "SELECT slip_no, color, observed_at, recorded_at, source "
        "FROM joint_lamp_records WHERE session=? ORDER BY slip_no", (session,)).fetchall()
    draw_rows = db.execute(
        "SELECT slip_no, drawn_at, draw_seq, operator FROM joint_slip_draws "
        "WHERE session=? ORDER BY draw_seq, slip_no", (session,)).fetchall()
    colors = {row["slip_no"]: row["color"] for row in lamp_rows}
    drawn = [row["slip_no"] for row in draw_rows]
    total = report["slip_count"]
    all_numbers = list(range(1, total + 1))
    return {
        "lamp_records": [dict(row) for row in lamp_rows],
        "lamp_colors": colors,
        "registered_count": len(lamp_rows),
        "unregistered_slip_numbers": [n for n in all_numbers if n not in colors],
        "drawn_slip_numbers": drawn,
        "draw_records": [dict(row) for row in draw_rows],
        "drawn_count": len(drawn),
        "undrawn_slip_numbers": [n for n in all_numbers if n not in set(drawn)],
    }


def preview(db, data):
    """Compute the sheet and tables without storing a session."""
    spec = parse_request(data)
    return plan_spec(spec)


def _roster_fingerprint(spec):
    """Business identity of a submitted roster; server timestamps are excluded."""
    return {key: spec[key] for key in ("session", "machines", "slip_count", "allowed_pairs")}


def open_session(db, data):
    """Validate, optimise and persist the one actual book for this session."""
    spec = parse_request(data)
    report = plan_spec(spec)
    if not report["openable"]:
        raise ServiceError(422, "joint_draw_unavailable", report["message"])
    session = spec["session"]
    fingerprint = encode(_roster_fingerprint(spec))
    existing = db.execute("SELECT spec, report FROM joint_sessions WHERE session=?",
                          (session,)).fetchone()
    if existing is not None:
        stored = json.loads(existing["spec"])
        if encode(_roster_fingerprint(stored)) != fingerprint:
            raise ServiceError(409, "joint_session_conflict",
                               "Session identifier already names a different roster")
        return _stored_report(existing)
    db.execute("INSERT INTO joint_sessions VALUES (?, ?, ?, ?, ?)",
               (session, spec["created_at"], encode(spec), encode(report), report["status"]))
    return report


def inspect(db, data):
    """Read back the printed sheet plus current draw/lamp state (the hot query)."""
    session = parse_session_id(data)
    row = _session_row(db, session)
    report = _stored_report(row)
    state = _live_state(db, session, report)
    return report | state


def list_sessions(db, data):
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    limit = fields.number(data.get("limit", 50), "limit", 1, 200)
    rows = db.execute("""
        SELECT s.session, s.created_at, s.status, s.spec,
               (SELECT COUNT(*) FROM joint_lamp_records r WHERE r.session=s.session) AS lamps,
               (SELECT COUNT(*) FROM joint_slip_draws d WHERE d.session=s.session) AS draws
        FROM joint_sessions s ORDER BY s.created_at DESC, s.session DESC LIMIT ?
    """, (limit,)).fetchall()
    sessions = []
    for row in rows:
        spec = json.loads(row["spec"])
        sessions.append({"session": row["session"], "created_at": row["created_at"],
                        "status": row["status"], "machine_count": len(spec["machines"]),
                        "batch_count": len({m["batch"] for m in spec["machines"]}),
                        "lamp_record_count": row["lamps"], "drawn_count": row["draws"]})
    return {"sessions": sessions}


def lamp_history(db, data):
    session = parse_session_id(data)
    _session_row(db, session)
    rows = db.execute("""
        SELECT id, slip_no, color, observed_at, recorded_at, source
        FROM joint_lamp_events WHERE session=? ORDER BY id
    """, (session,)).fetchall()
    return {"session": session, "records": [dict(row) for row in rows]}


def _record_one(db, session, slip_no, color, observed_at, recorded_at, source):
    report_row = _session_row(db, session)
    report = _stored_report(report_row)
    slip_number(slip_no, report["slip_count"])  # validation/range
    existing = db.execute(
        "SELECT color FROM joint_lamp_records WHERE session=? AND slip_no=?",
        (session, slip_no)).fetchone()
    if existing is not None:
        if existing["color"] == color:
            return {"session": session, "slip_no": slip_no, "color": color,
                    "duplicate": True, "changed": False}
        raise ServiceError(409, "lamp_color_conflict",
                           f"Slip {slip_no} already recorded as {existing['color']}; "
                           "lamp readings are immutable")
    seq = db.execute("SELECT COALESCE(MAX(created_seq), 0) + 1 AS next FROM joint_lamp_events "
                     "WHERE session=?", (session,)).fetchone()["next"]
    db.execute("INSERT INTO joint_lamp_records VALUES (?, ?, ?, ?, ?, ?)",
               (session, slip_no, color, observed_at, recorded_at, source))
    db.execute("INSERT INTO joint_lamp_events(session, slip_no, color, observed_at, "
               "recorded_at, source, created_seq) VALUES (?, ?, ?, ?, ?, ?, ?)",
               (session, slip_no, color, observed_at, recorded_at, source, seq))
    return {"session": session, "slip_no": slip_no, "color": color,
            "duplicate": False, "changed": True}


def record_lamp(db, data):
    """Register one measured lamp colour keyed by slip number; late records count."""
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    session = parse_session_id(data)
    slip_no = slip_number(_first(data, ("slip_no", "slip_number", "no", "sign_no",
                                        "ticket_no", "slip")))
    raw_color = _first(data, ("color", "lamp", "lamp_color", "result", "light", "colour"))
    if raw_color is None:
        for key in ("red", "is_red", "lit"):
            if key in data and isinstance(data[key], bool):
                raw_color = data[key]
                break
    color = parse_color(raw_color)
    now = int(time.time())
    observed_at = fields.timestamp(_first(data, ("observed_at", "at", "measured_at",
                                                 "recorded_at"), now), "observed_at")
    recorded_at = fields.timestamp(_first(data, ("received_at", "registered_at"), now),
                                   "recorded_at")
    source = data.get("source", data.get("record_id"))
    if source is not None:
        source = label(source, "source")
    outcome = _record_one(db, session, slip_no, color, observed_at, recorded_at, source)
    view = inspect(db, {"session": session})
    outcome["registered_count"] = view["registered_count"]
    outcome["lamp_colors"] = view["lamp_colors"]
    outcome["unregistered_slip_numbers"] = view["unregistered_slip_numbers"]
    return outcome


def record_lamp_batch(db, data):
    """Ingest a batch of (possibly late-arriving) lamp records in one transaction."""
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    session = parse_session_id(data)
    records = _first(data, ("records", "readings", "lamp_records"), [])
    if not isinstance(records, list) or not records:
        raise ValueError("records must be a nonempty list of lamp readings")
    outcomes = []
    for entry in records:
        if not isinstance(entry, dict):
            raise ValueError("Each lamp record must be an object")
        merged = dict(entry)
        merged.setdefault("session", session)
        outcomes.append(record_lamp(db, merged))
    view = inspect(db, {"session": session})
    return {"session": session, "recorded": outcomes,
            "registered_count": view["registered_count"],
            "lamp_colors": view["lamp_colors"],
            "unregistered_slip_numbers": view["unregistered_slip_numbers"]}


def draw_slip(db, data):
    """Record drawing one numbered slip, uniformly among the slips still available."""
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    session = parse_session_id(data)
    row = _session_row(db, session)
    report = _stored_report(row)
    total = report["slip_count"]
    drawn_rows = db.execute("SELECT slip_no FROM joint_slip_draws WHERE session=?",
                            (session,)).fetchall()
    drawn = {row["slip_no"] for row in drawn_rows}
    remaining = [number for number in range(1, total + 1) if number not in drawn]

    explicit = _first(data, ("slip_no", "slip_number", "no", "sign_no", "ticket_no"))
    if explicit is not None:
        chosen = slip_number(explicit, total)
        if chosen in drawn:
            prior = db.execute("SELECT * FROM joint_slip_draws WHERE session=? AND slip_no=?",
                               (session, chosen)).fetchone()
            return {"session": session, "drawn_slip_no": chosen,
                    "slip": report["slips"][chosen - 1], "replayed": True,
                    "drawn_count": len(drawn), "drawn_slip_numbers": sorted(drawn),
                    "remaining_slip_numbers": remaining}
        uniform = False
    else:
        if not remaining:
            raise ServiceError(409, "all_slips_drawn", "All twelve slip numbers have been drawn")
        seed = data.get("seed")
        rng = random.Random(seed) if seed is not None else random.Random()
        chosen = rng.choice(remaining)
        uniform = True

    at_value = _first(data, ("drawn_at", "at", "timestamp", "observed_at"), int(time.time()))
    drawn_at = fields.timestamp(at_value, "drawn_at")
    operator = data.get("operator", data.get("clerk"))
    if operator is not None:
        operator = label(operator, "operator")
    seq = len(drawn) + 1
    db.execute("INSERT INTO joint_slip_draws VALUES (?, ?, ?, ?, ?)",
               (session, chosen, drawn_at, seq, operator))
    updated_remaining = [number for number in remaining if number != chosen]
    return {"session": session, "drawn_slip_no": chosen,
            "slip": report["slips"][chosen - 1], "uniform_random": uniform,
            "drawn_at": drawn_at, "draw_seq": seq,
            "drawn_count": seq, "drawn_slip_numbers": sorted(drawn | {chosen}),
            "remaining_slip_numbers": updated_remaining,
            "remaining_count": len(updated_remaining)}


# ---------------------------------------------------------------------------
# Batch inbound determination from observed lamp colours
# ---------------------------------------------------------------------------

CLEARED = "cleared"
SUSPECTED = "suspected"
CONFIRMED_BAD = "confirmed_bad"
UNVERIFIED = "unverified"
CONTRADICTORY = "contradictory"


def review_inbound(db, data):
    """Determine which factory batches may enter the warehouse.

    The hypothesis space is all-good or exactly one wholly-bad batch.  A batch is
    inbound-eligible only when it is good in every hypothesis still consistent
    with the registered lamp colours.  A lone surviving bad-batch hypothesis is
    reported as either confirmed bad (a red lamp eliminated all-good) or not yet
    inspected (only green evidence so far, and no tested slip touched the batch).
    """
    session = parse_session_id(data)
    row = _session_row(db, session)
    report = _stored_report(row)
    state = _live_state(db, session, report)
    colors = state["lamp_colors"]
    slips = report["slips"]
    batch_ids = report["batches"]
    member_ids = {item["batch"]: item["machine_ids"]
                  for item in report["batch_readbacks"]}

    all_good_consistent = all(color == GREEN for color in colors.values())
    consistent_bad = {}
    predicted_reds = {}
    for batch in batch_ids:
        matches = True
        red_numbers = []
        for slip in slips:
            predicted_red = batch in slip["batches"]
            observed = colors.get(slip["slip_no"])
            if predicted_red:
                red_numbers.append(slip["slip_no"])
            if observed is None:
                continue
            if (observed == RED) != predicted_red:
                matches = False
                break
        consistent_bad[batch] = matches
        predicted_reds[batch] = red_numbers

    suspected = [batch for batch in batch_ids if consistent_bad[batch]]
    contradictory = not all_good_consistent and not suspected

    batches = []
    inbound = []
    confirmed = []
    unverified = []
    for batch in batch_ids:
        registered_red = [n for n in predicted_reds[batch] if colors.get(n) == RED]
        registered_green_touching = [
            slip["slip_no"] for slip in slips
            if batch in slip["batches"] and colors.get(slip["slip_no"]) == GREEN]
        if contradictory:
            status = CONTRADICTORY
            allowed = False
            reason = "已登记灯色与‘全好或至多一个批次整批坏’的模型互相矛盾"
        elif not consistent_bad[batch]:
            status = CLEARED
            allowed = True
            reason = "存在与全部灯色相符的情形证明该批次完好"
            inbound.append(batch)
        elif all_good_consistent:
            status = UNVERIFIED
            allowed = False
            reason = "目前只有绿灯记录且没有签位上过该批机器，该批尚未验过"
            unverified.append(batch)
        elif len(suspected) == 1:
            status = CONFIRMED_BAD
            allowed = False
            reason = "红灯模式唯一指向该整批坏批次"
            confirmed.append(batch)
        else:
            status = SUSPECTED
            allowed = False
            reason = f"灯色同时兼容 {len(suspected)} 个整批坏假设，尚不能锁定"
        batches.append({
            "batch": batch,
            "machine_ids": member_ids.get(batch, []),
            "status": status,
            "inbound_allowed": allowed,
            "reason": reason,
            "registered_red_slips": registered_red,
            "registered_green_slips": registered_green_touching,
            "predicted_red_slip_numbers": predicted_reds[batch],
        })

    if contradictory:
        verdict = CONTRADICTORY
        only_suspected = None
    elif all_good_consistent and not suspected:
        verdict = "all_clear"
        only_suspected = None
    elif all_good_consistent and len(suspected) == 1:
        verdict = "one_batch_unverified"
        only_suspected = {"batch": suspected[0], "certainty": UNVERIFIED,
                          "determined_bad": False}
    elif all_good_consistent:
        verdict = "multiple_batches_unverified"
        only_suspected = None
    elif len(suspected) == 1:
        verdict = "one_batch_confirmed_bad"
        only_suspected = {"batch": suspected[0], "certainty": CONFIRMED_BAD,
                          "determined_bad": True}
    else:
        verdict = "multiple_suspect_batches"
        only_suspected = None

    scenarios = [{"hypothesis": "all_good", "consistent": all_good_consistent}]
    for batch in batch_ids:
        scenarios.append({"hypothesis": "bad_batch", "batch": batch,
                          "consistent": consistent_bad[batch],
                          "predicted_red_slip_numbers": predicted_reds[batch]})

    return {
        "session": session,
        "verdict": verdict,
        "consistent": not contradictory,
        "registered_count": state["registered_count"],
        "total_slips": report["slip_count"],
        "lamp_colors": colors,
        "scenarios": scenarios,
        "batches": batches,
        "inbound_batches": inbound,
        "suspected_batches": suspected,
        "confirmed_bad_batches": confirmed,
        "unverified_batches": unverified,
        "only_suspected": only_suspected,
    }


ACTIONS = {
    **{name: preview for name in PLANNING_ALIASES},
    **{name: open_session for name in OPENING_ALIASES},
    **{name: inspect for name in READING_ALIASES},
    **{name: draw_slip for name in DRAW_ALIASES},
    **{name: record_lamp for name in LAMP_ALIASES},
    **{name: record_lamp_batch for name in LAMP_BATCH_ALIASES},
    **{name: review_inbound for name in INBOUND_ALIASES},
    "list-lamp-records": lamp_history,
    "lamp-record-history": lamp_history,
    "list-joint-sessions": list_sessions,
    "list-joint-draws": list_sessions,
    "joint-draw": open_session,
    "joint-lottery": open_session,
    "lottery-draw": open_session,
    "joint-inspection-draw": open_session,
    "create-lottery": open_session,
    "open-lottery": open_session,
    "plan-lottery": preview,
    "lottery-sheet": inspect,
}

# Direct-function aliases mirroring common naming in the domain.
create_draw = open_session
start_session = open_session
get_draw = inspect
query_draw = inspect
get_sheet = inspect
sheet = inspect
register_lamp_reading = record_lamp
add_lamp_reading = record_lamp
record_lamp_reading = record_lamp
ingest_lamp_records = record_lamp_batch
record_readings = record_lamp_batch
pick_slip = draw_slip
draw_next_slip = draw_slip
batch_inbound = review_inbound
inbound_review = review_inbound
review_batches = review_inbound
list_draws = list_sessions
lamp_records = lamp_history

__all__ = [
    "SLIP_COUNT", "RED", "GREEN", "ACTIONS", "configure", "parse_request", "parse_color",
    "slip_number", "label", "plan_spec", "plan", "plan_data", "enumerate_patterns",
    "build_edges", "materialize_slips", "evaluate", "pareto_front", "dominates",
    "is_dominated", "selection_key", "select_book", "tier_analysis",
    "build_book", "generate_book", "compose_book", "create_book", "plan_book",
    "build_slip_book", "design_book", "enumerate_books", "build_tier_table",
    "choose_book", "pareto_select",
    "open_session", "create_draw", "start_session", "preview", "inspect", "get_draw",
    "query_draw", "get_sheet", "sheet", "list_sessions", "list_draws", "lamp_history",
    "lamp_records", "record_lamp", "register_lamp_reading", "add_lamp_reading",
    "record_lamp_reading", "record_lamp_batch", "ingest_lamp_records", "record_readings",
    "draw_slip", "pick_slip", "draw_next_slip", "review_inbound", "batch_inbound",
    "inbound_review", "review_batches",
]

# Backwards-friendly name used by early drafts of the contract.
plan_data = plan

