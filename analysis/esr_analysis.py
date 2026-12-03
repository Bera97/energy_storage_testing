"""Offline analysis of recorded ESR current-step runs.
Replays esr_bursts.csv and esr_metadata.json: per-burst resistance at fixed times after the
step, a by-bias table, and recovery-referenced or ramp-corrected resistance fits. Importing
this module never touches hardware.
"""
import csv
import json
import statistics
from pathlib import Path
DEFAULT_FIT_REF_S = (0.01, 0.1, 1.0, 2.0, 5.0, 8.0)
def linear_fit(x, y):
    n = len(x)
    mx = sum(x) / n
    my = sum(y) / n
    sxx = sum((a - mx) ** 2 for a in x)
    if sxx <= 0:
        raise ValueError("Degenerate time axis.")
    slope = sum((a - mx) * (b - my) for a, b in zip(x, y)) / sxx
    return slope, my - slope * mx


def window_mean(t, values, lo, hi, last_index):
    picked = [(a, b) for k, (a, b) in enumerate(zip(t, values)) if lo <= a <= hi and k < last_index]
    if not picked:
        return None
    return sum(p[0] for p in picked) / len(picked), sum(p[1] for p in picked) / len(picked), len(picked)


def extract_burst(times, volts, amps, n_pre, n_pulse, ts, ref_s, commanded_delta_a):
    """Return ESR metrics for one burst. Raises ValueError on unusable data."""
    n = len(times)
    if not (n == len(volts) == len(amps)) or n < n_pre + n_pulse:
        raise ValueError("Burst arrays are inconsistent.")
    t = [x - times[0] for x in times]
    pre_lo, pre_hi = int(0.2 * n_pre), n_pre - 2
    if pre_hi - pre_lo < 8:
        raise ValueError("Pre-step window too short.")
    slope, intercept = linear_fit(t[pre_lo:pre_hi], volts[pre_lo:pre_hi])
    residuals = [v - (intercept + slope * a) for a, v in zip(t[pre_lo:pre_hi], volts[pre_lo:pre_hi])]
    noise = statistics.pstdev(residuals)
    i_pre = sum(amps[pre_lo:pre_hi]) / (pre_hi - pre_lo)

    end = n_pre + n_pulse
    pl_lo, pl_hi = n_pre + int(0.6 * n_pulse), end - 2
    i_plateau = sum(amps[pl_lo:pl_hi]) / (pl_hi - pl_lo)
    d_plateau = i_plateau - i_pre
    if abs(d_plateau) < 0.5 * abs(commanded_delta_a):
        raise ValueError(f"Measured current step {d_plateau:.4g} A is far below the commanded {commanded_delta_a:.4g} A.")

    half = i_pre + 0.5 * d_plateau
    sign = 1.0 if d_plateau > 0 else -1.0
    t0 = None
    for k in range(max(1, n_pre - 3), end):
        if (amps[k] - half) * sign >= 0:
            a0, a1 = amps[k - 1], amps[k]
            frac = 0.0 if a1 == a0 else (half - a0) / (a1 - a0)
            t0 = t[k - 1] + min(max(frac, 0.0), 1.0) * (t[k] - t[k - 1])
            break
    if t0 is None:
        raise ValueError("Current step edge not found.")

    def resistance(lo, hi):
        wv = window_mean(t, volts, lo, hi, end - 1)
        wi = window_mean(t, amps, lo, hi, end - 1)
        if wv is None or wi is None:
            return None, None, 0
        di = wi[1] - i_pre
        if abs(di) < 1e-12:
            return None, None, wv[2]
        dv = wv[1] - (intercept + slope * wv[0])
        return dv / di, di, wv[2]

    result = {
        "delta_i_plateau_a": d_plateau, "i_pre_a": i_pre,
        "v_pre_at_step_v": intercept + slope * t0, "slope_v_per_s": slope,
        "t0_s": t0, "noise_v_rms": noise, "r_ohm": {}, "samples": {}, "flags": [],
    }
    for ref in ref_s:
        w = max(0.5 * ts, 0.25 * ref)
        r, di, count = resistance(t0 + ref - w, t0 + ref + w)
        key = f"{ref * 1e3:g}"
        result["r_ohm"][key] = r
        result["samples"][key] = count
        if r is None:
            result["flags"].append(f"no_samples_at_{key}ms")
        elif abs(di - d_plateau) > 0.02 * abs(d_plateau):
            result["flags"].append(f"current_not_settled_at_{key}ms")
    last = t[end - 3]
    r_end, _, _ = resistance(last - 0.1 * n_pulse * ts, last)
    result["r_ohm"]["end"] = r_end
    return result


def summarize(burst_id, bias, target, repeat, plan, times, volts, amps):
    row = {"burst_id": burst_id, "bias_a": bias, "target_a": target, "repeat": repeat,
           "step_direction": "up" if target > bias else "down"}
    try:
        res = extract_burst(times, volts, amps, plan["n_pre"], plan["n_pulse"],
                            plan["sample_interval_s"], [m * 1e-3 for m in plan["ref_ms"]],
                            target - bias)
        row.update({"delta_i_a": res["delta_i_plateau_a"], "i_pre_a": res["i_pre_a"],
                    "v_pre_v": res["v_pre_at_step_v"], "noise_v_rms": res["noise_v_rms"],
                    "t0_s": res["t0_s"], "flags": ";".join(res["flags"]), "r": res["r_ohm"]})
    except ValueError as error:
        row.update({"delta_i_a": None, "i_pre_a": None, "v_pre_v": None, "noise_v_rms": None,
                    "t0_s": None, "flags": f"extraction_failed:{error}", "r": {}})
    return row


def format_row(row, ref_ms):
    parts = [f"burst {row['burst_id']:>3} bias {row['bias_a']:+.3f} A -> {row['target_a']:+.3f} A"]
    for ref in ref_ms:
        value = row["r"].get(f"{ref:g}")
        parts.append(f"R@{ref:g}ms=" + ("n/a" if value is None else f"{value * 1e3:.3f} mOhm"))
    if row["flags"]:
        parts.append(f"[{row['flags']}]")
    return "  ".join(parts)


def write_summary(path, rows, ref_ms):
    header = ["burst_id", "bias_a", "target_a", "repeat", "step_direction", "delta_i_a",
              "i_pre_a", "v_pre_v", "t0_s", "noise_v_rms"]
    header += [f"r_{ref:g}ms_ohm" for ref in ref_ms] + ["r_end_ohm", "flags"]
    with open(path, "w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        for row in rows:
            cells = [row.get(k) for k in header[:10]]
            cells += [row["r"].get(f"{ref:g}") for ref in ref_ms] + [row["r"].get("end"), row["flags"]]
            writer.writerow(["" if c is None else c for c in cells])


def fit_burst(times, volts, amps, n_pre, n_pulse, ref_s):
    """Resistance at fixed times after a current step, without the extrapolated-ramp artefact.
    Interruption (plateau near 0 A): (V(t0+ref) - V_before) / dI, the vendor-style recovery value.
    Step with current still flowing: ramp-corrected, using a capacitance fitted from the late slope."""
    end = n_pre + n_pulse
    if not (len(times) == len(volts) == len(amps)) or len(times) < end or n_pre < 20 or n_pulse < 20:
        raise ValueError("Burst arrays are inconsistent.")
    t = [x - times[0] for x in times]
    ts = (t[-1] - t[0]) / (len(t) - 1)
    lo, hi = max(0, n_pre - 600), n_pre - 5
    if hi - lo < 8:
        raise ValueError("Pre-step window too short.")
    slope, intercept = linear_fit(t[lo:hi], volts[lo:hi])
    i_pre = sum(amps[lo:hi]) / (hi - lo)
    pl_lo, pl_hi = n_pre + int(0.6 * n_pulse), end - 2
    i_plateau = sum(amps[pl_lo:pl_hi]) / (pl_hi - pl_lo)
    d = i_plateau - i_pre
    if abs(d) < 1e-6:
        raise ValueError("No current step found.")
    half = i_pre + 0.5 * d
    sign = 1.0 if d > 0 else -1.0
    t0 = None
    for k in range(max(1, n_pre - 3), end):
        if (amps[k] - half) * sign >= 0:
            a0, a1 = amps[k - 1], amps[k]
            frac = 0.0 if a1 == a0 else (half - a0) / (a1 - a0)
            t0 = t[k - 1] + min(max(frac, 0.0), 1.0) * (t[k] - t[k - 1])
            break
    if t0 is None:
        raise ValueError("Current step edge not found.")
    v_before = intercept + slope * t0
    interrupt = abs(i_plateau) <= 0.05 * abs(d)
    cap = None
    if not interrupt:
        late = [k for k in range(n_pre, end - 2) if t[k] >= t0 + 0.5 * (t[end - 3] - t0)]
        if len(late) >= 8:
            late_slope, _ = linear_fit([t[k] - t0 for k in late], [volts[k] for k in late])
            extra = late_slope - slope
            if extra != 0 and d / extra > 0:
                cap = d / extra
    result = {}
    for ref in ref_s:
        idx = [k for k in range(n_pre, end - 2) if abs(t[k] - t0 - ref) <= max(0.5 * ts, 0.05 * ref)]
        if not idx:
            result[ref] = None
            continue
        tm = sum(t[k] for k in idx) / len(idx) - t0
        vm = sum(volts[k] for k in idx) / len(idx)
        if interrupt:
            result[ref] = (vm - v_before) / d
        elif cap is not None:
            result[ref] = (vm - (intercept + slope * (t0 + tm))) / d - tm / cap
        else:
            result[ref] = None
    return {"kind": "interrupt" if interrupt else "step", "delta_i_a": d, "t0_s": t0,
            "v_before_v": v_before, "capacitance_f": cap, "r": result}


def fit_run(run_dir, destination, ref_s):
    run_dir = Path(run_dir)
    bursts = {}
    with open(run_dir / "esr_bursts.csv", newline="", encoding="utf-8") as stream:
        for rec in csv.DictReader(stream):
            bursts.setdefault(int(rec["burst_id"]), []).append(rec)
    meta = json.loads((run_dir / "esr_metadata.json").read_text(encoding="utf-8"))
    n_pre, n_pulse = meta["plan"]["n_pre"], meta["plan"]["n_pulse"]
    rows = []
    for burst_id, recs in sorted(bursts.items()):
        first = recs[0]
        row = {"burst_id": burst_id, "bias_a": float(first["bias_a"]), "target_a": float(first["target_a"]),
               "kind": "", "delta_i_a": None, "v_before_v": None, "capacitance_f": None, "r": {}, "flags": ""}
        try:
            res = fit_burst([float(r["time_s"]) for r in recs], [float(r["voltage_v"]) for r in recs],
                            [float(r["current_a"]) for r in recs], n_pre, n_pulse, ref_s)
            row.update(kind=res["kind"], delta_i_a=res["delta_i_a"], v_before_v=res["v_before_v"],
                       capacitance_f=res["capacitance_f"], r=res["r"])
            if any(value is None for value in res["r"].values()):
                row["flags"] = "some_references_unavailable"
        except ValueError as error:
            row["flags"] = "fit_failed:" + str(error)
        rows.append(row)
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    names = [f"r_{ref * 1e3:g}ms_ohm" for ref in ref_s]
    with open(destination / "esr_fit.csv", "w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["burst_id", "bias_a", "target_a", "kind", "delta_i_a", "v_before_v", "capacitance_f"] + names + ["flags"])
        for row in rows:
            writer.writerow([row["burst_id"], row["bias_a"], row["target_a"], row["kind"],
                             "" if row["delta_i_a"] is None else row["delta_i_a"],
                             "" if row["v_before_v"] is None else row["v_before_v"],
                             "" if row["capacitance_f"] is None else row["capacitance_f"]]
                            + ["" if row["r"].get(ref) is None else row["r"][ref] for ref in ref_s] + [row["flags"]])
    groups = {}
    for row in rows:
        if row["kind"]:
            key = (row["bias_a"], row["kind"], "up" if row["delta_i_a"] > 0 else "down")
            groups.setdefault(key, []).append(row)
    print("interrupt = recovery-referenced, vendor-style; step = ramp-corrected with fitted C (a lower bound).")
    print(f"{'bias A':>8} {'kind':>9} {'dir':>5} {'n':>3} " + " ".join(f"R@{ref * 1e3:g}ms mOhm".rjust(16) for ref in ref_s))
    for key in sorted(groups):
        cells = []
        for ref in ref_s:
            values = [r["r"][ref] for r in groups[key] if r["r"].get(ref) is not None]
            if not values:
                cells.append("n/a".rjust(16))
            else:
                spread = statistics.pstdev(values) if len(values) > 1 else 0.0
                cells.append(f"{statistics.median(values) * 1e3:.2f}+-{spread * 1e3:.2f}".rjust(16))
        print(f"{key[0]:+8.3f} {key[1]:>9} {key[2]:>5} {len(groups[key]):>3} " + " ".join(cells))
    return {"bursts": len(rows), "fitted": sum(1 for r in rows if r["kind"]), "rows": rows,
            "destination": str(destination)}


def aggregate(rows, ref_ms):
    groups = {}
    for row in rows:
        groups.setdefault((row["bias_a"], row["step_direction"]), []).append(row)
    table = []
    for (bias, direction), items in sorted(groups.items()):
        entry = {"bias_a": bias, "direction": direction, "n": len(items)}
        for ref in list(ref_ms) + ["end"]:
            key = f"{ref:g}" if ref != "end" else "end"
            values = [r["r"][key] for r in items if r["r"].get(key) is not None and not r["flags"].startswith("extraction_failed")]
            entry[f"r_{key}_median_ohm"] = statistics.median(values) if values else None
            entry[f"r_{key}_std_ohm"] = statistics.pstdev(values) if len(values) > 1 else None
        table.append(entry)
    return table


def analyze_run(run_dir, destination, ref_ms_override=None):
    run_dir = Path(run_dir)
    meta = json.loads((run_dir / "esr_metadata.json").read_text(encoding="utf-8"))
    plan = meta["plan"]
    ref_ms = ref_ms_override or plan["ref_ms"]
    plan = dict(plan, ref_ms=ref_ms)
    bursts = {}
    with open(run_dir / "esr_bursts.csv", newline="", encoding="utf-8") as stream:
        for rec in csv.DictReader(stream):
            bursts.setdefault(int(rec["burst_id"]), []).append(rec)
    rows = []
    for burst_id, recs in sorted(bursts.items()):
        first = recs[0]
        rows.append(summarize(burst_id, float(first["bias_a"]), float(first["target_a"]),
                              int(first["repeat"]), plan,
                              [float(r["time_s"]) for r in recs],
                              [float(r["voltage_v"]) for r in recs],
                              [float(r["current_a"]) for r in recs]))
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    write_summary(destination / "esr_summary.csv", rows, ref_ms)
    table = aggregate(rows, ref_ms)
    if table:
        with open(destination / "esr_by_bias.csv", "w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(table[0].keys()))
            writer.writeheader()
            writer.writerows(table)
    print(f"{'bias A':>8} {'dir':>5} {'n':>3} " + " ".join(f"R@{r:g}ms mOhm".rjust(16) for r in ref_ms))
    for entry in table:
        cells = []
        for ref in ref_ms:
            v = entry[f"r_{ref:g}_median_ohm"]
            s = entry[f"r_{ref:g}_std_ohm"]
            cells.append(("n/a" if v is None else f"{v * 1e3:.3f}" + ("" if s is None else f"+-{s * 1e3:.3f}")).rjust(16))
        print(f"{entry['bias_a']:+8.3f} {entry['direction']:>5} {entry['n']:>3} " + " ".join(cells))
    (destination / "ANALYSIS_COMPLETE").write_text("ESR analysis finalized.\n", encoding="utf-8")
    return {"valid": True, "bursts": len(rows), "destination": str(destination), "rows": rows}


def _same(left, right):
    return (json.dumps(left, sort_keys=True, allow_nan=False)
            == json.dumps(right, sort_keys=True, allow_nan=False))
def analyze_esr_run(source, destination, *, expected_document=None):
    """Replay one recorded ESR run. Never opens an instrument.
    Raises ValueError for a folder that is not a run, an output folder inside the run, or a
    profile that differs from the recorded one. The result is JSON-safe; valid is False for
    an incomplete run or when any burst could not be extracted.
    """
    source = Path(source)
    destination = Path(destination)
    if not (source / "esr_metadata.json").is_file() or not (source / "esr_bursts.csv").is_file():
        raise ValueError(f"{source} is not a recorded ESR run (esr_metadata.json or esr_bursts.csv is missing).")
    if destination.resolve() == source.resolve() or source.resolve() in destination.resolve().parents:
        raise ValueError("Analysis output must be outside the recorded run folder.")
    meta = json.loads((source / "esr_metadata.json").read_text(encoding="utf-8"))
    plan = meta["plan"]
    checked = False
    if expected_document is not None and "configuration" in meta:
        if not _same(meta["configuration"], expected_document):
            raise ValueError("CLI profile differs from the recorded ESR profile.")
        checked = True
    settings = (expected_document or {}).get("esr", {})
    fit_ref_s = settings.get("fit_ref_s") or plan.get("fit_ref_s") or list(DEFAULT_FIT_REF_S)
    result = analyze_run(source, destination)
    rows = result.pop("rows")
    fit = fit_run(source, destination, [float(value) for value in fit_ref_s])
    failures = sum(1 for row in rows if str(row["flags"]).startswith("extraction_failed"))
    complete = meta.get("state") == "completed" and len(rows) == plan.get("bursts_total")
    return {
        "valid": bool(complete and failures == 0),
        "state": meta.get("state"),
        "bursts": len(rows),
        "bursts_planned": plan.get("bursts_total"),
        "extraction_failures": failures,
        "fitted": fit["fitted"],
        "configuration_checked": checked,
        "destination": str(destination),
    }


def analyze_dual_esr_run(source, destination, *, expected_documents=None):
    """Replay a recorded two-channel ESR run. Only completed channels are analyzed; never opens an instrument."""
    source = Path(source)
    destination = Path(destination)
    manifest_path = source / "esr_dual.json"
    if not manifest_path.is_file():
        raise ValueError(f"{source} is not a recorded dual ESR run (esr_dual.json is missing).")
    if destination.resolve() == source.resolve() or source.resolve() in destination.resolve().parents:
        raise ValueError("Analysis output must be outside the recorded run folder.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    documents = {}
    if expected_documents is not None:
        documents = {document["instrument"]["channel"]: document for document in expected_documents}
        if sorted(documents) != sorted(entry["channel"] for entry in manifest["channels"]):
            raise ValueError("CLI profiles do not match the recorded channels.")
    channels = {}
    for entry in manifest["channels"]:
        if entry["state"] != "completed":
            channels[entry["directory"]] = {"valid": False, "analyzed": False, "state": entry["state"]}
            continue
        print(f"--- channel {entry['channel']} (specimen {entry['specimen_id']}) ---")
        channels[entry["directory"]] = analyze_esr_run(
            source / entry["directory"], destination / entry["directory"],
            expected_document=documents.get(entry["channel"]))
    valid = manifest.get("state") == "completed" and all(item["valid"] for item in channels.values())
    return {"valid": bool(valid), "state": manifest.get("state"), "channels": channels,
            "destination": str(destination)}
