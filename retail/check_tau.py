"""Offline compatibility diagnostic for write arguments. Never runs an agent or reports pass@k."""
from collections import Counter
import json
from pathlib import Path

from .vendor.prepare_assets import prepare
from .vendor.retail_domain import DomainError, WRITE_KINDS, apply_write, canonical_args


def replay(db, tasks):
    counts = Counter()
    failures = []
    for task in tasks:
        # Shallow overlays are sufficient because apply_write deep copies modified records.
        orders, users = db["orders"].copy(), db["users"].copy()
        for action in task["evaluation_criteria"]["actions"]:
            kind = WRITE_KINDS.get(action["name"])
            if not kind:
                continue
            counts[kind] += 1
            raw = action["arguments"]
            try:
                args = canonical_args(kind, raw)
                order_id = args.get("order_id")
                order = orders[order_id] if order_id else None
                uid = order["user_id"] if order else raw["user_id"]
                changed, users[uid], _ = apply_write(kind, args, order, users[uid], db["products"])
                if order_id:
                    orders[order_id] = changed
            except (DomainError, KeyError, ValueError, IndexError) as exc:
                failures.append({"task": task["id"], "kind": kind, "reason": str(exc)})
    return {"tasks": len(tasks), "reference_writes": sum(counts.values()), "kinds": dict(counts),
            "rejected": len(failures), "failures": failures}


def main():
    folder = Path("var/tau")
    prepare(folder)
    result = replay(*(json.loads((folder / name).read_text(encoding="utf8"))
                      for name in ("db.json", "tasks.json")))
    (folder / "replay.json").write_text(json.dumps(result, indent=2), encoding="utf8")
    print(json.dumps({k: v for k, v in result.items() if k != "failures"}, indent=2))


if __name__ == "__main__":
    main()
