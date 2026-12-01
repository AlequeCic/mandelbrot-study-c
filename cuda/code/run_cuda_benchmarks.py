#!/usr/bin/env python3
"""Run the Mandelbrot CUDA correctness and performance experiments."""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import platform
import subprocess
import sys
import tempfile
from array import array
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from typing import TextIO


STRATEGIES = ("static", "dynamic", "warp")
DEFAULT_BLOCKS = ((8, 8), (16, 16), (32, 8), (32, 32))
MAX_CUDA_ARGUMENT = 2**31 - 1
BYTES_PER_PIXEL = 4
BYTES_PER_TASK_COUNTER = 8
BYTES_PER_FBC_BLOCK = 8
WARP_BATCH_PIXELS = 8  # WARP_BATCH in settings.h.
APPROVED = {"APPROVED_EXACT", "APPROVED_TOLERANCE"}

RAW_FIELDS = (
    "suite", "case", "strategy", "size", "block_x", "block_y", "grid_x", "grid_y",
    "workers_requested", "workers_launched", "rep", "kernel_s", "h2d_s", "d2h_s",
    "total_s", "write_s", "output_written", "fbc", "fbc_min_cycles", "fbc_max_cycles",
    "fbc_samples",
)
CORRECTNESS_FIELDS = (
    "case", "strategy", "size", "block_x", "block_y", "different_pixels",
    "max_abs_difference", "allowed_different_pixels", "allowed_max_abs_difference",
    "status", "justification",
)
SERIAL_FIELDS = ("case", "size", "rep", "compute_s", "write_s", "output_written")
SKIP_FIELDS = ("suite", "case", "strategy", "size", "block_x", "block_y",
               "workers_requested", "reason")


@dataclass(frozen=True)
class Run:
    suite: str
    case: str
    strategy: str
    size: int
    block: tuple[int, int]
    workers: int | None = None


class CommandFailure(RuntimeError):
    pass


def positive(text: str) -> int:
    value = int(text)
    if not 1 <= value <= MAX_CUDA_ARGUMENT:
        raise argparse.ArgumentTypeError(f"informe um inteiro entre 1 e {MAX_CUDA_ARGUMENT}")
    return value


def nonnegative(text: str) -> int:
    value = int(text)
    if not 0 <= value <= MAX_CUDA_ARGUMENT:
        raise argparse.ArgumentTypeError(f"informe um inteiro entre 0 e {MAX_CUDA_ARGUMENT}")
    return value


def block_size(text: str) -> tuple[int, int]:
    try:
        width, height = text.lower().split("x")
        return positive(width), positive(height)
    except (ValueError, argparse.ArgumentTypeError) as error:
        raise argparse.ArgumentTypeError("use LARGURAxALTURA, por exemplo 16x16") from error


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cuda-executable", required=True, type=Path)
    parser.add_argument("--serial-executable", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--size", type=positive, default=4096, help="lado dos casos fixos")
    parser.add_argument("--blocks", type=block_size, nargs="+", default=DEFAULT_BLOCKS)
    parser.add_argument("--warmup", type=nonnegative, default=1)
    parser.add_argument("--repetitions", type=positive, default=3)
    parser.add_argument("--strong-workers", type=positive, nargs="+")
    parser.add_argument("--weak-sizes", type=positive, nargs="+", default=(4096, 8192, 16384))
    parser.add_argument("--weak-base-workers", type=positive)
    parser.add_argument("--build-metadata", type=Path, help="arquivo de metadados da compilação")
    parser.add_argument("--ncu-executable", help="executa a análise de warps com o Nsight Compute")
    parser.add_argument("--tolerance-justification", default="",
                        help="justificativa verificada para aceitar divergência dentro do limite")
    args = parser.parse_args()

    if len(args.weak_sizes) < 2 or sorted(set(args.weak_sizes)) != list(args.weak_sizes):
        parser.error("--weak-sizes requer pelo menos dois lados em ordem estritamente crescente")
    if args.strong_workers is not None and len(set(args.strong_workers)) < 2:
        parser.error("--strong-workers requer pelo menos duas quantidades distintas de blocos")
    for executable in (args.cuda_executable, args.serial_executable):
        if not executable.is_file():
            parser.error(f"executável não encontrado: {executable}")
    if args.build_metadata is not None and not args.build_metadata.is_file():
        parser.error(f"metadados de compilação não encontrados: {args.build_metadata}")
    args.cuda_executable = args.cuda_executable.resolve()
    args.serial_executable = args.serial_executable.resolve()
    args.output_dir = args.output_dir.resolve()
    return args


def write_csv(path: Path, fields: tuple[str, ...], rows: list[dict[str, object]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def run_command(executable: Path, args: list[str], work_dir: Path, log: TextIO) -> str:
    command = [str(executable), *args]
    if executable.suffix.lower() == ".py":
        command.insert(0, sys.executable)
    display = subprocess.list2cmdline(command)
    print(f"> {display}", flush=True)
    log.write(f"> {display}\n")
    log.flush()
    process = subprocess.run(
        command, cwd=work_dir, capture_output=True, text=True, encoding="utf-8",
        errors="replace", check=False,
    )
    log.write(process.stdout)
    if process.stderr:
        log.write(f"\n[stderr]\n{process.stderr}")
    log.write(f"\n[exit={process.returncode}]\n")
    log.flush()
    if process.returncode != 0:
        details = (process.stderr or process.stdout).strip()
        raise CommandFailure(f"comando retornou {process.returncode}: {display}\n{details}")
    return process.stdout


def read_records(output: str, prefix: str) -> list[dict[str, str]]:
    records = []
    for line in output.splitlines():
        _, marker, fields = line.partition(prefix + " ")
        if marker:
            records.append(dict(field.split("=", 1) for field in fields.split()))
    return records


def read_device(output: str) -> dict[str, object]:
    lines = [line.removeprefix("cuda_device ") for line in output.splitlines()
             if line.startswith("cuda_device ")]
    if len(lines) != 1:
        raise ValueError("esperado um registro `cuda_device` de --device-info")
    device = json.loads(lines[0])
    required = (
        "sm_count", "total_memory_bytes", "max_threads_per_block", "max_block_x",
        "max_block_y", "max_grid_x", "max_grid_y",
    )
    if (not isinstance(device, dict) or not device.get("name")
            or any(not isinstance(device.get(key), int) or device[key] < 1 for key in required)
            or not isinstance(device.get("free_memory_bytes"), int)
            or device["free_memory_bytes"] < 0):
        raise ValueError(f"propriedades CUDA incompletas ou inválidas: {device}")
    return device


def duration(fields: dict[str, str], key: str) -> float:
    value = float(fields[key])
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"duração inválida para {key}: {value}")
    return value


def compare_outputs(reference: Path, candidate: Path, pixel_count: int) -> tuple[int, int]:
    expected_bytes = pixel_count * BYTES_PER_PIXEL
    for path in (reference, candidate):
        if path.stat().st_size != expected_bytes:
            raise ValueError(f"tamanho inesperado em {path}: esperado {expected_bytes} bytes")
    if array("i").itemsize != BYTES_PER_PIXEL:
        raise RuntimeError("o comparador requer int nativo de 32 bits")

    different_pixels = 0
    max_difference = 0
    chunk_size = 4 * 1024 * 1024
    with reference.open("rb") as expected, candidate.open("rb") as actual:
        while expected_chunk := expected.read(chunk_size):
            actual_chunk = actual.read(chunk_size)
            if expected_chunk == actual_chunk:
                continue
            expected_values = array("i")
            actual_values = array("i")
            expected_values.frombytes(expected_chunk)
            actual_values.frombytes(actual_chunk)
            for reference_value, candidate_value in zip(expected_values, actual_values):
                difference = abs(reference_value - candidate_value)
                different_pixels += bool(difference)
                max_difference = max(max_difference, difference)
    return different_pixels, max_difference


def system_memory() -> int | None:
    if os.name == "nt":
        from ctypes import POINTER, WinDLL, byref, c_ulonglong
        from ctypes.wintypes import BOOL

        get_memory = WinDLL("kernel32").GetPhysicallyInstalledSystemMemory
        get_memory.argtypes = (POINTER(c_ulonglong),)
        get_memory.restype = BOOL
        memory_kib = c_ulonglong()
        return memory_kib.value * 1024 if get_memory(byref(memory_kib)) else None
    if hasattr(os, "sysconf") and "SC_PHYS_PAGES" in os.sysconf_names:
        return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    return None


def environment() -> dict[str, object]:
    processor = platform.processor()
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.is_file():
        with cpuinfo.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                key, _, value = line.partition(":")
                if key.strip() == "model name":
                    processor = value.strip()
                    break
    return {
        "platform": platform.platform(), "processor": processor or platform.machine(),
        "logical_cpus": os.cpu_count(), "memory_bytes": system_memory(),
        "python_version": platform.python_version(),
    }


def build_metadata(args: argparse.Namespace) -> object:
    build_file = args.build_metadata or args.cuda_executable.with_name("cuda_build.txt")
    if not build_file.is_file():
        return None
    data = build_file.read_text(encoding="utf-8")
    if build_file.suffix.lower() == ".json":
        return json.loads(data)
    return data.strip()


class Benchmark:
    def __init__(self, args: argparse.Namespace, work_dir: Path, log: TextIO) -> None:
        self.args = args
        self.work_dir = work_dir
        self.bin_dir = work_dir / "output_binaries"
        self.bin_dir.mkdir()
        self.log = log
        self.device: dict[str, object] = {}
        self.raw: list[dict[str, object]] = []
        self.correctness: list[dict[str, object]] = []
        self.serial: list[dict[str, object]] = []
        self.skipped: list[dict[str, object]] = []
        self.execution_errors: list[str] = []
        self.references: dict[str, Path] = {}

    def run_serial(self, case: str) -> Path:
        if case in self.references:
            return self.references[case]
        reference = self.bin_dir / f"serial_{case}.bin"
        for rep in range(1, self.args.repetitions + 1):
            output_name = reference.name if rep == 1 else "-"
            output = run_command(self.args.serial_executable,
                                 [case, str(self.args.size), output_name],
                                 self.work_dir, self.log)
            records = read_records(output, "serial_summary")
            if len(records) != 1:
                raise ValueError("esperado um registro serial_summary por execução serial")
            fields = records[0]
            written = int(fields["output_written"])
            if fields["case"] != case or int(fields["size"]) != self.args.size or written != (rep == 1):
                raise ValueError(f"registro serial_summary incompatível com a execução: {fields}")
            self.serial.append({
                "case": case, "size": self.args.size, "rep": rep,
                "compute_s": duration(fields, "compute"),
                "write_s": duration(fields, "write") if written else None,
                "output_written": written,
            })
        self.references[case] = reference
        return reference

    def skip_reason(self, run: Run) -> str | None:
        width, height = run.block
        if (width > self.device["max_block_x"] or height > self.device["max_block_y"]
                or width * height > self.device["max_threads_per_block"]):
            return "Dimensões do bloco excedem os limites informados pela GPU."
        limits_key = ("fbc_kernel_max_threads_per_block" if run.suite == "fbc"
                      else "kernel_max_threads_per_block")
        kernel_name = ("static_workers" if run.strategy == "static" and run.workers is not None
                       else run.strategy)
        kernel_limit = self.device.get(limits_key, {}).get(kernel_name)
        if kernel_limit is not None and width * height > kernel_limit:
            return f"Bloco excede o limite de {kernel_limit} threads do kernel {kernel_name}."

        grid_x = (run.size + width - 1) // width
        grid_y = (run.size + height - 1) // height
        if run.workers is not None:
            work_items = grid_x * grid_y
            if run.strategy == "warp":
                work_items = (run.size**2 + WARP_BATCH_PIXELS - 1) // WARP_BATCH_PIXELS
            if run.workers > work_items:
                return f"{run.workers} blocos trabalhadores excedem as {work_items} tarefas possíveis."
            grid_x, grid_y = run.workers, 1
        if (run.workers is not None or run.strategy == "static") and (
                grid_x > self.device["max_grid_x"] or grid_y > self.device["max_grid_y"]):
            return "Dimensões da grade excedem os limites informados pela GPU."

        required = run.size**2 * BYTES_PER_PIXEL
        if run.strategy != "static":
            required += BYTES_PER_TASK_COUNTER
        if run.suite == "fbc" and run.workers is not None:
            required += run.workers * BYTES_PER_FBC_BLOCK
        free = self.device["free_memory_bytes"]
        if required > free:
            return f"Matrizes e contadores precisam de até {required} bytes; livres na GPU: {free}."
        return None

    def run_cuda(self, run: Run, output_name: str = "-") -> list[dict[str, object]]:
        width, height = run.block
        base = {
            "suite": run.suite, "case": run.case, "strategy": run.strategy, "size": run.size,
            "block_x": width, "block_y": height, "workers_requested": run.workers,
        }
        if reason := self.skip_reason(run):
            self.skipped.append({**base, "reason": reason})
            print(f"Pulando {run}: {reason}", flush=True)
            return []

        args = [run.strategy, run.case, str(run.size), str(width), str(height), output_name,
                "--warmup", str(self.args.warmup), "--repetitions", str(self.args.repetitions)]
        if run.workers is not None:
            args.extend(("--workers", str(run.workers)))
        if run.suite == "fbc":
            args.append("--fbc")
        try:
            output = run_command(self.args.cuda_executable, args, self.work_dir, self.log)
        except CommandFailure as error:
            message = str(error)
            self.execution_errors.append(message)
            self.skipped.append({**base, "reason": f"Falha de execução. Consulte benchmark.log. {message}"})
            print(f"Erro: {message}", file=sys.stderr)
            return []
        records = read_records(output, "cuda_summary")
        if len(records) != self.args.repetitions:
            raise ValueError(f"esperados {self.args.repetitions} registros cuda_summary em {run}")

        rows = []
        for rep, fields in enumerate(records, 1):
            for key in ("case", "strategy", "size", "block_x", "block_y"):
                if fields[key] != str(base[key]):
                    raise ValueError(f"registro cuda_summary incompatível com {run}: {fields}")
            grid_x = int(fields["grid_x"])
            grid_y = int(fields["grid_y"])
            workers = grid_x * grid_y
            written = int(fields["output_written"])
            if (int(fields["rep"]) != rep or grid_x < 1 or grid_y < 1
                    or (run.workers is not None and workers != run.workers)
                    or written != (output_name != "-" and rep == self.args.repetitions)):
                raise ValueError(f"grade, repetição ou gravação incompatível com {run}: {fields}")

            kernel = duration(fields, "kernel")
            d2h = duration(fields, "d2h")
            total = duration(fields, "total")
            if not math.isclose(kernel + d2h, total, abs_tol=2e-6, rel_tol=1e-6):
                raise ValueError(f"total CUDA difere de kernel + D2H em {run}: {fields}")
            row = {
                **base, "grid_x": grid_x, "grid_y": grid_y, "workers_launched": workers,
                "rep": rep, "kernel_s": kernel, "h2d_s": None, "d2h_s": d2h, "total_s": total,
                "write_s": duration(fields, "write") if written else None,
                "output_written": written,
            }
            if run.suite == "fbc":
                minimum = int(fields["fbc_min_cycles"])
                maximum = int(fields["fbc_max_cycles"])
                samples = int(fields["fbc_samples"])
                fbc = float(fields["fbc"])
                if (not 0 <= minimum <= maximum or maximum <= 0 or not 1 <= samples <= workers
                        or not math.isclose((maximum - minimum) / maximum, fbc, abs_tol=1e-6)):
                    raise ValueError(f"FBC CUDA inválido em {run}: {fields}")
                row.update(fbc=fbc, fbc_min_cycles=minimum, fbc_max_cycles=maximum,
                           fbc_samples=samples)
            rows.append(row)

        self.raw.extend(rows)
        return rows

    def check(self, run: Run) -> tuple[float, str, int] | None:
        candidate_name = "cuda_candidate.bin"
        candidate = self.bin_dir / candidate_name
        candidate.unlink(missing_ok=True)
        rows = self.run_cuda(run, candidate_name)
        if not rows:
            return None
        reference = self.run_serial(run.case)
        pixel_count = run.size**2
        differing, maximum = compare_outputs(reference, candidate, pixel_count)
        candidate.unlink()
        allowed = pixel_count // 10_000
        justification = ""
        if differing == 0:
            status = "APPROVED_EXACT"
        elif differing <= allowed and maximum <= 1:
            justification = self.args.tolerance_justification.strip()
            status = "APPROVED_TOLERANCE" if justification else "TOLERANCE_PENDING"
            if not justification:
                justification = ("Dentro da tolerância numérica. Causa ainda requer confirmação "
                                 "e justificativa para aceitar o resultado.")
        else:
            status = "REJECTED"
        self.correctness.append({
            "case": run.case, "strategy": run.strategy, "size": run.size,
            "block_x": run.block[0], "block_y": run.block[1], "different_pixels": differing,
            "max_abs_difference": maximum, "allowed_different_pixels": allowed,
            "allowed_max_abs_difference": 1, "status": status, "justification": justification,
        })
        print(f"Corretude {run.case} {run.strategy} {run.block}: {status}, "
              f"{differing}/{pixel_count} pixels; diferença máxima={maximum}", flush=True)
        return median(row["kernel_s"] for row in rows), status, rows[0]["workers_launched"]

    def execute(self, metadata: dict[str, object]) -> None:
        self.device = read_device(run_command(self.args.cuda_executable, ["--device-info"],
                                              self.work_dir, self.log))
        metadata["device"] = self.device
        sm_count = self.device["sm_count"]
        strong_workers = self.args.strong_workers or [sm_count // 8, sm_count // 4,
                                                       sm_count // 2, max(2, sm_count)]
        strong_workers = sorted({max(1, value) for value in strong_workers})
        weak_sizes = self.args.weak_sizes
        base_pixels = weak_sizes[0]**2
        max_ratio = (weak_sizes[-1]**2 + base_pixels - 1) // base_pixels
        weak_base = self.args.weak_base_workers or max(1, sm_count // max_ratio)
        weak_workers = {size: (weak_base * size**2 + base_pixels // 2) // base_pixels
                        for size in weak_sizes}
        blocks = tuple(dict.fromkeys(self.args.blocks))
        metadata["config"].update(blocks=blocks, strong_workers=strong_workers,
                                  weak_base_workers=weak_base, weak_workers=weak_workers)

        validated = {strategy: {} for strategy in STRATEGIES}
        for strategy, candidates in validated.items():
            for block in blocks:
                run = Run("block_sweep", "standard", strategy, self.args.size, block)
                result = self.check(run)
                if result is not None and result[1] in APPROVED:
                    candidates[block] = (result[0], result[2])

        preferred = sorted(blocks, key=lambda block: block != (16, 16))
        for block in preferred:
            if not all(block in candidates for candidates in validated.values()):
                continue
            workers = min(sm_count, *(candidates[block][1] for candidates in validated.values()))
            seahorse_runs = [Run(suite, "seahorse", strategy, self.args.size, block, workers)
                             for strategy in STRATEGIES for suite in ("seahorse", "fbc")]
            if any(self.skip_reason(run) for run in seahorse_runs):
                continue
            metadata["config"].update(seahorse_block=block, seahorse_workers=workers)
            for run in seahorse_runs:
                if run.suite == "seahorse":
                    self.check(run)
                else:
                    self.run_cuda(run)
            break
        else:
            self.skipped.append({
                "suite": "seahorse", "case": "seahorse", "strategy": "all", "size": self.args.size,
                "reason": ("Nenhuma geometria comum aprovada nas três estratégias e dentro dos "
                           "limites dos kernels de tempo e FBC."),
            })

        for strategy, candidates in validated.items():
            if not candidates:
                self.skipped.append({
                    "suite": "tuned_experiments", "case": "standard/seahorse",
                    "strategy": strategy, "size": self.args.size,
                    "reason": "Nenhuma configuração de bloco com corretude aprovada no caso padrão.",
                })
                continue
            ranked = sorted(candidates, key=lambda geometry: (candidates[geometry][0], geometry))
            block = next((geometry for geometry in ranked if not self.skip_reason(
                Run("strong_scaling", "standard", strategy, self.args.size, geometry,
                    strong_workers[0]))), ranked[0])
            for workers in strong_workers:
                self.run_cuda(Run("strong_scaling", "standard", strategy,
                                  self.args.size, block, workers))
            for size, workers in weak_workers.items():
                self.run_cuda(Run("weak_scaling", "standard", strategy, size, block, workers))

    def complete(self) -> bool:
        for strategy in STRATEGIES:
            points = {suite: set() for suite in ("block_sweep", "seahorse", "fbc",
                                                 "strong_scaling", "weak_scaling")}
            for row in self.raw:
                if row["strategy"] == strategy:
                    points[row["suite"]].add((row["size"], row["workers_launched"]))
            if (not points["block_sweep"] or not points["seahorse"] or not points["fbc"]
                    or len(points["strong_scaling"]) < 2
                    or len({workers for _, workers in points["weak_scaling"]}) < 2):
                return False
        return not self.execution_errors


def main() -> int:
    args = parse_args()
    try:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        if any(args.output_dir.iterdir()):
            raise ValueError(f"use uma pasta nova ou vazia para os resultados: {args.output_dir}")
        log = (args.output_dir / "benchmark.log").open("x", encoding="utf-8")
    except (OSError, ValueError) as error:
        print(f"Erro: {error}", file=sys.stderr)
        return 1

    metadata = {
        "status": "STARTED",
        "device": {},
        "config": {
            "size": args.size, "standard_max_iter": 1000, "seahorse_max_iter": 5000,
            "weak_sizes": args.weak_sizes, "blocks": args.blocks, "warmup": args.warmup,
            "repetitions": args.repetitions,
        },
        "cuda_executable": str(args.cuda_executable), "serial_executable": str(args.serial_executable),
    }
    with log, tempfile.TemporaryDirectory(prefix="mandelbrot_cuda_") as scratch:
        benchmark = Benchmark(args, Path(scratch), log)
        try:
            metadata["environment"] = environment()
            metadata["build"] = build_metadata(args)
            benchmark.execute(metadata)
            if any(row["status"] == "REJECTED" for row in benchmark.correctness):
                metadata["status"] = "CORRECTNESS_REJECTED"
            elif (not benchmark.complete()
                  or any(row["status"] == "TOLERANCE_PENDING" for row in benchmark.correctness)):
                metadata["status"] = "INCOMPLETE"
            else:
                metadata["status"] = "COMPLETE"
        except (OSError, KeyError, ValueError, RuntimeError) as error:
            metadata["status"] = "FAILED"
            metadata["error"] = str(error)
            print(f"Erro: {error}", file=sys.stderr)
        finally:
            write_csv(args.output_dir / "raw_timings.csv", RAW_FIELDS, benchmark.raw)
            write_csv(args.output_dir / "correctness.csv", CORRECTNESS_FIELDS, benchmark.correctness)
            write_csv(args.output_dir / "serial_timings.csv", SERIAL_FIELDS, benchmark.serial)
            write_csv(args.output_dir / "skipped.csv", SKIP_FIELDS, benchmark.skipped)
    if args.ncu_executable is not None:
        from profile_cuda_warps import profile_warps, record_profile_status

        try:
            profile_warps(args.cuda_executable, args.output_dir, args.ncu_executable)
            record_profile_status(metadata, None)
        except (OSError, RuntimeError) as error:
            record_profile_status(metadata, str(error))
            print(f"Erro no perfil de warps: {error}", file=sys.stderr)

    (args.output_dir / "metadata.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )

    from generate_cuda_report import generate_report

    generate_report(args.output_dir)
    print(f"{metadata['status']}: {args.output_dir}")
    return 0 if metadata["status"] == "COMPLETE" else 1


if __name__ == "__main__":
    raise SystemExit(main())
