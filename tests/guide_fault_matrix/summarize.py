"""Summarize one completed Agent run and one isolated Java ledger run."""
import argparse
from collections import Counter
import json
import math
from pathlib import Path


def summarize(rows, success):
    eligible = [r for r in rows if r["hit"] and r["eligible"]]
    completed = [r for r in eligible if success(r)]
    durations = sorted(r["recovery_ms"] for r in completed)
    return {
        "total": len(rows),
        "injected": sum(r["hit"] for r in rows),
        "eligible": len(eligible),
        "recovered": len(completed),
        "rate": len(completed) / len(eligible) if eligible else None,
        "p95_ms": durations[math.ceil(.95 * len(durations)) - 1] if durations else None,
        "excluded": dict(Counter(r["fault"] for r in rows if r["hit"] and not r["eligible"])),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("agent", type=Path)
    parser.add_argument("ledger", type=Path)
    args = parser.parse_args()
    agent = json.loads(args.agent.read_bytes())
    ledger = json.loads(args.ledger.read_bytes())
    if len(agent) != 5 or len(ledger) != 18:
        parser.error("Incomplete matrix: expected 5 Agent cases and 18 ledger cases.")
    print(json.dumps({
        "agent": summarize(agent, lambda r: r["status"] == "completed"),
        "simulated_trade": summarize(ledger, lambda r: r["final"] == "succeeded"),
        "estimator": "nearest rank, successful eligible cases only; separate clocks",
    }, indent=2))


if __name__ == "__main__":
    main()
