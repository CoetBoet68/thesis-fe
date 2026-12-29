"""Verify the stored study data and repeat the calculations from individual records."""

import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys

HERE = Path(__file__).resolve().parent
if not __debug__:
    sys.exit("Run without -O so the checks are active.")
if sys.version_info < (3, 12):
    sys.exit("Use Python 3.12 or newer.")


def lines(name):
    with (HERE / name).open(encoding="utf-8") as f:
        return [json.loads(row) for row in f]


def run(name, *args, expected=None):
    cmd = [sys.executable, "-B", HERE / name, *args]
    print("Checking", name, flush=True)
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", HF_HUB_OFFLINE="1")
    for option in ("KAN43_EVIDENCE", "KAN43_RUN", "INTENT_RUN", "NOTES_RUN", "ANSWER_WORK", "PYTHONPATH"):
        env.pop(option, None)
    if expected is None:
        subprocess.run(cmd, check=True, env=env, cwd=HERE)
        return
    data = subprocess.check_output(cmd, env=env, cwd=HERE)
    reference = (HERE / expected).read_bytes()
    if expected.endswith(".json"):
        assert json.loads(data) == json.loads(reference), name
    else:
        assert data == reference, name


for row in (HERE / "SHA256SUMS").read_text().splitlines():
    digest, filename = row.split("  ", 1)
    target = HERE / filename
    assert target.resolve().is_relative_to(HERE) and not target.is_symlink()
    with target.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != digest:
            raise SystemExit(f"Checksum mismatch: {filename}")
print("Checksums verified.", flush=True)

run("conversations/analyse.py", expected="conversations/results.json")
d = json.loads((HERE / "conversations/results.json").read_text())
resolved = sum(r["resolved"] for r in d["by_type"].values())
empty = sum(r["matched_empty"] for r in d["by_type"].values())
assert resolved == 96 and empty == 0
print(f"Follow-ups resolved: {resolved}/100 with context, {empty}/100 in empty chats.")

obs = lines("conversations/paired.jsonl")
times = [r[key]["ms"] for r in obs for key in ("seed","follow")]
assert len(times) == 200 and sum(ms > 6000 for ms in times) == 17
assert abs(statistics.mean(times) - d["condition"]["conversation"]["mean_ms"]) < 1e-8
print(f"Conversation mean {statistics.mean(times)/1000:.3f} s per turn. 17/200 above 6 s.")
for cohort, reference in [("site", 3.623), ("recovery_site", 3.530)]:
    sample = lines("timing/" + cohort + ".jsonl")[:-2]
    avg = statistics.mean(r["wall_ms"] for r in sample) / 1000
    assert len(sample) == 13 and round(avg, 3) == reference
    print(f"Table 27, {cohort}: {avg:.3f} s")
# A request can make several API calls. Count each call as one observation.
site = lines("timing/site.jsonl")[:-2]
for name, target in {
    "bert": (13, 0.029, 0.029), "mapper": (13, 0.314, 0.285),
    "api": (12, 0.616, 0.475), "llm": (13, 2.016, 1.766),
    "full": (13, 3.623, 3.625)
}.items():
    values = ([t for row in site for key, t in row["stages"] if key == name]
              if name != "full" else [row["wall_ms"] for row in site])
    result = (len(values), round(statistics.mean(values)/1000, 3),
              round(statistics.median(values)/1000, 3))
    assert result == target
    print(f"Table 27, {name}: n={result[0]}, mean {result[1]} s, median {result[2]} s")
for cohort in ("base-load","final-load"):
    batches = lines("timing/" + cohort + "/load.jsonl")
    assert batches[0]["foreign_reads_blocked"] == batches[0]["self_checks"] == 6
    assert batches[-1]["n"] == 72
    for clients in (1, 2, 4):
        selected = [r for r in batches if r.get("clients") == clients]
        times = [r["total"] for batch in selected for r in batch["results"]]
        expected = json.loads((HERE/"timing/results.json").read_text())["loads"][cohort][str(clients)]
        assert len(times) == 24 and abs(statistics.median(times) - expected["ms"]) < 1e-8
        rate = len(times) / sum(b["wall"] for b in selected)
        assert abs(rate - expected["requests_s"]) < 1e-8
        print(cohort, clients, "clients", round(statistics.median(times), 2), "ms", round(rate, 3), "requests/s")

print("All checks passed.")
