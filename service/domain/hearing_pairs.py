"""Match hearing receivers to charged, compatible cradle banks and reconcile kit counts."""
from collections import Counter, defaultdict

from . import diagnostics as diag, inventory as fields


REQUIRED = ("channels", "sets", "minimum_charge")
OPTIONAL = ("limit",)
ASSET = ("id", "kind", "socket", "channel", "charge", "enabled", "ports")
MEASURED = ("event", "receiver", "cradle", "channel", "units", "issued", "returned", "on_hand")


def asset(data):
    fields.fields(data, ASSET)
    kind = data["kind"]
    if kind not in ("receiver", "cradle"):
        raise ValueError("kind must be receiver or cradle")
    ports = fields.number(data["ports"], "ports", 0, 12)
    if (kind == "receiver" and ports != 0) or (kind == "cradle" and ports == 0):
        raise ValueError("Only charging cradles carry physical ports")
    return {"id": fields.token(data["id"], "id"), "kind": kind, "socket": fields.token(data["socket"], "socket"),
            "channel": fields.token(data["channel"], "channel"), "charge": fields.number(data["charge"], "charge", 0, 100),
            "enabled": fields.boolean(data["enabled"], "enabled"), "ports": ports}


def measurement(data):
    fields.fields(data, MEASURED)
    result = {name: fields.token(data[name], name) for name in MEASURED[:4]}
    result.update({name: fields.number(data[name], name, 0, 100) for name in MEASURED[4:]})
    return result


def compatible(receiver, cradle, channel):
    return (receiver["kind"] == "receiver" and cradle["kind"] == "cradle" and receiver["socket"] == cradle["socket"]
            and receiver["channel"] == channel and cradle["channel"] in (channel, "any"))


def analyze(catalog, rows):
    problems, used, loads = [], Counter(), defaultdict(list)
    receiver_events = defaultdict(list)
    for row in rows:
        receiver, cradle = (catalog.get(row[name]) for name in ("receiver", "cradle"))
        event = row["event"]
        if not (receiver and cradle):
            problems.append(diag.finding("inventory_reference", event, int(receiver is None) + int(cradle is None),
                                         {key: row[key] for key in ("receiver", "cradle")}))
            continue
        if not compatible(receiver, cradle, row["channel"]):
            problems.append(diag.finding("pairing", event, 1, {"channel": row["channel"], "receiver_socket": receiver["socket"],
                                                               "cradle_socket": cradle["socket"]}))
        if row["issued"] > 0 and not (receiver["enabled"] and cradle["enabled"]):
            problems.append(diag.finding("disabled_checkout", event, row["issued"], {"receiver": receiver["id"], "cradle": cradle["id"]}))
        balance = row["units"] - row["issued"] + row["returned"] - row["on_hand"]
        if balance:
            problems.append(diag.finding("stock_conservation", event, abs(balance), {"balance": balance, "measured": row["on_hand"]}))
        if row["returned"] > row["issued"]:
            problems.append(diag.finding("unissued_return", event, row["returned"] - row["issued"], {"returned": row["returned"]}))
        used[row["receiver"]] += row["units"]
        receiver_events[row["receiver"]].append(event)
        loads[row["cradle"]].append(row["issued"] - row["returned"])
    for receiver, count in used.items():
        evidence = receiver_events[receiver]
        if count > 1 or len(evidence) > 1:
            problems.append(diag.finding("receiver_duplicate", receiver, max(count, len(evidence)) - 1,
                                         {"units": count, "capacity": 1, "events": evidence}))
    for cradle, debits in loads.items():
        employed = sum(max(0, item) for item in debits)
        ports = catalog[cradle]["ports"]
        if employed > ports:
            problems.append(diag.finding("cradle_overbooked", cradle, employed - ports, {"used_ports": employed, "ports": ports}))
    return problems


def query(data):
    return {"channels": fields.tags(data["channels"], "channels", 4), "sets": fields.number(data["sets"], "sets", 1, 5),
            "minimum_charge": fields.number(data["minimum_charge"], "minimum_charge", 10, 100),
            "limit": fields.number(data.get("limit", 4), "limit", 1, 8)}


def staging(rows):
    receiver_hand, used_ports = {}, Counter()
    for row in rows:
        receiver_hand[row["receiver"]] = row["on_hand"]
        used_ports[row["cradle"]] += row["issued"] - row["returned"]
    return receiver_hand, used_ports


def assignments(pool, ports):
    remaining = Counter(ports)
    chosen = []
    for receiver, cradles in sorted(pool, key=lambda item: (len(item[1]), item[0]["id"])):
        chosen.append((receiver, cradles))

    def fill(offset):
        if offset == len(chosen):
            return []
        receiver, candidates = chosen[offset]
        for cradle in candidates:
            if remaining[cradle["id"]] <= 0:
                continue
            remaining[cradle["id"]] -= 1
            tail = fill(offset + 1)
            remaining[cradle["id"]] += 1
            if tail is not None:
                return [(receiver, cradle), *tail]
        return None

    return fill(0)


def rank(catalog, rows, request, at):
    stocks, used = staging(rows)
    cradles = [row for row in catalog.values() if row["kind"] == "cradle" and row["enabled"]]
    ports = {row["id"]: row["ports"] - used[row["id"]] for row in cradles}
    candidates = []
    for item in catalog.values():
        if item["kind"] != "receiver" or not item["enabled"] or stocks.get(item["id"], 0) != 1:
            continue
        if item["charge"] < request["minimum_charge"] or item["channel"] not in request["channels"]:
            continue
        available = [cradle for cradle in cradles if ports[cradle["id"]] > 0 and compatible(item, cradle, item["channel"])]
        if available:
            candidates.append((item, available))
    candidates.sort(key=lambda item: (-item[0]["charge"], item[0]["id"]))
    found = []
    def marks(pool):
        charge = [receiver["charge"] for receiver, _ in pool]
        return (min(charge) * 6 + sum(charge)) if charge else 0

    def search(index, group):
        missing = request["sets"] - len(group)
        if missing:
            viable = candidates[index:]
            if len(viable) < missing:
                return
            have = {receiver["channel"] for receiver, _ in group}
            absent = set(request["channels"]) - have
            if len(absent) > missing or absent - {receiver["channel"] for receiver, _ in viable}:
                return
            if len(found) == request["limit"]:
                optimistic = [*group, *viable[:missing]]
                best_score = marks(optimistic)
                possible_id = "+".join(sorted([*(item[0]["id"] for item in group),
                                               *sorted(item[0]["id"] for item in viable)[:missing]]))
                if (-best_score, possible_id) >= (-found[-1]["score"], found[-1]["id"]):
                    return
            for jump in range(index, len(candidates) - missing + 1):
                branch = [*group, candidates[jump]]
                if assignments(branch, ports) is not None:
                    search(jump + 1, branch)
            return
        if set(request["channels"]) != {receiver["channel"] for receiver, _ in group}:
            return
        paired = assignments(group, ports)
        identity = "+".join(sorted(receiver["id"] for receiver, _ in paired))
        pairs = [{"receiver": receiver["id"], "cradle": cradle["id"], "remaining_charge": receiver["charge"],
                  "channel": receiver["channel"]} for receiver, cradle in paired]
        found.append({"id": identity, "score": marks(group), "pairs": pairs})
        found.sort(key=lambda item: (-item["score"], item["id"]))
        del found[request["limit"]:]

    search(0, [])
    return sorted(found, key=lambda item: (-item["score"], item["id"]))


def supply(db, data):
    fields.fields(data, ("stream", "channels"))
    channels = fields.tags(data["channels"], "channels", 4)
    from . import observations
    frame = observations.current_version(db, fields.token(data["stream"], "stream"))
    inventory = observations.known_inventory(db, frame)
    hand, ports = staging(frame.rows)
    availability = {}
    for channel in channels:
        receivers = [row for row in inventory.values() if row["kind"] == "receiver" and row["enabled"] and row["channel"] == channel and hand.get(row["id"]) == 1]
        matching_cradles = [row for row in inventory.values() if row["kind"] == "cradle" and row["enabled"]
                            and any(compatible(receiver, row, channel) for receiver in receivers)]
        availability[channel] = {"receivers": len(receivers), "compatible_free_ports": sum(max(0, cradle["ports"] - ports[cradle["id"]]) for cradle in matching_cradles)}
    return frame.describe() | {"channel_supply": availability}


ACTIONS = {"inspect-hearing-channel-supply": supply}
