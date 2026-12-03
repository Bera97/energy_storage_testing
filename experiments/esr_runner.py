"""ESR current-step bursts: instrument access, monitored holds and the recorded run.
Supervised bench use only; not hardware-qualified. Importing this module never connects to
hardware: the SMU is created by the factory passed to run_execute.
"""
import csv
import json
import math
import sys
import time
from datetime import datetime
from pathlib import Path
from analysis.esr_analysis import format_row, summarize, write_summary
from experiments.esr_planning import SCHEMA
SOURCE_RANGES_A = (1e-8, 1e-7, 1e-6, 1e-5, 1e-4, 1e-3, 1e-2, 1e-1, 1.0, 1.5, 3.0)
FAULT_MASK = (1 << 3) | (1 << 4) | (1 << 5) | (1 << 13)
COMPLIANCE_MASK = 0b110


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


def run_execute(document, plan, smu_factory, root=None, sleep=time.sleep, clock=time.monotonic,
                run_name=None):
    root = Path(root if root is not None else plan["run_root"])
    run_name = run_name or run_name_for(plan)
    directory = root / run_name
    directory.mkdir(parents=True, exist_ok=False)
    smu = smu_factory(plan["resource"])
    meta = {"esr_probe_schema_version": SCHEMA, "state": "running", "plan": plan,
            "run_name": run_name, "started": datetime.now().isoformat(timespec="seconds"),
            "physical_qualification": False, "error": None,
            "configuration": document}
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
