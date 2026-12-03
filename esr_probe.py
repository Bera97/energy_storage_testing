"""ESR probe for the B2902B: instrument-timed current-step bursts.

Single-file CLI. Place it in the repository root and run from there:

    python esr_probe.py --config configs/PROFILE.yaml                 # preview only
    python esr_probe.py --config configs/PROFILE.yaml --execute       # run hardware
    python esr_probe.py --config configs/PROFILE.yaml --execute --analyze
    python esr_probe.py --config configs/PROFILE.yaml --analyze RUN_NAME
    python esr_probe.py --selftest                                    # offline, no hardware

The profile supplies the VISA address, channel, four-wire flag, ratings,
nominal capacitance, expected serial, ceilings and output folders. ESR options
come from the command line, so the existing YAML schema is not changed.

Method: the cell is held at each bias current I0 (positive = charge,
negative = discharge). A list of current levels (I0 -> I1 -> I0) is output by
the SMU transient system while the acquisition system samples V, I and time
with the same timer, so every step and sample is instrument timed.
ESR(t) = (V(t) - V_pre_extrapolated(t)) / (I(t) - I_pre) at fixed times t
after the detected current step.

NOT hardware-qualified. Supervised bench use only. The SCPI sequence follows the
repo's proven trace conventions but the transient/list commands are new.
"""

import argparse
import csv
import json
import math
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

SCHEMA = 1
MAX_POINTS = 100000
SOURCE_RANGES_A = (1e-8, 1e-7, 1e-6, 1e-5, 1e-4, 1e-3, 1e-2, 1e-1, 1.0, 1.5, 3.0)
FAULT_MASK = (1 << 3) | (1 << 4) | (1 << 5) | (1 << 13)
COMPLIANCE_MASK = 0b110


# ----------------------------------------------------------------------------
# Parameters and planning (no hardware)
# ----------------------------------------------------------------------------

def parse_float_list(text, name):
    try:
        values = [float(item) for item in str(text).split(",") if item.strip()]
    except ValueError as error:
        raise ValueError(f"{name} must be a comma-separated list of numbers.") from error
    if not values or not all(math.isfinite(value) for value in values):
        raise ValueError(f"{name} must contain finite numbers.")
    return values


def positive(value, name):
    if not isinstance(value, (int, float)) or isinstance(value, bool) \
            or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be finite and positive.")
    return float(value)


def predicted_shifts(sequence, hold_s, repeats, recover_s, edge_s, pulse_s, hold_c, cycle_c):
    """Cumulative terminal-voltage shift at the end of each bias group.
    hold_c: effective capacitance for the first bias hold; cycle_c: net capacitance per burst
    cycle (includes relaxation during the step). Both are well below the nominal value near
    3.0-3.5 V (measured about 35-45 F and 70 F on the 80 F pair)."""
    shift = 0.0
    out = []
    for item in sequence:
        i0 = item["bias_a"]
        shift += i0 * hold_s / hold_c
        for _ in range(repeats):
            for target in item["targets_a"]:
                shift += (i0 * (recover_s + edge_s) + target * pulse_s) / cycle_c
        out.append(shift)
    return out
def build_plan(document, args):
    """Validate everything offline and return the plan dictionary."""
    try:
        instrument = document["instrument"]
        dut = document["dut"]
        ratings = dut["ratings"]
        execution = document["execution"]
        output = document["output"]
        channel = instrument["channel"]
        capacitance = dut["nominal_capacitance_f"]
    except (KeyError, TypeError) as error:
        raise ValueError(f"Profile is missing a required field: {error}") from error

    if channel not in (1, 2):
        raise ValueError("instrument.channel must be 1 or 2.")

    capacitance = positive(capacitance, "dut.nominal_capacitance_f")
    hold_c = min(capacitance, positive(getattr(args, "drift_hold_c_f", None) or capacitance, "--drift-hold-c-f"))
    cycle_c = min(capacitance, positive(getattr(args, "drift_cycle_c_f", None) or capacitance, "--drift-cycle-c-f"))
    ts = positive(args.sample_us, "--sample-us") * 1e-6
    if ts < 20e-6 - 1e-12:
        raise ValueError("--sample-us must be at least 20 (B2902B timer limit).")
    fraction = positive(args.aperture_fraction, "--aperture-fraction")
    if not 0.1 <= fraction <= 0.95:
        raise ValueError("--aperture-fraction must be between 0.1 and 0.95.")
    pre_ms = positive(args.pre_ms, "--pre-ms")
    pulse_ms = positive(args.pulse_ms, "--pulse-ms")
    post_ms = positive(args.post_ms, "--post-ms")
    step = positive(args.step_a, "--step-a")
    hold_s = positive(args.hold_s, "--hold-s")
    recover_s = positive(args.recover_s, "--recover-s")
    margin_v = positive(args.margin_v, "--margin-v")
    repeats = args.repeats
    if type(repeats) is not int or not 1 <= repeats <= 50:
        raise ValueError("--repeats must be an integer from 1 to 50.")

    ref_ms = parse_float_list(args.ref_ms, "--ref-ms")
    if any(value <= 0 for value in ref_ms):
        raise ValueError("--ref-ms values must be positive.")
    biases = parse_float_list(args.bias_a, "--bias-a")

    n_pre = round(pre_ms * 1e-3 / ts)
    n_pulse = round(pulse_ms * 1e-3 / ts)
    n_post = round(post_ms * 1e-3 / ts)
    total = n_pre + n_pulse + n_post
    if n_pre < 20 or n_pulse < 20 or n_post < 5:
        raise ValueError("Burst too short: need >=20 pre, >=20 pulse and >=5 post samples.")
    if total > MAX_POINTS:
        raise ValueError(f"Burst needs {total} points; the buffer holds {MAX_POINTS}.")
    if max(ref_ms) * 1e-3 * 1.5 > pulse_ms * 1e-3 * 0.8:
        raise ValueError("--ref-ms values must be well inside --pulse-ms.")

    ceilings = [
        positive(ratings["maximum_continuous_charge_current_a"], "ratings charge current"),
        positive(ratings["maximum_continuous_discharge_current_a"], "ratings discharge current"),
        positive(execution["maximum_current_a"], "execution.maximum_current_a"),
    ]
    ceiling = min(ceilings)
    if args.max_current_a is not None:
        ceiling = min(ceiling, positive(args.max_current_a, "--max-current-a"))
    if step > ceiling:
        raise ValueError(f"--step-a {step} exceeds the current ceiling {ceiling} A.")

    v_min = positive(ratings["minimum_voltage_v"], "ratings minimum voltage")
    v_max = positive(min(ratings["maximum_voltage_v"], execution["maximum_voltage_v"]),
                     "maximum voltage")
    if v_min + margin_v >= v_max - margin_v:
        raise ValueError("--margin-v leaves no usable voltage window.")
    window = [v_min + margin_v, v_max - margin_v]
    if args.window_v is not None:
        window = parse_float_list(args.window_v, "--window-v")
        if len(window) != 2 or window[0] >= window[1] or window[1] > v_max:
            raise ValueError("--window-v must be LOW,HIGH with LOW < HIGH <= maximum voltage.")

    sequence = []
    for bias in biases:
        if abs(bias) > ceiling + 1e-12:
            raise ValueError(f"Bias {bias} A exceeds the current ceiling {ceiling} A.")
        targets = [t for t in (bias + step, bias - step) if abs(t) <= ceiling + 1e-12]
        if not targets:
            raise ValueError(f"No step target stays inside {ceiling} A for bias {bias} A.")
        sequence.append({"bias_a": bias, "targets_a": targets})

    burst_s = total * ts
    excursion = predicted_shifts(sequence, hold_s, repeats, recover_s, (n_pre + n_post) * ts,
                                 n_pulse * ts, hold_c, cycle_c)

    return {
        "esr_probe_schema_version": SCHEMA,
        "channel": channel,
        "resource": instrument["visa_address"],
        "expected_serial": execution["expected_serial"],
        "four_wire": bool(instrument.get("four_wire", True)),
        "capacitance_f": capacitance,
        "drift_hold_c_f": hold_c, "drift_cycle_c_f": cycle_c,
        "sample_interval_s": ts,
        "aperture_s": ts * fraction,
        "n_pre": n_pre, "n_pulse": n_pulse, "n_post": n_post, "points": total,
        "burst_duration_s": burst_s,
        "step_a": step, "current_ceiling_a": ceiling,
        "hold_s": hold_s, "recover_s": recover_s, "repeats": repeats,
        "ref_ms": ref_ms,
        "voltage_window_v": window,
        "compliance_v": v_max,
        "sequence": sequence,
        "predicted_cumulative_voltage_shift_v": excursion,
        "bursts_total": sum(len(i["targets_a"]) for i in sequence) * repeats,
        "run_root": str(Path(output["root_directory"])),
        "file_name": output.get("file_name", "esr"),
        "analysis_directory": output.get("analysis_directory"),
        "limitations": [
            "Not hardware-qualified; supervised bench use only.",
            "Preview does not connect or enable output.",
            "ESR depends on the reference time; always quote it.",
        ],
    }


# ----------------------------------------------------------------------------
# Extraction (pure functions)
# ----------------------------------------------------------------------------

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


# ----------------------------------------------------------------------------
# Instrument access
# ----------------------------------------------------------------------------

class Instrument:
    """Thin wrapper over the repo driver; all raw SCPI is checked."""

    def __init__(self, smu, channel, sleep=time.sleep, clock=time.monotonic):
        self.smu = smu
        self.n = channel
        self.ch = smu.chan1 if channel == 1 else smu.chan2
        self.sleep = sleep
        self.clock = clock
        self.history = []

    def write(self, command):
        self.history.append(("W", command[:80]))
        self.smu._write(command)
        self.smu.check_errors()

    def query(self, command):
        self.history.append(("Q", command[:80]))
        response = self.smu._query(command)
        self.smu.check_errors()
        return response

    def number(self, command):
        value = float(self.query(command))
        if not math.isfinite(value) or abs(value) >= 9e37:
            raise RuntimeError(f"Invalid response to {command}: {value!r}")
        return value

    def both_off(self):
        for channel in (self.smu.chan1, self.smu.chan2):
            state = channel.get_output_state()
            self.smu.check_errors()
            if state:
                raise RuntimeError("Both outputs must be OFF before ESR preparation.")

    def prepare(self, plan):
        n, ch = self.n, self.ch
        identity = self.smu.identity.split(",")
        if len(identity) != 4 or identity[2].strip() != str(plan["expected_serial"]).strip():
            raise RuntimeError("Instrument serial differs from execution.expected_serial.")
        self.smu.abort()
        self.smu.check_errors()
        self.both_off()
        ch.set_auto_output_on(False)
        ch.set_output_off_mode("HIZ")
        self.smu.check_errors()
        ch.configure_fixed_dc("CURR")
        ch.set_four_wire(plan["four_wire"])
        ch.set_voltage_limit(plan["compliance_v"])
        ch.set_current(0.0)
        self.smu.check_errors()

        largest = max(abs(t) for item in plan["sequence"]
                      for t in [item["bias_a"], *item["targets_a"]])
        source_range = next(r for r in SOURCE_RANGES_A if r >= largest)
        self.write(f":SOUR{n}:CURR:RANG:AUTO OFF")
        self.write(f":SOUR{n}:CURR:RANG {source_range:.12g}")
        self.write(f":SENS{n}:VOLT:RANG:AUTO OFF")
        self.write(f":SENS{n}:VOLT:RANG 20")

        line_hz = self.number(":SYST:LFR?")
        nplc = plan["aperture_s"] * line_hz
        ch.configure_spot_measurement(nplc)
        self.smu.check_errors()
        self.write(f":SENS{n}:CURR:NPLC {nplc:.12g}")
        self.write(f":SENS{n}:CURR:RANG:AUTO OFF")
        self.write(f":SENS{n}:CURR:RANG {source_range:.12g}")
        apertures = {
            "voltage_s": self.number(f":SENS{n}:VOLT:APER?"),
            "current_s": self.number(f":SENS{n}:CURR:APER?"),
        }
        for name, value in apertures.items():
            if value > plan["sample_interval_s"] * 0.999:
                raise RuntimeError(
                    f"{name} aperture {value:.3g} s exceeds the sample interval "
                    f"{plan['sample_interval_s']:.3g} s.")
        self.write(":FORM:ELEM:SENS VOLT,CURR,TIME,STAT")
        self.write(":FORM:DATA ASC")
        self.write(":FORM:SREG ASC")
        self.write(":OUTP{0}:ON:AUTO OFF".format(n))
        return {"source_range_a": source_range, "line_frequency_hz": line_hz,
                "nplc": nplc, **{f"aperture_{k}": v for k, v in apertures.items()}}

    def enable_output(self):
        self.ch.set_current(0.0)
        self.write(f":OUTP{self.n} ON")
        if self.ch.get_output_state() is not True:
            raise RuntimeError("Output did not report ON.")
        self.smu.check_errors()

    def spot(self):
        v = self.number(f":MEAS:VOLT? (@{self.n})")
        i = self.number(f":MEAS:CURR? (@{self.n})")
        return v, i

    def set_level(self, current_a):
        self.ch.set_current(current_a)
        self.smu.check_errors()
        readback = self.ch.get_current_setpoint()
        if abs(readback - current_a) > 1e-9:
            raise RuntimeError(f"Current setpoint readback {readback} differs from {current_a}.")

    def bounds(self, kind):
        base = f":TRIG{self.n}:{kind}:TIM"
        return self.number(f"{base}? MIN"), self.number(f"{base}? MAX")

    def run_burst(self, plan, i0, i1, timeout_s=10.0):
        n, ts, pts = self.n, plan["sample_interval_s"], plan["points"]
        levels = ([i0] * plan["n_pre"] + [i1] * plan["n_pulse"] + [i0] * plan["n_post"])
        lo, hi = self.bounds("ACQ")
        if not lo <= ts <= hi:
            raise ValueError(f"Sample interval outside instrument timer bounds {lo}..{hi}.")
        self.write(f":ABOR:ACQ (@{n})")
        self.write(f":ABOR:TRAN (@{n})")
        self.write(f":SOUR{n}:CURR {i0:.12g}")
        chunk = 200
        for start in range(0, len(levels), chunk):
            text = ",".join(f"{x:.9g}" for x in levels[start:start + chunk])
            self.write(f":SOUR{n}:LIST:CURR{':APP' if start else ''} {text}")
        if int(self.number(f":SOUR{n}:LIST:CURR:POIN?")) != pts:
            raise RuntimeError("List point count readback mismatch.")
        for kind in ("TRAN", "ACQ"):
            self.write(f":ARM{n}:{kind}:COUN 1")
            self.write(f":ARM{n}:{kind}:DEL 0")
            self.write(f":ARM{n}:{kind}:SOUR AINT")
            self.write(f":ARM{n}:{kind}:BYP OFF")
            self.write(f":TRIG{n}:{kind}:BYP OFF")
            self.write(f":TRIG{n}:{kind}:DEL 0")
            self.write(f":TRIG{n}:{kind}:SOUR TIM")
            self.write(f":TRIG{n}:{kind}:TIM {ts:.12g}")
            self.write(f":TRIG{n}:{kind}:COUN {pts}")
            if not math.isclose(self.number(f":TRIG{n}:{kind}:TIM?"), ts, rel_tol=1e-6, abs_tol=1e-9) \
                    or int(self.number(f":TRIG{n}:{kind}:COUN?")) != pts:
                raise RuntimeError(f"{kind} timer/count readback mismatch.")
        for command in (f":TRAC{n}:FEED:CONT NEV", f":TRAC{n}:CLE", f":TRAC{n}:POIN {pts}",
                        f":TRAC{n}:FEED SENS", f":TRAC{n}:TST:FORM ABS",
                        f":TRAC{n}:FEED:CONT NEXT"):
            self.write(command)
        if int(self.number(f":TRAC{n}:POIN:ACT?")) != 0:
            raise RuntimeError("Trace buffer was not empty.")
        self.write(f":SOUR{n}:CURR:MODE LIST")
        idle_bit = 1 << (4 if n == 1 else 10)
        try:
            self.write(f":INIT (@{n})")
            deadline = self.clock() + timeout_s + pts * ts
            while True:
                state = int(self.query(":STAT:OPER:COND?"))
                if state & idle_bit:
                    break
                if self.clock() > deadline:
                    raise TimeoutError("Burst did not finish within the timeout.")
                self.sleep(0.01)
            self.query("*OPC?")
        except BaseException:
            for command in (f":ABOR:ACQ (@{n})", f":ABOR:TRAN (@{n})"):
                try:
                    self.smu._write(command)
                except Exception:
                    pass
            raise
        finally:
            try:
                self.smu._write(f":SOUR{n}:CURR:MODE FIX")
                self.smu._write(f":TRAC{n}:FEED:CONT NEV")
            except Exception:
                pass
        self.smu.check_errors()
        if int(self.number(f":TRAC{n}:POIN:ACT?")) != pts:
            raise RuntimeError("Trace point count differs from the request.")
        records = []
        for start in range(0, pts, 50):
            count = min(50, pts - start)
            fields = [f.strip() for f in self.query(f":TRAC{n}:DATA? {start},{count}").split(",")]
            if len(fields) != 4 * count:
                raise RuntimeError("Unexpected trace record count.")
            for k in range(count):
                v, i, stamp, status = fields[4 * k:4 * k + 4]
                records.append((float(v), float(i), float(stamp), int(float(status))))
        stamps = [r[2] for r in records]
        if any(b <= a for a, b in zip(stamps, stamps[1:])):
            raise RuntimeError("Burst timestamps are not strictly increasing.")
        for k, rec in enumerate(records):
            if rec[3] & FAULT_MASK or rec[3] & COMPLIANCE_MASK:
                raise RuntimeError(f"Burst record {k} has fault or compliance status {rec[3]}.")
        self.set_level_after_burst(i0)
        return levels, records

    def set_level_after_burst(self, i0):
        self.ch.set_current(i0)
        self.smu.check_errors()
        if self.ch.get_source_mode() != "CURR":
            raise RuntimeError("Source mode is not CURR after the burst.")
        readback = self.ch.get_current_setpoint()
        if abs(readback - i0) > 1e-9:
            raise RuntimeError("Fixed current level differs after the burst.")


# ----------------------------------------------------------------------------
# Execution
# ----------------------------------------------------------------------------

def run_name_for(plan):
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"{stamp}_{plan['file_name']}_esr"


def monitor_hold(inst, plan, i0, seconds, writer, stream, label, sleep, clock):
    low, high = plan["voltage_window_v"]
    end = clock() + seconds
    tolerance = max(0.005, 0.1 * abs(i0))
    while True:
        v, i = inst.spot()
        writer.writerow([f"{clock():.6f}", label, f"{i0:.9g}", f"{v:.9g}", f"{i:.9g}"])
        stream.flush()
        if not low <= v <= high:
            raise RuntimeError(f"Voltage {v:.4f} V left the safe window {low:.3f}..{high:.3f} V.")
        if v >= plan["compliance_v"] - 0.01:
            raise RuntimeError("Voltage reached the compliance limit.")
        if abs(i - i0) > tolerance:
            raise RuntimeError(f"Measured current {i:.4g} A differs from the bias {i0:.4g} A.")
        if clock() >= end:
            return v
        sleep(0.1)


def run_execute(document, plan, smu_factory, root=None, sleep=time.sleep, clock=time.monotonic):
    root = Path(root if root is not None else plan["run_root"])
    run_name = run_name_for(plan)
    directory = root / run_name
    directory.mkdir(parents=True, exist_ok=False)
    smu = smu_factory(plan["resource"])
    meta = {"esr_probe_schema_version": SCHEMA, "state": "running", "plan": plan,
            "run_name": run_name, "started": datetime.now().isoformat(timespec="seconds"),
            "physical_qualification": False, "error": None}
    bursts_f = open(directory / "esr_bursts.csv", "w", newline="", encoding="utf-8")
    monitor_f = open(directory / "esr_monitor.csv", "w", newline="", encoding="utf-8")
    bursts = csv.writer(bursts_f)
    monitor = csv.writer(monitor_f)
    bursts.writerow(["burst_id", "bias_a", "target_a", "repeat", "index", "time_s",
                     "voltage_v", "current_a", "status", "commanded_a"])
    monitor.writerow(["host_s", "label", "bias_a", "voltage_v", "current_a"])
    summary_rows = []
    primary = None
    inst = None
    try:
        smu.connect()
        meta["identity"] = smu.identity
        inst = Instrument(smu, plan["channel"], sleep=sleep, clock=clock)
        meta["instrument_settings"] = inst.prepare(plan)
        inst.enable_output()
        v_rest, i_rest = inst.spot()
        low, high = plan["voltage_window_v"]
        if not low <= v_rest <= high:
            raise RuntimeError(f"Starting voltage {v_rest:.4f} V is outside {low:.3f}..{high:.3f} V.")
        if abs(i_rest) > 0.002:
            raise RuntimeError(f"Zero-current check read {i_rest:.4g} A.")
        meta["start_voltage_v"] = v_rest
        v_pred_extremes = [v_rest + shift for shift in plan["predicted_cumulative_voltage_shift_v"]]
        if min(v_pred_extremes) < low or max(v_pred_extremes) > high:
            raise RuntimeError(
                "Predicted voltage drift would leave the safe window "
                f"({min(v_pred_extremes):.3f}..{max(v_pred_extremes):.3f} V predicted from a start of {v_rest:.3f} V; "
                f"window {low:.3f}..{high:.3f} V). Reduce --hold-s, --repeats or the biases, "
                "put the bias that moves away from the nearest limit first, or let the cell rest.")
        meta["start_voltage_v"] = v_rest
        burst_id = 0
        for item in plan["sequence"]:
            i0 = item["bias_a"]
            inst.set_level(i0)
            monitor_hold(inst, plan, i0, plan["hold_s"], monitor, monitor_f, "hold", sleep, clock)
            for repeat in range(1, plan["repeats"] + 1):
                for target in item["targets_a"]:
                    burst_id += 1
                    levels, records = inst.run_burst(plan, i0, target)
                    for k, (rec, cmd) in enumerate(zip(records, levels)):
                        bursts.writerow([burst_id, f"{i0:.9g}", f"{target:.9g}", repeat, k,
                                         f"{rec[2]:.9f}", f"{rec[0]:.9g}", f"{rec[1]:.9g}",
                                         rec[3], f"{cmd:.9g}"])
                    bursts_f.flush()
                    row = summarize(burst_id, i0, target, repeat, plan,
                                    [r[2] for r in records], [r[0] for r in records],
                                    [r[1] for r in records])
                    summary_rows.append(row)
                    print(format_row(row, plan["ref_ms"]))
                    monitor_hold(inst, plan, i0, plan["recover_s"], monitor, monitor_f,
                                 "recover", sleep, clock)
        inst.set_level(0.0)
    except BaseException as error:
        primary = error
        meta["error"] = {"type": type(error).__name__, "message": str(error)}
        if inst is not None:
            meta["last_commands"] = [list(item) for item in inst.history[-12:]]
            print("Last SCPI commands before the failure:", file=sys.stderr)
            for kind, command in inst.history[-12:]:
                print(f"  {kind} {command}", file=sys.stderr)
    finally:
        shutdown_ok = False
        try:
            smu.shutdown()
            shutdown_ok = True
        except BaseException as cleanup:
            meta["shutdown_error"] = f"{type(cleanup).__name__}: {cleanup}"
            if primary is None:
                primary = cleanup
        finally:
            try:
                smu.close()
            except BaseException as cleanup:
                meta["close_error"] = f"{type(cleanup).__name__}: {cleanup}"
        bursts_f.close()
        monitor_f.close()
        write_summary(directory / "esr_summary.csv", summary_rows, plan["ref_ms"])
        meta["finished"] = datetime.now().isoformat(timespec="seconds")
        meta["shutdown_verified"] = shutdown_ok
        meta["bursts_recorded"] = len(summary_rows)
        meta["state"] = "completed" if primary is None else "raised"
        (directory / "esr_metadata.json").write_text(
            json.dumps(meta, indent=2, allow_nan=False, default=str), encoding="utf-8")
        if primary is None:
            (directory / "COMPLETE").write_text("ESR probe finalized.\n", encoding="utf-8")
    if primary is not None:
        raise primary
    return directory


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


# ----------------------------------------------------------------------------
# Offline analysis
# ----------------------------------------------------------------------------

def fit_times(args):
    if not args.fit:
        return None
    values = parse_float_list(args.fit_ref_s, "--fit-ref-s")
    if any(value <= 0 for value in values):
        raise ValueError("--fit-ref-s values must be positive.")
    return values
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
    return {"valid": True, "bursts": len(rows), "destination": str(destination)}


# ----------------------------------------------------------------------------
# Self-test: simulated cell and instrument (no hardware, no repo imports)
# ----------------------------------------------------------------------------

class SimCell:
    def __init__(self, c=80.0, rs=0.010, rp=0.005, tau=0.02, v0=3.0):
        self.c, self.rs, self.rp, self.tau, self.vc, self.vp = c, rs, rp, tau, v0, 0.0

    def step(self, i, dt):
        self.vc += i * dt / self.c
        self.vp += (self.rp * i - self.vp) * dt / self.tau
        return self.vc + self.rs * i + self.vp


class SimChannel:
    def __init__(self, sim, n):
        self.sim, self.n = sim, n

    def get_output_state(self): return self.sim.on[self.n]
    def set_auto_output_on(self, flag): pass
    def get_auto_output_on(self): return False
    def set_output_off_mode(self, mode): pass
    def configure_fixed_dc(self, fn): pass
    def set_four_wire(self, flag): pass
    def set_voltage_limit(self, v): pass
    def configure_spot_measurement(self, nplc): self.sim.nplc = nplc
    def set_current(self, a): self.sim.level = a
    def get_current_setpoint(self): return self.sim.level
    def get_source_mode(self): return "CURR"
    def disable_output(self): self.sim.on[self.n] = False


class SimSMU:
    def __init__(self, resource):
        self.resource_address = resource
        self.identity = "Keysight Technologies,B2902B,SIM0001,1.0"
        self.on = {1: False, 2: False}
        self.level, self.nplc = 0.0, 1.0
        self.cell = SimCell()
        self.list, self.trace, self.ts, self.mode = [], [], 100e-6, "FIX"
        self.clock = 0.0
        self.chan1, self.chan2 = SimChannel(self, 1), SimChannel(self, 2)
        self.connected = False
        self.noise = 0.0001
        import random
        self.rng = random.Random(1)

    def connect(self): self.connected = True; return self
    def check_errors(self): pass
    def abort(self): pass
    def close(self): self.connected = False
    def shutdown(self): self.on = {1: False, 2: False}

    def _write(self, command):
        c = command.strip()
        if c.startswith(":OUTP1 ON"): self.on[1] = True
        elif c.startswith(":SOUR1:LIST:CURR:APP"): self.list += [float(x) for x in c.split(" ", 1)[1].split(",")]
        elif c.startswith(":SOUR1:LIST:CURR"): self.list = [float(x) for x in c.split(" ", 1)[1].split(",")]
        elif c.startswith(":TRIG1:ACQ:TIM "): self.ts = float(c.split()[1])
        elif c.startswith(":TRIG1:ACQ:COUN "): self.count = int(c.split()[1])
        elif c.startswith(":TRIG1:TRAN:TIM "): self.tts = float(c.split()[1])
        elif c.startswith(":TRIG1:TRAN:COUN "): self.tcount = int(c.split()[1])
        elif c.startswith(":SOUR1:CURR:MODE"): self.mode = c.split()[1]
        elif c.startswith(":INIT"): self._run()
        elif c.startswith(":TRAC1:CLE"): self.trace = []

    def _run(self):
        sub, lag, i_actual, records = 20, 20e-6, self.list[0], []
        self.cell.vp = self.cell.rp * self.list[0]
        dt = self.ts / sub
        t = 0.0
        for k, target in enumerate(self.list):
            acc_v = acc_i = 0.0
            for _ in range(sub):
                i_actual += (target - i_actual) * min(1.0, dt / lag)
                v = self.cell.step(i_actual, dt)
                acc_v += v; acc_i += i_actual
            records.append((acc_v / sub + self.rng.gauss(0, self.noise), acc_i / sub, self.clock + t, 1))
            t += self.ts
        self.clock += t + 0.5
        self.trace = records
        self.level = self.list[-1]

    def _query(self, command):
        c = command.strip()
        if c == "*OPC?": return "1"
        if c.startswith(":SYST:LFR?"): return "50"
        if c.startswith(":STAT:OPER:COND?"): return str(1 << 4)
        if c.endswith("APER?"): return f"{self.nplc / 50:.9g}"
        if "TIM? MIN" in c: return "2e-5"
        if "TIM? MAX" in c: return "1e5"
        if c.startswith(":TRIG1:ACQ:TIM?") or c.startswith(":TRIG1:TRAN:TIM?"): return f"{self.ts:.12g}"
        if c.startswith(":TRIG1:ACQ:COUN?") or c.startswith(":TRIG1:TRAN:COUN?"): return str(len(self.list))
        if c.startswith(":SOUR1:LIST:CURR:POIN?"): return str(len(self.list))
        if c.startswith(":TRAC1:POIN:ACT?"): return str(len(self.trace))
        if c.startswith(":TRAC1:DATA?"):
            a, b = [int(x) for x in c.split("?")[1].split(",")]
            return ",".join(f"{v:.9g},{i:.9g},{t:.9f},{s}" for v, i, t, s in self.trace[a:a + b])
        if c.startswith(":MEAS:VOLT?"): return f"{self.cell.vc + self.cell.rs * self.level:.9g}"
        if c.startswith(":MEAS:CURR?"): return f"{self.level:.9g}"
        return "0"


def selftest():
    import tempfile
    # 1) extraction accuracy against a known two-element model
    sim = SimSMU("SIM")
    ts, n_pre, n_pulse, n_post = 100e-6, 200, 500, 300
    levels = [0.2] * n_pre + [0.4] * n_pulse + [0.2] * n_post
    sim.list, sim.ts = levels, ts
    sim._run()
    rec = sim.trace
    res = extract_burst([r[2] for r in rec], [r[0] for r in rec], [r[1] for r in rec],
                        n_pre, n_pulse, ts, [0.001, 0.01], 0.2)
    expected = {k: 0.010 + 0.005 * (1 - math.exp(-float(k) * 1e-3 / 0.02)) for k in ("1", "10")}
    for key, want in expected.items():
        got = res["r_ohm"][key]
        assert got is not None and abs(got - want) < 0.0006, (key, got, want)
    # 2) full flow on the simulated instrument
    document = {
        "instrument": {"visa_address": "SIM", "channel": 1, "four_wire": True, "nplc": 1.0},
        "dut": {"nominal_capacitance_f": 80.0,
                "ratings": {"minimum_voltage_v": 2.19, "maximum_voltage_v": 3.81,
                            "maximum_continuous_charge_current_a": 0.4,
                            "maximum_continuous_discharge_current_a": 0.4}},
        "execution": {"expected_serial": "SIM0001", "maximum_voltage_v": 3.81, "maximum_current_a": 0.4},
        "output": {"root_directory": "unused", "file_name": "selftest", "analysis_directory": "unused"},
    }
    args = build_parser().parse_args(["--selftest", "--repeats", "2", "--hold-s", "0.2", "--recover-s", "0.2"])
    plan = build_plan(document, args)
    with tempfile.TemporaryDirectory() as tmp:
        directory = run_execute(document, plan, SimSMU, root=tmp, sleep=lambda s: None,
                                clock=iter_clock())
        assert (directory / "COMPLETE").is_file()
        out = analyze_run(directory, Path(tmp) / "analysis")
        assert out["valid"] and out["bursts"] == plan["bursts_total"]
        fit_out = fit_run(directory, Path(tmp) / "analysis", [0.001, 0.01])
        assert fit_out["bursts"] == plan["bursts_total"] and fit_out["fitted"] == plan["bursts_total"]
        want = 0.010 + 0.005 * (1 - math.exp(-0.5))
        stops = [r for r in fit_out["rows"] if r["kind"] == "interrupt"]
        assert stops and all(abs(r["r"][0.01] - want) < 0.001 for r in stops), "Recovery fit differs from the model."
        walk = predicted_shifts([{"bias_a": -0.2, "targets_a": [0.0]}], 20.0, 6, 20.0, 2.0, 12.0, 40.0, 70.0)
        assert abs(walk[0] - (-0.2 * 20.0 / 40.0 - 6 * 0.2 * 22.0 / 70.0)) < 1e-12, "Drift prediction changed."
        pair = predicted_shifts([{"bias_a": 0.2, "targets_a": [0.0]}, {"bias_a": -0.2, "targets_a": [0.0]}],
                                20.0, 2, 20.0, 2.0, 12.0, 40.0, 70.0)
        assert pair[0] > 0.2 and abs(pair[1]) < 1e-12, "Paired biases should return to the start."
    print("selftest OK: extraction within 0.6 mOhm of the model; execute/analyze flow passed.")
    return 0


def iter_clock():
    state = {"t": 0.0}

    def clock():
        state["t"] += 0.05
        return state["t"]
    return clock


# ----------------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------------

def build_parser():
    p = argparse.ArgumentParser(
        prog="python esr_probe.py",
        description="Instrument-timed ESR current-step bursts at several bias currents "
                    "(positive = charge, negative = discharge). Default is preview only.")
    p.add_argument("--config", help="Existing YAML profile (instrument, ratings, folders).")
    p.add_argument("--preview", action="store_true", help="Print the plan; no hardware (default).")
    p.add_argument("--execute", action="store_true", help="Run on hardware.")
    p.add_argument("--analyze", nargs="?", const="", default=None, metavar="RUN_NAME",
                   help="Analyze a run (with --execute: the run just recorded).")
    p.add_argument("--selftest", action="store_true", help="Offline simulated test; no hardware.")
    p.add_argument("--bias-a", default="0,0.2,-0.2,0.4,-0.4",
                   help="Bias currents in A, comma separated (default alternates sign).")
    p.add_argument("--step-a", type=float, default=0.2, help="Current step size in A (default 0.2).")
    p.add_argument("--max-current-a", type=float, default=None, help="Extra current ceiling.")
    p.add_argument("--sample-us", type=float, default=100.0, help="Sample interval in us (>=20).")
    p.add_argument("--aperture-fraction", type=float, default=0.8, help="Aperture / interval.")
    p.add_argument("--pre-ms", type=float, default=20.0)
    p.add_argument("--pulse-ms", type=float, default=50.0)
    p.add_argument("--post-ms", type=float, default=30.0)
    p.add_argument("--ref-ms", default="1,10", help="ESR reference times after the step, ms.")
    p.add_argument("--hold-s", type=float, default=3.0, help="Hold at each bias before bursts.")
    p.add_argument("--recover-s", type=float, default=1.0, help="Hold between bursts.")
    p.add_argument("--repeats", type=int, default=5)
    p.add_argument("--margin-v", type=float, default=0.10, help="Margin inside the voltage ratings.")
    p.add_argument("--window-v", default=None,
                   help="LOW,HIGH override of the safe voltage window (bench resistor checks only).")
    p.add_argument("--fit", action="store_true",
                   help="With --analyze: also write esr_fit.csv (recovery or ramp-corrected resistance).")
    p.add_argument("--fit-ref-s", default="0.01,0.1,1,2,5,8",
                   help="Reference times in seconds for --fit.")
    p.add_argument("--drift-hold-c-f", type=float, default=40.0,
                   help="Effective capacitance (F) used to predict voltage drift during the bias hold.")
    p.add_argument("--drift-cycle-c-f", type=float, default=70.0,
                   help="Net capacitance (F) used to predict drift per burst cycle (includes relaxation).")
    return p


def load_document(path):
    from experiments.config import load_config
    return load_config(path)["config"]


def default_factory(resource):
    from drivers.keysight_b2902b import KeysightB2902B
    return KeysightB2902B(resource)


def analyze_by_name(document, plan, run_name, ref_ms=None, fit_s=None):
    root = Path(plan["run_root"]) / run_name
    if not root.is_dir():
        raise ValueError(f"No ESR run named {run_name!r} inside {Path(plan['run_root']).resolve()}.")
    base = plan["analysis_directory"]
    if base is None:
        raise ValueError("Set output.analysis_directory in the profile to use --analyze.")
    result = analyze_run(root, Path(base) / run_name, ref_ms)
    if fit_s is not None:
        fit_run(root, Path(base) / run_name, fit_s)
    return result


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    if args.selftest:
        return selftest()
    if not args.config:
        parser.error("--config is required (or use --selftest).")
    if args.preview and args.execute:
        parser.error("--preview and --execute are exclusive.")
    if args.execute and args.analyze not in (None, ""):
        parser.error("--execute --analyze does not take a run name.")
    if args.analyze == "" and not args.execute:
        parser.error("--analyze without --execute requires RUN_NAME.")
    if args.fit and args.analyze is None:
        parser.error("--fit requires --analyze (with --execute or RUN_NAME).")
    try:
        document = load_document(args.config)
        plan = build_plan(document, args)
        if args.execute:
            directory = run_execute(document, plan, default_factory)
            print(f"ESR run recorded: {directory}")
            if args.analyze is not None:
                analyze_by_name(document, plan, directory.name, fit_s=fit_times(args))
            return 0
        if args.analyze is not None:
            analyze_by_name(document, plan, args.analyze, fit_s=fit_times(args))
            return 0
        print(json.dumps(plan, indent=2, allow_nan=False))
        return 0
    except (ValueError, RuntimeError, OSError, TimeoutError) as error:
        print(f"Command failed: {type(error).__name__}: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
