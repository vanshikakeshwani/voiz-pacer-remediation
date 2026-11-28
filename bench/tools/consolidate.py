"""Consolidated before/after table: original baseline (bench/before/calibrated_py314) vs final (bench/final).
Repeated runs are averaged (range shown). usage: python bench/tools/consolidate.py > bench/final/SUMMARY.md"""
import json, os, re, statistics as st

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BEFORE, AFTER = os.path.join(ROOT, "before", "calibrated_py314"), os.path.join(ROOT, "final")
SCEN = [("default s7", ["default_s7", "default_s7_rep2"], ["default_s7", "default_s7_rep2"]),
        ("default s11", ["default_s11"], ["default_s11", "default_s11_rep2"]),
        ("replicas 3, s7", ["replicas3_s7"], ["replicas3_s7"]),
        ("hang 0.05, s11", ["hang005_s11"], ["hang005_s11"]),
        ("hang 0, s7", ["hang0_s7"], ["hang0_s7"]),
        ("concurrency 120, s7", ["conc120_s7"], ["conc120_s7"]),
        ("concurrency 120, hang 0, s7", ["conc120_hang0_s7"], ["conc120_hang0_s7"]),
        ("concurrency 20, hang 0, s7", ["conc20_hang0_s7"], ["conc20_hang0_s7"]),
        ("concurrency 20, s7", [], ["conc20_s7"])]
KEYS = ["dials_placed", "reached_rpc", "ptp_borrowers", "never_dialed", "dup_dials_within_10min", "dials_after_ptp",
        "borrowers_over_attempt_cap", "out_of_window_dials", "stuck_in_progress", "attempts_burned_without_dial",
        "vendor_429s", "log_lines_with_phone_numbers"]


def load(d, n):
    p = os.path.join(d, n + ".json")
    if not os.path.exists(p):
        return None
    r = json.load(open(p))
    txt = open(os.path.join(d, n + ".txt")).read()
    for k in ("max_channels_in_use", "max_starts_in_window"):
        m = re.search(k + r"=(\d+)", txt)
        r[k] = int(m.group(1)) if m else None
    r["latest"] = str(r["latest_dial"])[11:16]
    r["h13"] = r["dials_per_hour"].get("13", 0)
    r["h18"] = r["dials_per_hour"].get("18", 0)
    return r


def agg(rs, k):
    v = [r[k] for r in rs if r is not None and r.get(k) is not None]
    if not v:
        return "n/a"
    if isinstance(v[0], str):
        return "/".join(v)
    m = st.mean(v)
    s = f"{m:,.0f}"
    return s + (f" ({min(v):,}–{max(v):,})" if len(v) > 1 and min(v) != max(v) else "")


print("| scenario | metric | original | final |\n|---|---|---|---|")
for label, bn, an in SCEN:
    b = [load(BEFORE, n) for n in bn]
    a = [load(AFTER, n) for n in an]
    if not any(a):
        continue
    for k in KEYS + ["h13", "h18", "latest", "max_channels_in_use", "max_starts_in_window"]:
        print(f"| {label} | {k} | {agg(b, k) if b else '—'} | {agg(a, k)} |")
