import json
import sys

import psycopg
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

tid = sys.argv[1]
ser = JsonPlusSerializer(pickle_fallback=True)
with psycopg.connect("postgresql://postgres:postgres@db:5432/postgres") as c:
    rows = c.execute(
        "select channel, type, blob from checkpoint_writes "
        "where thread_id like %s order by checkpoint_ns, idx",
        (f"%{tid}%",),
    ).fetchall()
    blobs = c.execute(
        "select channel, type, blob from checkpoint_blobs where thread_id like %s", (f"%{tid}%",)
    ).fetchall()
seen = {}
for ch, ty, b in rows + blobs:
    if b is None or ty == "null":
        continue
    try:
        v = ser.loads_typed((ty, bytes(b)))
    except Exception as e:
        v = f"<undecodable {e.__class__.__name__}>"
    seen.setdefault(ch, []).append(v)
print("channels:", sorted(seen))


def show(x):
    try:
        return json.dumps(
            x, default=lambda o: getattr(o, "model_dump", lambda: str(o))(), indent=1
        )[:900]
    except Exception:
        return str(x)[:900]


print("PLAN:", show(seen.get("query_execution_plan", [None])[-1]))


def flat(x):
    for i in x if isinstance(x, (list, tuple)) else [x]:
        if isinstance(i, (list, tuple)):
            yield from flat(i)
        else:
            yield i


msgs = [m for part in seen.get("messages", []) for m in flat(part) if hasattr(m, "content")]
for m in msgs:
    kind = m.__class__.__name__
    tc = getattr(m, "tool_calls", None)
    name = getattr(m, "name", None)
    print(
        kind,
        ("tool_calls=" + json.dumps([{"name": t["name"], "args": t["args"]} for t in tc])[:300])
        if tc
        else "",
        ("tool=" + str(name)) if name else "",
        f"len={len(str(m.content))}",
    )
print(
    "answer_relevant:", seen.get("answer_relevant"), "rewrite_counter:", seen.get("rewrite_counter")
)
