"""Profile the same Seahorse launches recorded by the timing benchmark."""

from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys


METRICS = (
    "smsp__thread_inst_executed_per_inst_executed.ratio",
    "smsp__thread_inst_executed_pred_on_per_inst_executed.ratio",
)
CONFIG_FIELDS = (
    "case", "strategy", "size", "block_x", "block_y", "workers_requested",
)


def parse_metrics(output: str) -> dict[str, tuple[float, str]]:
    names = {"Metric Name", "Metric Unit", "Metric Value"}
    metrics: dict[str, tuple[float, str]] = {}
    indices: dict[str, int] = {}
    for line in output.splitlines():
        if not line.lstrip().startswith('"'):
            continue
        row = next(csv.reader([line.lstrip()]))
        if names.issubset(row):
            indices = {name: row.index(name) for name in names}
        elif indices and len(row) > max(indices.values()):
            metric = row[indices["Metric Name"]]
            if metric not in METRICS:
                continue
            try:
                value = float(row[indices["Metric Value"]])
            except ValueError:
                continue
            if math.isfinite(value) and 0 <= value <= 32:
                metrics[metric] = (value, row[indices["Metric Unit"]] or "threads/warp")
    return metrics


def profile_warps(cuda_executable: Path, output_dir: Path,
                  ncu_executable: str | Path | None = None) -> Path:
    executable = cuda_executable.resolve(strict=True)
    output_dir = output_dir.resolve(strict=True)
    profiler = shutil.which(str(ncu_executable or "ncu"))
    if not profiler:
        raise RuntimeError(f"Nsight Compute CLI não encontrado: {ncu_executable or 'ncu'}")

    with (output_dir / "raw_timings.csv").open(encoding="utf-8-sig", newline="") as stream:
        configurations = dict.fromkeys(
            tuple(row[key] for key in CONFIG_FIELDS)
            for row in csv.DictReader(stream)
            if row["suite"] == "seahorse"
        )
    if not configurations:
        raise RuntimeError("Nenhuma execução seahorse em raw_timings.csv")

    logs = output_dir / "ncu"
    logs.mkdir(exist_ok=True)
    errors = []
    destination = output_dir / "warp_profile.csv"
    with destination.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow((*CONFIG_FIELDS, "metric", "value", "unit"))
        for index, config in enumerate(configurations, start=1):
            case, strategy, size, block_x, block_y, workers = config
            command = [
                profiler, "--csv", "--page", "details", "--print-metric-name", "name",
                "--kernel-name", f"regex:calc_escape_time_{strategy}",
                "--launch-skip", "1", "--launch-count", "1", "--metrics", ",".join(METRICS),
                str(executable), strategy, case, size, block_x, block_y, "-",
                "--warmup", "1", "--repetitions", "1",
            ]
            if workers not in ("", "auto", "0"):
                command.extend(("--workers", workers))
            process = subprocess.run(
                command, cwd=logs, capture_output=True, text=True,
                encoding="utf-8", errors="replace", check=False,
            )
            log = logs / f"{index:02d}-{strategy}.log"
            log.write_text(process.stdout + "\n" + process.stderr, encoding="utf-8")
            measurements = parse_metrics(process.stdout) if process.returncode == 0 else {}
            for metric, (value, unit) in measurements.items():
                writer.writerow((*config, metric, value, unit))
            if measurements.keys() != set(METRICS):
                errors.append(log.name)
    if errors:
        raise RuntimeError(f"Métricas indisponíveis para: {', '.join(errors)}. Consulte {logs}.")
    return destination


def record_profile_status(metadata: dict, error: str | None) -> None:
    benchmark_status = metadata.setdefault("benchmark_status", metadata["status"])
    metadata["status"] = "INCOMPLETE" if benchmark_status == "COMPLETE" and error else benchmark_status
    metadata["profiling_status"] = "FAILED" if error else "COMPLETE"
    if error:
        metadata["profiling_error"] = error
    else:
        metadata.pop("profiling_error", None)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cuda-executable", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--ncu-executable")
    args = parser.parse_args()
    failure = None
    try:
        print(profile_warps(args.cuda_executable, args.output_dir, args.ncu_executable))
    except (OSError, RuntimeError) as error:
        failure = str(error)
        print(failure, file=sys.stderr)
    metadata_file = args.output_dir / "metadata.json"
    if metadata_file.is_file():
        metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
        record_profile_status(metadata, failure)
        metadata_file.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return int(failure is not None)


if __name__ == "__main__":
    raise SystemExit(main())
