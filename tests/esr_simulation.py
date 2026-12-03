"""Simulated B2902B channel and two-element cell for hardware-free ESR tests."""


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


def iter_clock():
    state = {"t": 0.0}

    def clock():
        state["t"] += 0.05
        return state["t"]
    return clock
