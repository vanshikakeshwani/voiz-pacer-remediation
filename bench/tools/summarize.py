import json, sys, glob, os
keys=["dials_placed","vendor_429s","reached_rpc","ptp_borrowers","never_dialed","stuck_in_progress",
      "dup_dials_within_10min","dials_after_ptp","borrowers_over_attempt_cap","out_of_window_dials",
      "latest_dial","attempts_burned_without_dial","log_lines_with_phone_numbers"]
files=sorted(glob.glob(os.path.join(sys.argv[1],"*.json")))
print("| metric | "+" | ".join(os.path.basename(f)[:-5] for f in files)+" |")
print("|---|"+"---|"*len(files))
R=[json.load(open(f)) for f in files]
for k in keys:
    print(f"| {k} | "+" | ".join(str(r[k])[11:16] if k=="latest_dial" and r[k] else str(r[k]) for r in R)+" |")
print("| dials/hour 8..19 | "+" | ".join("/".join(str(r["dials_per_hour"].get(str(h),0)) for h in range(8,20)) for r in R)+" |")
