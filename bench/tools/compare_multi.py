"""Metric table across several benchmark dirs.
usage: python bench/tools/compare_multi.py label=dir [label=dir ...] -- name [name ...]
Missing runs show '-'."""
import json, os, re, sys

KEYS = ["dials_placed", "reached_rpc", "ptp_borrowers", "never_dialed", "vendor_429s", "stuck_in_progress",
        "dup_dials_within_10min", "dials_after_ptp", "borrowers_over_attempt_cap", "out_of_window_dials",
        "latest_dial", "attempts_burned_without_dial", "log_lines_with_phone_numbers"]
sep = sys.argv.index("--")
dirs = [a.split("=", 1) for a in sys.argv[1:sep]]
names = sys.argv[sep + 1:]

def load(d, n):
    p = os.path.join(d, n + ".json")
    if not os.path.exists(p):
        return None
    r = json.load(open(p))
    m = re.search(r"worker_unhandled_errors=(\d+)", open(os.path.join(d, n + ".txt")).read())
    r["worker_unhandled_errors"] = m.group(1) if m else "n/a"
    r["quarantined"] = r["status_counts"].get("quarantined", 0)
    return r

for n in names:
    rs = [(lab, load(d, n)) for lab, d in dirs]
    print(f"\n### {n}\n\n| metric | " + " | ".join(lab for lab, _ in rs) + " |\n|---|" + "---|" * len(rs))
    for k in KEYS + ["quarantined", "worker_unhandled_errors"]:
        cells = []
        for _, r in rs:
            v = None if r is None else r.get(k)
            cells.append("-" if r is None else (str(v)[11:16] if k == "latest_dial" and v else str(v)))
        print(f"| {k} | " + " | ".join(cells) + " |")
    for lab, r in rs:
        if r:
            print(f"\n{lab} dials/hour 08..19: " + " / ".join(str(r['dials_per_hour'].get(str(h), 0)) for h in range(8, 20)))
