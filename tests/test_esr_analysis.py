"""ESR analysis: model accuracy, recorded-run replay, validity rules and the public --analyze command."""
import csv
import json
import math
from pathlib import Path
import pytest
import yaml
import smu
from analysis.esr_analysis import analyze_esr_run, extract_burst
from esr_simulation import SimSMU
from experiments.config import load_config
from profile_variants import esr_path
ROOT = Path(__file__).resolve().parents[1]
TS = 100e-6
N_PRE, N_PULSE, N_POST = 200, 500, 300
HEADER = ["burst_id", "bias_a", "target_a", "repeat", "index", "time_s",
          "voltage_v", "current_a", "status", "commanded_a"]
def model(ms):
    return 0.010 + 0.005 * (1 - math.exp(-ms * 1e-3 / 0.02))
def burst(bias, target, seed=1):
    sim = SimSMU("SIM")
    sim.rng.seed(seed)
    sim.list = [bias] * N_PRE + [target] * N_PULSE + [bias] * N_POST
    sim.ts = TS
    sim._run()
    return sim.trace
def write_run(directory, bursts, *, state="completed", configuration=None):
    directory.mkdir(parents=True)
    plan = {"n_pre": N_PRE, "n_pulse": N_PULSE, "n_post": N_POST, "sample_interval_s": TS,
            "ref_ms": [1.0, 10.0], "fit_ref_s": [0.001, 0.01], "bursts_total": len(bursts)}
    meta = {"state": state, "plan": plan}
    if configuration is not None:
        meta["configuration"] = configuration
    (directory / "esr_metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    with open(directory / "esr_bursts.csv", "w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(HEADER)
        for burst_id, (bias, target, records) in enumerate(bursts, 1):
            for k, (v, i, t, status) in enumerate(records):
                writer.writerow([burst_id, bias, target, 1, k, f"{t:.9f}", f"{v:.9g}", f"{i:.9g}", status, ""])
    return directory
def good_bursts():
    return [(0.2, 0.0, burst(0.2, 0.0, 1)), (0.2, 0.0, burst(0.2, 0.0, 2)),
            (0.2, 0.4, burst(0.2, 0.4, 3)), (0.2, 0.4, burst(0.2, 0.4, 4))]
def test_extraction_matches_the_two_element_model():
    records = burst(0.2, 0.4)
    res = extract_burst([r[2] for r in records], [r[0] for r in records], [r[1] for r in records],
                        N_PRE, N_PULSE, TS, [0.001, 0.01], 0.2)
    for key, ms in (("1", 1), ("10", 10)):
        assert res["r_ohm"][key] == pytest.approx(model(ms), abs=0.0006)
def test_recorded_run_replays_to_the_model(tmp_path):
    run = write_run(tmp_path / "run", good_bursts())
    result = analyze_esr_run(run, tmp_path / "out")
    assert result["valid"] is True and result["bursts"] == 4 and result["fitted"] == 4
    assert result["extraction_failures"] == 0 and result["configuration_checked"] is False
    json.dumps(result, allow_nan=False)
    for name in ("esr_summary.csv", "esr_by_bias.csv", "esr_fit.csv", "ANALYSIS_COMPLETE"):
        assert (tmp_path / "out" / name).is_file()
    with open(tmp_path / "out" / "esr_fit.csv", newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    stops = [r for r in rows if r["kind"] == "interrupt"]
    assert len(stops) == 2 and len([r for r in rows if r["kind"] == "step"]) == 2
    assert all(float(r["r_10ms_ohm"]) == pytest.approx(model(10), abs=0.001) for r in stops)
def test_incomplete_run_is_analyzed_but_not_valid(tmp_path):
    run = write_run(tmp_path / "run", good_bursts(), state="raised")
    result = analyze_esr_run(run, tmp_path / "out")
    assert result["valid"] is False and result["state"] == "raised"
    assert (tmp_path / "out" / "esr_summary.csv").is_file()
def test_unextractable_burst_is_counted_and_invalidates(tmp_path):
    bursts = good_bursts()
    bursts[0] = (0.2, 0.4, burst(0.2, 0.2))
    result = analyze_esr_run(write_run(tmp_path / "run", bursts), tmp_path / "out")
    assert result["extraction_failures"] == 1 and result["valid"] is False
def test_recorded_configuration_must_match(tmp_path):
    run = write_run(tmp_path / "run", good_bursts(), configuration={"esr": {"repeats": 2}})
    with pytest.raises(ValueError, match="differs from the recorded"):
        analyze_esr_run(run, tmp_path / "out", expected_document={"esr": {"repeats": 3}})
    assert not (tmp_path / "out").exists()
    result = analyze_esr_run(run, tmp_path / "out", expected_document={"esr": {"repeats": 2}})
    assert result["configuration_checked"] is True
def test_output_must_be_outside_the_run(tmp_path):
    run = write_run(tmp_path / "run", good_bursts())
    with pytest.raises(ValueError, match="outside the recorded run"):
        analyze_esr_run(run, run / "analysis")
    assert not (run / "analysis").exists()
def test_a_folder_that_is_not_a_run_is_refused(tmp_path):
    with pytest.raises(ValueError, match="not a recorded ESR run"):
        analyze_esr_run(tmp_path, tmp_path.parent / "elsewhere")
def profile_file(folder, *, with_analysis_directory=True):
    document = load_config(esr_path("paired"))["config"]
    document["output"].update(root_directory=str(folder / "runs"), file_name="esr_test",
                              analysis_directory=str(folder / "out"))
    if not with_analysis_directory:
        del document["output"]["analysis_directory"]
    path = folder / "esr.yaml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return str(path)
def reported(capsys):
    out = capsys.readouterr().out
    return json.loads(out[out.index("{"):])
def test_cli_analyze_replays_a_recorded_run(tmp_path, capsys):
    path = profile_file(tmp_path)
    write_run(tmp_path / "runs" / "run1", good_bursts())
    assert smu.main(["--config", path, "--analyze", "run1"]) == 0
    result = reported(capsys)
    assert result["valid"] is True and result["bursts"] == 4
    assert (tmp_path / "out" / "run1" / "esr_fit.csv").is_file()
def test_cli_incomplete_run_exits_nonzero(tmp_path, capsys):
    path = profile_file(tmp_path)
    write_run(tmp_path / "runs" / "run1", good_bursts(), state="raised")
    assert smu.main(["--config", path, "--analyze", "run1"]) == 1
    assert reported(capsys)["valid"] is False
def test_cli_analyze_errors(tmp_path, capsys):
    path = profile_file(tmp_path)
    assert smu.main(["--config", path, "--analyze", "missing_run"]) == 1
    assert "No recorded ESR run" in capsys.readouterr().err
    assert smu.main(["--config", path, "--analyze", "../escape"]) == 1
    assert "single recorded run-folder name" in capsys.readouterr().err
    other = tmp_path / "other"
    other.mkdir()
    assert smu.main(["--config", profile_file(other, with_analysis_directory=False),
                     "--analyze", "run1"]) == 1
    assert "analysis_directory" in capsys.readouterr().err
