"""RideFlow: a ride-demand agent that remembers what it worked out, with Meko as its memory.

The idea, in five lines:
  1. A question becomes a slice of the data: which pickup point, which hours, which day.
  2. Before computing anything, the agent searches Meko for an answer already saved on that slice.
  3. If Meko has it, the answer comes back from memory. The data table is never read.
  4. If Meko does not, the agent reads the table, answers, and saves the answer to Meko.
  5. Ask the same slice a different way and it answers from memory, in one step.

Everything here is the standard library. The only service is Meko.

Setup and run:
    export MEKO_API_KEY=mko_tkn_your_key_here      # Meko portal: Settings, API Keys
    python3 rideflow.py "how bad is demand from the airport in the evening"
    python3 rideflow.py "evening at the airport, how bad is it"     # answered from Meko
    python3 rideflow.py --csv "Uber Request Data.csv" "and the city in the morning"

The data: the public Uber Request Data set, 6,745 requests between Bengaluru city and the airport,
11 to 15 July 2016. With no --csv it uses a sample built to the published totals, so the numbers
in a demo match the real set before you load it.
"""

import csv
import json
import math
import os
import re
import sys
import time
import urllib.request

# ---------------------------------------------------------------------------------------------
# 1. Settings. Everything you might want to change lives here.
# ---------------------------------------------------------------------------------------------

MCP_URL = os.environ.get("MEKO_MCP_URL", "https://mcp.mekodata.ai/mcp")
DATAPACK_ID = os.environ.get("MEKO_DATAPACK_ID", "4bd4392f-7248-4acb-ae37-8e180c003d81")
AGENT_ID = os.environ.get("MEKO_AGENT_ID", "rideflow_demo")

STATUSES = ("completed", "cancelled", "noCars")
PICKUPS = ("City", "Airport")

# The words that turn a question into a time window. First match wins, so the narrower
# phrases come first ("late night" before "night").
WINDOWS = [
    (r"\blate night\b", [23, 0, 1, 2], "23:00 to 03:00"),
    (r"\b(peak|rush|busy hours)\b", [5, 6, 7, 8, 9, 17, 18, 19, 20], "05:00 to 10:00 and 17:00 to 21:00"),
    (r"\bmorning\b", [5, 6, 7, 8, 9], "05:00 to 10:00"),
    (r"\bafternoon\b", [12, 13, 14, 15, 16], "12:00 to 17:00"),
    (r"\bevening\b", [17, 18, 19, 20], "17:00 to 21:00"),
    (r"\bnight\b", [22, 23, 0, 1, 2, 3], "22:00 to 04:00"),
]
DAYS = [
    (r"\b(mon|monday)\b", 0, "Monday 11 Jul"),
    (r"\b(tue|tuesday)\b", 1, "Tuesday 12 Jul"),
    (r"\b(wed|wednesday)\b", 2, "Wednesday 13 Jul"),
    (r"\b(thu|thursday)\b", 3, "Thursday 14 Jul"),
    (r"\b(fri|friday)\b", 4, "Friday 15 Jul"),
]

# Published totals for the Uber Request Data set: City 3,500 requests, Airport 3,245.
# Each pickup point splits into completed, cancelled and no cars available.
PUBLISHED = {"City": (1502, 1064, 934), "Airport": (1330, 198, 1717)}
# How demand is spread across the day, before outcomes change the shape.
HOUR_SHAPE = {
    "City": [2, 1.5, 1, 1, 2, 5, 12, 20, 24, 22, 18, 15, 14, 13, 13, 14, 17, 22, 24, 23, 19, 14, 9, 5],
    "Airport": [4, 2.5, 1.5, 1.5, 4, 10, 20, 26, 28, 25, 20, 16, 14, 13, 13, 15, 18, 22, 24, 22, 18, 14, 10, 6],
}


# ---------------------------------------------------------------------------------------------
# 2. Meko: the memory layer. Three calls: open a session, save a memory, search memories.
#
# Meko speaks MCP (Model Context Protocol) over HTTPS. That is JSON-RPC: post a JSON object,
# get a JSON object back. The replies arrive as a server-sent event stream, which is why the
# reply is read line by line below instead of with one json.loads.
# ---------------------------------------------------------------------------------------------

def api_key():
    """The key comes from the environment first, then from a local file for convenience."""
    key = os.environ.get("MEKO_API_KEY", "").strip()
    if key:
        return key
    beside = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".meko_key")
    if os.path.exists(beside):
        return open(beside, encoding="utf-8").read().strip()
    raise SystemExit(
        "No Meko API key. Create one in the Meko portal under Settings, API Keys, then\n"
        "  export MEKO_API_KEY=mko_tkn_...\n"
        "or save it on one line in a file called .meko_key next to this script."
    )


class Meko:
    """A very small MCP client, only as much as this demo needs."""

    def __init__(self):
        self.session = None
        self.next_id = 1
        self.conversation_id = None
        self._send({"jsonrpc": "2.0", "id": self.next_id, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "rideflow", "version": "1.0"},
        }})
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _send(self, payload):
        """Post one JSON-RPC message and return the result object."""
        headers = {
            "Authorization": "Bearer " + api_key(),
            "User-Agent": "rideflow/1.0",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        request = urllib.request.Request(MCP_URL, data=json.dumps(payload).encode(),
                                         headers=headers, method="POST")
        with urllib.request.urlopen(request, timeout=60) as response:
            self.session = response.headers.get("Mcp-Session-Id") or self.session
            raw = response.read().decode()
        if "id" not in payload:          # a notification, such as "initialized", has no reply
            return None
        for line in raw.splitlines():
            if not line.startswith("data:"):
                continue
            try:
                message = json.loads(line[5:].strip())
            except json.JSONDecodeError:
                continue
            if "error" in message:
                raise RuntimeError("Meko error: " + json.dumps(message["error"]))
            if "result" in message:
                return message["result"]
        raise RuntimeError("Meko sent no result: " + raw[:200])

    def tool(self, name, arguments):
        """Call one Meko tool and return its text reply."""
        self.next_id += 1
        result = self._send({"jsonrpc": "2.0", "id": self.next_id, "method": "tools/call",
                             "params": {"name": name, "arguments": arguments}})
        return "\n".join(part.get("text", "") for part in result.get("content", [])
                         if isinstance(part, dict))

    def conversation(self):
        """Meko hangs memories on a conversation. One per session is enough for a demo."""
        if not self.conversation_id:
            reply = self.tool("conversation_create", {
                "agent_id": AGENT_ID, "datapack_id": DATAPACK_ID,
                "session_id": "rideflow-demo", "title": "RideFlow demo",
            })
            try:
                payload = json.loads(reply)
            except json.JSONDecodeError:
                payload = {}
            self.conversation_id = (payload.get("conversation_id")
                                    or (payload.get("conversation") or {}).get("conversation_id")
                                    or payload.get("id"))
            if not self.conversation_id:
                raise RuntimeError("Could not open a Meko conversation: " + reply[:300])
        return self.conversation_id

    def save(self, text):
        """memory_add: store one line as a memory."""
        return self.tool("memory_add", {
            "text": text, "datapack_id": DATAPACK_ID, "agent_id": AGENT_ID,
            "conversation_id": self.conversation(),
        })

    def search(self, query, limit=5):
        """memory_search: Meko ranks its memories against the question and returns the closest."""
        started = time.time()
        reply = self.tool("memory_search", {
            "query": query, "datapack_id": DATAPACK_ID, "agent_id": AGENT_ID,
            "limit": limit, "conversation_id": self.conversation(),
        })
        took_ms = round((time.time() - started) * 1000)
        try:
            rows = json.loads(reply).get("results") or []
        except (json.JSONDecodeError, AttributeError):
            rows = []
        return [row.get("memory", "") for row in rows], took_ms

    def forget_all(self):
        """Delete this demo's memories, so a recording can start from a clean slate."""
        return self.tool("memory_delete_all", {
            "datapack_id": DATAPACK_ID, "agent_id": AGENT_ID, "conversation_id": self.conversation(),
        })


# ---------------------------------------------------------------------------------------------
# 3. The data. Either the real CSV, rolled up once, or a sample that matches the published totals.
# ---------------------------------------------------------------------------------------------

def spread(total, weights):
    """Split a total across buckets by weight, keeping whole numbers that add up to the total."""
    scale = sum(weights)
    raw = [total * weight / scale for weight in weights]
    counts = [math.floor(value) for value in raw]
    leftover = total - sum(counts)
    order = sorted(range(len(raw)), key=lambda i: raw[i] - counts[i], reverse=True)
    for index in order[:leftover]:
        counts[index] += 1
    return counts


def outcome_shape(pickup, status):
    """Outcomes are not evenly spread across the day: the airport runs out of cars in the
    evening, the city cancels more in the peaks. This is what makes the hour slices interesting."""
    shape = [1.0] * 24
    for hour in range(24):
        if pickup == "Airport":
            if status == "noCars":
                shape[hour] = 0.78 if 5 <= hour <= 10 else (1.0 if 11 <= hour <= 16 else (1.22 if 17 <= hour <= 21 else 0.95))
            elif status == "cancelled":
                shape[hour] = 0.85 if 5 <= hour <= 10 else (1.15 if 11 <= hour <= 16 else 1.0)
        else:
            if status == "cancelled":
                shape[hour] = 1.28 if (7 <= hour <= 10 or 17 <= hour <= 21) else 0.88
            elif status == "noCars":
                shape[hour] = 1.18 if (11 <= hour <= 16 or hour >= 22 or hour <= 4) else 0.92
    return shape


def sample_table():
    """A sample of 6,745 requests built to the published totals."""
    by_hour, by_day = {}, {}
    for pickup, totals in PUBLISHED.items():
        by_hour[pickup] = {}
        by_day[pickup] = {}
        for status, total in zip(STATUSES, totals):
            weights = [HOUR_SHAPE[pickup][hour] * outcome_shape(pickup, status)[hour] for hour in range(24)]
            by_hour[pickup][status] = spread(total, weights)
            by_day[pickup][status] = spread(total, [1.0, 1.0, 1.0, 1.05, 1.12 * (1.08 if status == "noCars" else 1.0)])
    return {"rows": sum(sum(t) for t in PUBLISHED.values()), "source": "sample (published totals)",
            "tag": "sample", "by_hour": by_hour, "by_day": by_day}


def load_csv(path):
    """Roll the real Uber Request Data CSV up once: pickup point by hour by status."""
    by_hour = {pickup: {status: [0] * 24 for status in STATUSES} for pickup in PICKUPS}
    by_day = {}
    rows = 0
    with open(path, newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        columns = {name.lower(): name for name in (reader.fieldnames or [])}
        pickup_col = next((name for key, name in columns.items() if "pickup" in key), None)
        status_col = next((name for key, name in columns.items() if "status" in key), None)
        stamp_col = next((name for key, name in columns.items() if "request" in key and "time" in key), None)
        if not (pickup_col and status_col and stamp_col):
            raise SystemExit("The CSV needs the columns Pickup point, Status and Request timestamp.")
        for row in reader:
            pickup = ("Airport" if "airport" in (row.get(pickup_col) or "").lower()
                      else "City" if "city" in (row.get(pickup_col) or "").lower() else None)
            status_text = (row.get(status_col) or "").lower()
            status = ("completed" if "complete" in status_text else
                      "cancelled" if "cancel" in status_text else
                      "noCars" if "no car" in status_text else None)
            stamp = (row.get(stamp_col) or "").strip()
            match = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})\s+(\d{1,2}):", stamp) or \
                    re.match(r"^(\d{4})-(\d{2})-(\d{2})[ T](\d{1,2}):", stamp)
            if not pickup or not status or not match:
                continue
            day, month, hour = (int(match.group(1)), int(match.group(2)), int(match.group(4))) \
                if "/" in stamp[:5] else (int(match.group(3)), int(match.group(2)), int(match.group(4)))
            if not 0 <= hour <= 23:
                continue
            by_hour[pickup][status][hour] += 1
            by_day.setdefault((month, day), {p: {s: 0 for s in STATUSES} for p in PICKUPS})
            by_day[(month, day)][pickup][status] += 1
            rows += 1
    days = sorted(by_day)[:5]
    return {
        "rows": rows,
        "source": os.path.basename(path),
        "tag": os.path.basename(path),
        "by_hour": by_hour,
        "by_day": {pickup: {status: [by_day[day][pickup][status] for day in days] for status in STATUSES}
                   for pickup in PICKUPS},
    }


# ---------------------------------------------------------------------------------------------
# 4. Reading a question. No model here: a few patterns pick out the pickup point and the hours.
# ---------------------------------------------------------------------------------------------

def read_question(text):
    """Turn plain English into the slice it is asking about."""
    lower = text.lower()
    if "airport" in lower:
        pickups = ["Airport"]
    elif re.search(r"city|downtown|town", lower):
        pickups = ["City"]
    else:
        pickups = list(PICKUPS)

    day = next(((index, label) for pattern, index, label in DAYS if re.search(pattern, lower)), None)
    hours, window = None, "all hours"
    for pattern, candidate, label in WINDOWS:
        if re.search(pattern, lower):
            hours, window = candidate, label
            break
    if hours is None and day is None:
        clock = re.search(r"\b(\d{1,2})(?::00)?\s*(am|pm)\b", lower)
        if clock:
            hour = int(clock.group(1)) % 12 + (12 if clock.group(2) == "pm" else 0)
            hours, window = [hour], f"{hour:02d}:00 to {(hour + 1) % 24:02d}:00"

    who = "City and Airport pickups" if len(pickups) == 2 else f"{pickups[0]} pickups"
    if day:
        label = f"{who}, {day[1]}, all hours"
        key = f"{'+'.join(pickups)}~d{day[0]}"
        hours = None
    else:
        label = f"{who}, {window}"
        key = f"{'+'.join(pickups)}~{','.join(str(h) for h in hours) if hours else 'all'}"
    return {"text": text, "pickups": pickups, "hours": hours,
            "day": day[0] if day else None, "label": label, "key": key}


# ---------------------------------------------------------------------------------------------
# 5. Answering it from the table.
# ---------------------------------------------------------------------------------------------

def count_slice(table, slice_of):
    """Add up the three outcomes for one slice, plus the same pickup point's own baseline."""
    counts = {status: 0 for status in STATUSES}
    for pickup in slice_of["pickups"]:
        source = table["by_day"] if slice_of["day"] is not None else table["by_hour"]
        for status in STATUSES:
            series = source[pickup][status]
            if slice_of["day"] is not None:
                counts[status] += series[slice_of["day"]] if slice_of["day"] < len(series) else 0
            elif slice_of["hours"]:
                for hour in slice_of["hours"]:
                    counts[status] += series[hour]
            else:
                counts[status] += sum(series)
    requests = sum(counts.values())
    baseline_requests = sum(sum(table["by_hour"][p][s]) for p in slice_of["pickups"] for s in STATUSES)
    baseline_unserved = sum(sum(table["by_hour"][p][s]) for p in slice_of["pickups"]
                            for s in STATUSES if s != "completed")
    return {
        "requests": requests, **counts,
        "unserved": round((counts["cancelled"] + counts["noCars"]) / requests * 100) if requests else 0,
        "baseline": round(baseline_unserved / baseline_requests * 100) if baseline_requests else 0,
    }


def worst_hour(table, slice_of):
    """The hour inside the window where the fewest people got a car."""
    if slice_of["day"] is not None:
        return None
    worst = None
    for hour in slice_of["hours"] or range(24):
        requests = sum(table["by_hour"][p][s][hour] for p in slice_of["pickups"] for s in STATUSES)
        unserved = sum(table["by_hour"][p][s][hour] for p in slice_of["pickups"] for s in STATUSES
                       if s != "completed")
        if requests < 20:
            continue
        share = round(unserved / requests * 100)
        if worst is None or share > worst["unserved"]:
            worst = {"hour": hour, "requests": requests, "unserved": share}
    return worst


def write_answer(slice_of, counts, worst):
    """The answer in words, with the numbers the table just produced."""
    def share(value):
        return round(value / counts["requests"] * 100) if counts["requests"] else 0

    who = "pickups" if len(slice_of["pickups"]) == 2 else f"{slice_of['pickups'][0]} pickups"
    sentence = (
        f"{slice_of['label']}: {counts['requests']:,} requests. "
        f"{counts['completed']:,} got a car ({share(counts['completed'])}%), "
        f"{counts['cancelled']:,} were cancelled ({share(counts['cancelled'])}%), and "
        f"{counts['noCars']:,} found no cars ({share(counts['noCars'])}%). "
    )
    if counts["unserved"] == counts["baseline"]:
        sentence += f"So {counts['unserved']}% went unserved here, the same as across all {who} in the data."
    else:
        sentence += (f"So {counts['unserved']}% went unserved here, against {counts['baseline']}% "
                     f"across all {who} in the data.")
    if worst:
        sentence += (f" The worst hour inside that window is {worst['hour']:02d}:00, at "
                     f"{worst['unserved']}% unserved out of {worst['requests']} requests.")
    return sentence


# ---------------------------------------------------------------------------------------------
# 6. The record format. One line, pipe separated, so a person can read it and code can parse it.
#    The slice key is what makes memory exact: Meko finds similar records, the key proves it.
# ---------------------------------------------------------------------------------------------

def to_record(slice_of, counts, answer, data_tag):
    hours = ",".join(str(h) for h in slice_of["hours"]) if slice_of["hours"] else "all"
    fields = [
        "RIDEFLOW",
        f"key={slice_of['key']}",
        f"data={data_tag}",
        f"pickup={slice_of['pickups'][0] if len(slice_of['pickups']) == 1 else 'both'}",
        f"hours={hours}",
        f"day={slice_of['day'] if slice_of['day'] is not None else '-'}",
        f"requests={counts['requests']}",
        f"completed={counts['completed']}",
        f"cancelled={counts['cancelled']}",
        f"no_cars={counts['noCars']}",
        f"unserved={counts['unserved']}",
        f"label={slice_of['label']}",
        f"question={slice_of['text']}",
        f"answer={answer}",
    ]
    return "|".join(fields)


def from_record(text):
    """Read a record back. Returns None for anything that is not one of ours."""
    if "RIDEFLOW" not in text:
        return None
    fields, answer = {}, ""
    for chunk in text.split("|"):
        if "=" not in chunk:
            continue
        key, value = chunk.split("=", 1)
        if key == "answer":
            answer = value
        else:
            fields[key.strip()] = value.strip()
    try:
        return {"key": fields["key"], "data": fields.get("data", ""), "label": fields.get("label", ""), "answer": answer,
                "counts": {"requests": int(fields.get("requests", 0)),
                           "completed": int(fields.get("completed", 0)),
                           "cancelled": int(fields.get("cancelled", 0)),
                           "noCars": int(fields.get("no_cars", 0)),
                           "unserved": int(fields.get("unserved", 0))}}
    except (KeyError, ValueError):
        return None


# ---------------------------------------------------------------------------------------------
# 7. The loop.
# ---------------------------------------------------------------------------------------------

def ask(question, table, meko):
    """One question, start to finish. Returns the answer and what it cost to produce it."""
    started = time.time()
    slice_of = read_question(question)
    steps = [f"Read the question and fix the slice: {slice_of['label']}."]

    found, search_ms = meko.search(question)
    steps.append(f"Searched Meko for this slice ({search_ms} ms, {len(found)} records came back).")

    for text in found:
        record = from_record(text)
        # Both must match: the slice, and the data the answer was computed from. A record saved
        # from the sample must not answer a question about the real CSV.
        if record and record["key"] == slice_of["key"] and record["data"] == table["tag"]:
            steps.append("Meko had this slice saved. Answered from the record, nothing recomputed.")
            return {"question": question, "answer": record["answer"], "counts": record["counts"],
                    "slice": record["label"], "source": "meko", "steps": steps,
                    "turns": 2, "table_reads": 0, "tokens": max(1, len(record["answer"]) // 4),
                    "ms": round((time.time() - started) * 1000), "search_ms": search_ms}

    steps.append("Meko had nothing for this slice yet.")
    counts = count_slice(table, slice_of)
    answer = write_answer(slice_of, counts, worst_hour(table, slice_of))
    steps.append("Read the hour table and added up the three outcomes.")
    record = to_record(slice_of, counts, answer, table["tag"])
    meko.save(record)
    steps.append("Answered, then saved the record to Meko so the next ask is cheap.")
    tokens = max(1, len(json.dumps(table["by_hour"])) // 4)
    return {"question": question, "answer": answer, "counts": counts, "slice": slice_of["label"],
            "source": "computed", "steps": steps, "turns": 4, "table_reads": 1, "tokens": tokens,
            "ms": round((time.time() - started) * 1000), "search_ms": search_ms, "record": record}


# ---------------------------------------------------------------------------------------------
# 8. The runner. Ask one or more questions, then print the table to measure them by.
# ---------------------------------------------------------------------------------------------

def print_table(results):
    """The table to screenshot: what each answer cost, in turns, table reads, tokens and time."""
    header = f"{'question':44}  {'answered by':11}  {'turns':>5}  {'table reads':>11}  {'tokens read':>11}  {'time':>8}"
    print("\n" + header)
    print("-" * len(header))
    for result in results:
        question = result["question"] if len(result["question"]) <= 44 else result["question"][:41] + "..."
        print(f"{question:44}  {result['source']:11}  {result['turns']:>5}  {result['table_reads']:>11}"
              f"  {result['tokens']:>11,}  {str(result['ms']) + ' ms':>8}")
    computed = [r for r in results if r["source"] == "computed"]
    from_meko = [r for r in results if r["source"] == "meko"]
    if computed and from_meko:
        saved_reads = sum(r["table_reads"] for r in computed) / len(computed) - \
            sum(r["table_reads"] for r in from_meko) / len(from_meko)
        print(f"\nMemory saved {saved_reads:.0f} table read(s) per repeat question, "
              f"and {sum(r['turns'] for r in computed) / len(computed) - sum(r['turns'] for r in from_meko) / len(from_meko):.0f} turn(s) of the loop.")


def main(argv):
    questions = [arg for arg in argv if not arg.startswith("--")]
    csv_path = None
    if "--csv" in argv:
        csv_path = argv[argv.index("--csv") + 1]
        questions = [q for q in questions if q != csv_path]
    if "--reset" in argv:
        Meko().forget_all()
        print("Cleared this demo's memories in Meko.")
        if not questions:
            return 0
    if not questions:
        print(__doc__)
        return 1

    table = load_csv(csv_path) if csv_path else sample_table()
    print(f"Data: {table['rows']:,} requests from {table['source']}")
    meko = Meko()
    results = []
    for question in questions:
        result = ask(question, table, meko)
        results.append(result)
        print(f"\nQ: {question}")
        print(f"   answered from: {result['source']}  ({result['slice']})")
        for number, step in enumerate(result["steps"], 1):
            print(f"   {number}. {step}")
        print(f"\n   {result['answer']}")
    print_table(results)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
