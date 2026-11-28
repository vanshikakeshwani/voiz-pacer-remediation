"""Side-by-side table of two benchmark dirs for matching run names.
usage: python bench/tools/compare.py <before_dir> <after_dir> name [name ...]"""
import json, os, re, sys

KEYS = ["dials_placed", "vendor_429s", "reached_rpc", "ptp_borrowers", "never_dialed", "stuck_in_progress",
        "dup_dials_within_10min", "dials_after_ptp", "borrowers_over_attempt_cap", "out_of_window_dials",
        "latest_dial", "attempts_burned_without_dial", "log_lines_with_phone_numbers"]
before, after, names = sys.argv[1], sys.argv[2], sys.argv[3:]

def load(d, n):
    r = json.load(open(os.path.join(d, n + ".json")))
    txt = open(os.path.join(d, n + ".txt")).read()
    m = re.search(r"worker_unhandled_errors=(\d+)", txt)
    r["worker_unhandled_errors"] = m.group(1) if m else "n/a"
    return r

cols = [(n, load(before, n), load(after, n)) for n in names]
print("| metric | " + " | ".join(f"{n} before | {n} after" for n, _, _ in cols) + " |")
print("|---|" + "---|---|" * len(cols))
for k in KEYS + ["worker_unhandled_errors"]:
    cells = []
    for _, b, a in cols:
        for r in (b, a):
            v = r.get(k)
            cells.append(str(v)[11:16] if k == "latest_dial" and v else str(v))
    print(f"| {k} | " + " | ".join(cells) + " |")
for n, b, a in cols:
    for tag, r in (("before", b), ("after", a)):
        print(f"\n{n} {tag} dials/hour 08..19: " + " / ".join(str(r['dials_per_hour'].get(str(h), 0)) for h in range(8, 20)))
