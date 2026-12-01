#!/usr/bin/env python3
"""Gera as tabelas da seção de resultados a partir das amostras do benchmark CUDA."""

from __future__ import annotations

import argparse
import csv
import json
from collections import defaultdict
from collections.abc import Iterable, Sequence
from pathlib import Path
from statistics import median


REPO_ROOT = Path(__file__).resolve().parents[2]
OPENMP_RESULTS = Path("openmp/resultados_openmp_2026-10-29")
MPI_RESULTS = Path("mpi/resultados_mpi_2026-10-29")
ACCEPTED = {"APPROVED_EXACT", "APPROVED_TOLERANCE"}

LAUNCH_FIELDS = (
    "case", "strategy", "size", "block_x", "block_y", "grid_x", "grid_y",
    "workers_requested", "workers_launched",
)
TIMING_FIELDS = (
    *LAUNCH_FIELDS, "repetitions", "kernel_median_s", "h2d_median_s", "d2h_median_s",
    "total_median_s", "write_median_s", "writes", "d2h_percent", "pixels_per_kernel_second",
)
FBC_FIELDS = ("fbc", "fbc_min_cycles", "fbc_max_cycles", "fbc_samples")
SEAHORSE_FIELDS = (
    *TIMING_FIELDS, "correctness", "kernel_speedup_vs_static", "total_speedup_vs_static",
    "instrumented_repetitions", "fbc_median", "fbc_min_cycles_median",
    "fbc_max_cycles_median", "fbc_samples_median",
)
SCALING_FIELDS = (
    *TIMING_FIELDS, "baseline_workers", "worker_ratio", "pixels_per_worker", "pixel_ratio",
    "kernel_speedup_vs_baseline", "total_speedup_vs_baseline", "scaling_efficiency_percent",
)
COMPARISON_FIELDS = (
    "platform", "strategy", "size", "resources", "resource_unit", "environment", "kernel_or_compute_s",
    "total_s", "time_scope", "serial_s", "speedup_compute", "speedup_total",
    "efficiency_percent", "efficiency_time_scope", "source",
)

Cell = str | int | float | None
Summary = dict[str, Cell]
Raw = dict[str, str]


def read_csv(path: Path) -> list[Raw]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def write_csv(path: Path, fields: Sequence[str], rows: Iterable[Summary]) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: f"{value:.9f}" if isinstance(value, float) else value
                             for key, value in row.items()})


def optional_median(values: Iterable[float]) -> float | None:
    samples = list(values)
    return median(samples) if samples else None


def ratio(numerator: Cell, denominator: Cell) -> float | None:
    if numerator is None or denominator is None or float(denominator) <= 0:
        return None
    return float(numerator) / float(denominator)


def launch_groups(rows: Iterable[Raw]) -> dict[tuple[str, ...], list[Raw]]:
    groups: dict[tuple[str, ...], list[Raw]] = defaultdict(list)
    for row in rows:
        groups[tuple(row[field] for field in LAUNCH_FIELDS)].append(row)
    return groups


def summarize_timings(rows: Iterable[Raw]) -> list[Summary]:
    summaries: list[Summary] = []
    for group in launch_groups(rows).values():
        first = group[0]
        summary: Summary = {field: first[field] for field in LAUNCH_FIELDS}
        summary["repetitions"] = len(group)
        for quantity in ("kernel", "h2d", "d2h", "total"):
            field = f"{quantity}_s"
            summary[f"{quantity}_median_s"] = optional_median(
                float(row[field]) for row in group if row[field] != ""
            )
        writes = [float(row["write_s"]) for row in group if int(row["output_written"])]
        summary["write_median_s"] = optional_median(writes)
        summary["writes"] = len(writes)
        summary["d2h_percent"] = optional_median(
            100 * float(row["d2h_s"]) / float(row["total_s"])
            for row in group if float(row["total_s"]) > 0
        )
        summary["pixels_per_kernel_second"] = ratio(
            int(first["size"]) ** 2, summary["kernel_median_s"]
        )
        summaries.append(summary)
    return summaries


def correctness_key(row: Raw | Summary) -> tuple[str, ...]:
    return tuple(str(row[field]) for field in ("case", "strategy", "size", "block_x", "block_y"))


def sweep_order(row: Summary) -> tuple[float, int, int]:
    return float(row["kernel_median_s"]), int(row["block_x"]), int(row["block_y"])


def validated_winners(sweep: list[Summary], correctness: list[Raw]) -> list[Summary]:
    statuses = {correctness_key(row): row["status"] for row in correctness}
    winners: dict[tuple[Cell, Cell], Summary] = {}
    for row in sweep:
        status = statuses.get(correctness_key(row), "Sem validação")
        row["correctness"] = status
        if status in ACCEPTED:
            key = (row["size"], row["strategy"])
            best = winners.get(key)
            if best is None or sweep_order(row) < sweep_order(best):
                winners[key] = row
    for row in sweep:
        row["best_for_strategy"] = "sim" if row is winners.get((row["size"], row["strategy"])) else ""
    return list(winners.values())


def summarize_seahorse(timings: list[Summary], fbc_rows: list[Raw], correctness: list[Raw]) -> None:
    fbc_groups = launch_groups(fbc_rows)
    control_fields = ("size", "block_x", "block_y", "workers_launched")
    baseline = {
        tuple(row[field] for field in control_fields): row for row in timings if row["strategy"] == "static"
    }
    statuses = {correctness_key(row): row["status"] for row in correctness}
    for row in timings:
        row["correctness"] = statuses.get(correctness_key(row), "Sem validação")
        control = baseline.get(tuple(row[field] for field in control_fields))
        comparable = control is not None and row["correctness"] in ACCEPTED and (
            statuses.get(correctness_key(control)) in ACCEPTED
        )
        for timing in ("kernel", "total"):
            field = f"{timing}_median_s"
            row[f"{timing}_speedup_vs_static"] = ratio(control[field], row[field]) if comparable else None
        launch = tuple(str(row[field]) for field in LAUNCH_FIELDS)
        samples = fbc_groups.get(launch, [])
        row["instrumented_repetitions"] = len(samples)
        for field in FBC_FIELDS:
            row[f"{field}_median"] = optional_median(
                float(sample[field]) for sample in samples
                if sample[field] != "" and float(sample[field]) >= 0
            )


def summarize_scaling(rows: list[Summary], weak: bool) -> None:
    groups: dict[tuple[Cell, ...], list[Summary]] = defaultdict(list)
    for row in rows:
        key = (row["case"], row["strategy"]) if weak else (row["case"], row["strategy"], row["size"])
        groups[key].append(row)
    for group in groups.values():
        base = min(group, key=lambda row: (int(row["size"]), int(row["workers_launched"])))
        base_workers = int(base["workers_launched"])
        base_pixels = int(base["size"]) ** 2
        for row in group:
            workers = int(row["workers_launched"])
            pixels = int(row["size"]) ** 2
            row["baseline_workers"] = base_workers
            row["worker_ratio"] = workers / base_workers
            row["pixels_per_worker"] = pixels / workers
            row["pixel_ratio"] = pixels / base_pixels
            for timing in ("kernel", "total"):
                field = f"{timing}_median_s"
                row[f"{timing}_speedup_vs_baseline"] = ratio(base[field], row[field])
            speedup = row["total_speedup_vs_baseline"]
            if weak:
                row["scaling_efficiency_percent"] = (
                    100 * speedup if speedup is not None and pixels * base_workers == base_pixels * workers
                    else None
                )
            else:
                normalized = ratio(speedup, row["worker_ratio"])
                row["scaling_efficiency_percent"] = 100 * normalized if normalized is not None else None


def comparison_row(
    platform: str, strategy: Cell, size: Cell, resources: int, unit: str, environment: str,
    compute: Cell, total: Cell, scope: str, serial: Cell, source: str,
) -> Summary:
    speedup_compute = ratio(serial, compute)
    speedup_total = ratio(serial, total)
    efficiency = ratio(speedup_total if total is not None else speedup_compute, resources)
    return {
        "platform": platform, "strategy": strategy, "size": size, "resources": resources,
        "resource_unit": unit, "environment": environment, "kernel_or_compute_s": compute,
        "total_s": total, "time_scope": scope, "serial_s": serial, "speedup_compute": speedup_compute,
        "speedup_total": speedup_total, "efficiency_percent": 100 * efficiency if efficiency is not None else None,
        "efficiency_time_scope": "total" if total is not None else "cálculo",
        "source": source,
    }


def compare_versions(
    serial: list[Raw], winners: list[Summary], metadata: dict, repo_root: Path,
) -> list[Summary]:
    comparison: list[Summary] = []
    environment = metadata.get("environment", {})
    cpu = environment.get("processor") or "host desta execução"
    host = f"{cpu}, {environment['platform']}" if environment.get("platform") else str(cpu)
    device = metadata.get("device", {})
    serial_sizes = sorted({int(row["size"]) for row in serial if row["case"] == "standard"})
    for size in serial_sizes:
        serial_time = median(float(row["compute_s"]) for row in serial
                             if row["case"] == "standard" and int(row["size"]) == size)
        comparison.append(comparison_row("Serial", "referência", size, 1, "thread", host,
                                          serial_time, None, "cálculo", serial_time, "serial_timings.csv"))
        for row in winners:
            if int(row["size"]) != size:
                continue
            strategy = f"{row['strategy']} ({row['block_x']}×{row['block_y']})"
            comparison.append(comparison_row(
                "CUDA", strategy, size, int(device.get("sm_count") or 0), "SMs da GPU",
                device.get("name", "GPU desta execução"), row["kernel_median_s"], row["total_median_s"],
                "kernel + D2H", serial_time, "summary_block_sweep.csv",
            ))

    openmp_strong_path = OPENMP_RESULTS / "summary_standard_scaling.csv"
    openmp_schedule_path = OPENMP_RESULTS / "summary_scheduling.csv"
    mpi_path = MPI_RESULTS / "summary_strong_scaling.csv"
    if (repo_root / openmp_strong_path).is_file():
        openmp_rows = read_csv(repo_root / openmp_strong_path)
        best = min(openmp_rows, key=lambda row: float(row["parallel_median_s"]))
        openmp_cpu = "histórico 29/10/2026, Windows 11, Ryzen 7 5700"
        comparison.append(comparison_row(
            "OpenMP", "static contíguo", 4096, int(best["threads"]), "threads", openmp_cpu,
            float(best["parallel_median_s"]), None, "cálculo", float(best["serial_median_s"]),
            openmp_strong_path.as_posix(),
        ))
        if (repo_root / openmp_schedule_path).is_file():
            tuned = min((row for row in read_csv(repo_root / openmp_schedule_path) if row["case"] == "standard"),
                        key=lambda row: float(row["median_s"]))
            comparison.append(comparison_row(
                "OpenMP", f"{tuned['policy']} (chunk {tuned['chunk']})", 4096, int(tuned["threads"]),
                "threads", openmp_cpu, float(tuned["median_s"]), None, "cálculo",
                float(best["serial_median_s"]), openmp_schedule_path.as_posix(),
            ))
    if (repo_root / mpi_path).is_file():
        best = min(read_csv(repo_root / mpi_path), key=lambda row: float(row["total_median_s"]))
        comparison.append(comparison_row(
            "MPI", best["strategy"], 4096, int(best["processes"]), "processos",
            "histórico 29/10/2026, Windows 11, AMD Family 25 Model 80",
            float(best["compute_median_s"]), float(best["total_median_s"]),
            "maior cálculo por processo + Gather + mestre", float(best["serial_median_s"]), mpi_path.as_posix(),
        ))
    return comparison


def display(value: Cell) -> str:
    if value is None or value == "":
        return "—"
    if isinstance(value, float):
        return f"{value:.6f}".replace(".", ",")
    return str(value).replace("|", r"\|").replace("\n", " ")


def markdown_table(headers: Sequence[str], rows: Iterable[Sequence[Cell]]) -> str:
    data = list(rows)
    if not data:
        return "Nenhuma amostra registrada."
    lines = ["| " + " | ".join(headers) + " |", "| " + " | ".join(["---"] * len(headers)) + " |"]
    lines.extend("| " + " | ".join(display(value) for value in row) + " |" for row in data)
    return "\n".join(lines)


def block(row: Raw | Summary) -> str:
    return f"{row['block_x']}×{row['block_y']}"


def grid(row: Summary) -> str:
    return f"{row['grid_x']}×{row['grid_y']}"


def scaling_table(rows: list[Summary]) -> str:
    return markdown_table(
        ("Estratégia", "Lado", "Bloco", "Trabalhadores lançados", "Pixels por trabalhador",
         "Kernel (s)", "D2H (s)", "Total (s)", "D2H (%)", "Ganho total sobre a base", "Eficiência (%)"),
        [(row["strategy"], row["size"], block(row), row["workers_launched"], row["pixels_per_worker"],
          row["kernel_median_s"], row["d2h_median_s"], row["total_median_s"], row["d2h_percent"],
          row["total_speedup_vs_baseline"], row["scaling_efficiency_percent"]) for row in rows],
    )


def transfer_trend(rows: list[Summary]) -> list[str]:
    conclusions = []
    for strategy in dict.fromkeys(row["strategy"] for row in rows):
        series = sorted((row for row in rows if row["strategy"] == strategy and row["d2h_percent"] is not None),
                        key=lambda row: int(row["size"]))
        if len(series) < 2:
            continue
        first, last = series[0], series[-1]
        conclusions.append(
            f"Em `{strategy}`, a parcela D2H passou de {display(first['d2h_percent'])}% em "
            f"{first['size']}² para {display(last['d2h_percent'])}% em {last['size']}². "
            f"O tempo total passou de {display(first['total_median_s'])} s para "
            f"{display(last['total_median_s'])} s."
        )
    return conclusions


def make_charts(output_dir: Path) -> tuple[dict[str, str], str | None]:
    try:
        from plot_cuda_results import generate_plots
        return generate_plots(output_dir), None
    except ModuleNotFoundError as error:
        if error.name not in {"matplotlib", "plot_cuda_results"}:
            raise
        return {}, "Gráficos indisponíveis nesta geração. As tabelas e os dados brutos estão disponíveis."


def generate_report(output_dir: Path, repo_root: Path | None = None) -> None:
    repo_root = REPO_ROOT if repo_root is None else repo_root
    raw = read_csv(output_dir / "raw_timings.csv")
    correctness = read_csv(output_dir / "correctness.csv")
    serial = read_csv(output_dir / "serial_timings.csv")
    skipped = read_csv(output_dir / "skipped.csv")
    metadata = json.loads((output_dir / "metadata.json").read_text(encoding="utf-8"))
    profile_path = output_dir / "warp_profile.csv"
    profile = read_csv(profile_path) if profile_path.is_file() else []

    suites: dict[str, list[Raw]] = defaultdict(list)
    for row in raw:
        suites[row["suite"]].append(row)
    sweep = summarize_timings(suites["block_sweep"])
    winners = validated_winners(sweep, correctness)
    seahorse = summarize_timings(suites["seahorse"])
    summarize_seahorse(seahorse, suites["fbc"], correctness)
    strong = summarize_timings(suites["strong_scaling"])
    weak = summarize_timings(suites["weak_scaling"])
    summarize_scaling(strong, weak=False)
    summarize_scaling(weak, weak=True)
    resolution = summarize_timings(suites["resolution_sweep"])
    comparison = compare_versions(serial, winners, metadata, repo_root)

    for name, fields, rows in (
        ("summary_block_sweep", (*TIMING_FIELDS, "correctness", "best_for_strategy"), sweep),
        ("summary_seahorse", SEAHORSE_FIELDS, seahorse),
        ("summary_strong_scaling", SCALING_FIELDS, strong),
        ("summary_weak_scaling", SCALING_FIELDS, weak),
        ("comparison_serial_openmp_mpi_cuda", COMPARISON_FIELDS, comparison),
    ):
        write_csv(output_dir / f"{name}.csv", fields, rows)
    if resolution:
        write_csv(output_dir / "summary_resolution_sweep.csv", TIMING_FIELDS, resolution)

    images, chart_note = make_charts(output_dir)

    def chart(key: str, caption: str) -> str:
        return f"![{caption}]({images[key]})" if key in images else ""

    device = metadata.get("device", {})
    config = metadata.get("config", {})
    capability = device.get("compute_capability")
    if not capability and "major" in device and "minor" in device:
        capability = f"{device['major']}.{device['minor']}"
    memory_bytes = device.get("total_memory_bytes") or device.get("memory_bytes")
    vram = f"{int(memory_bytes) / 1024 ** 3:.2f} GiB" if memory_bytes else "—"

    sections = [
        "# 3. Resultados CUDA",
        f"GPU **{display(device.get('name'))}**, {display(device.get('sm_count'))} SMs, "
        f"compute capability {display(capability)} e {vram} de VRAM. "
        f"O protocolo usa {display(config.get('warmup'))} aquecimentos descartados por configuração "
        f"e solicita {display(config.get('repetitions'))} repetições. O ambiente, as opções e os dados "
        "brutos estão em `metadata.json` e `raw_timings.csv`.",
        chart_note,
        "## 3.1 Corretude",
        "A comparação usa matrizes de contagens `int32` com os mesmos parâmetros de domínio e resolução. "
        "O critério aceita igualdade exata ou até 0,01% dos pixels divergentes, com diferença máxima de "
        "uma iteração e justificativa numérica. O limite de pixels é arredondado para baixo.",
        markdown_table(
            ("Caso", "Estratégia", "Lado", "Bloco", "Pixels divergentes", "Limite", "Maior diferença", "Resultado"),
            [(row["case"], row["strategy"], row["size"], block(row), row["different_pixels"],
              row["allowed_different_pixels"], row["max_abs_difference"], row["status"]) for row in correctness],
        ),
        chart("correctness", "Pixels divergentes e limite de aceitação por configuração"),
    ]
    run_status = metadata.get("status")
    if run_status and run_status not in {"COMPLETE", "CORRECTNESS_REJECTED"}:
        sections.insert(2, f"**Execução `{run_status}`.** As tabelas registram os dados disponíveis para esta rodada.")
    if metadata.get("error"):
        sections.insert(3, f"Erro de execução registrado em `metadata.json` — {display(metadata['error'])}")
    if any(row["status"] == "REJECTED" for row in correctness):
        sections.append("**Corretude reprovada em pelo menos uma configuração.** Os desempenhos de "
                        "configurações reprovadas servem como diagnóstico. As vencedoras do caso padrão "
                        "são escolhidas entre as configurações aprovadas.")
    if any(row["status"] == "TOLERANCE_PENDING" for row in correctness):
        sections.append("**Justificativa numérica pendente.** As linhas `TOLERANCE_PENDING` cumpriram "
                        "os dois limites quantitativos e ainda precisam de justificativa. A seleção de "
                        "configurações e seus speedups usa apenas medições aprovadas.")
    tolerances = [row for row in correctness if row["status"] in {"APPROVED_TOLERANCE", "TOLERANCE_PENDING"}]
    for row in tolerances:
        justification = row.get("justification") or "Justificativa numérica pendente."
        sections.append(f"**{row['case']} / {row['strategy']} / {block(row)}.** {justification}")

    best_configurations = []
    for size in dict.fromkeys(row["size"] for row in winners):
        best = min((row for row in winners if row["size"] == size), key=sweep_order)
        best_configurations.append(
            f"Em {size}², a menor mediana de kernel foi **{display(best['kernel_median_s'])} s** "
            f"com `{best['strategy']}`, bloco {block(best)} e grade {grid(best)}."
        )

    sections.extend([
        "## 3.2 Tempos do caso padrão",
        "O caso padrão cobre a região completa e usa até 1.000 iterações por pixel. "
        "O total CUDA soma kernel e cópia GPU → CPU (D2H). A escrita é separada e sua mediana inclui "
        "somente as execuções que gravaram a matriz. A alocação, a inicialização e o aquecimento "
        "ocorrem fora do total. A região chega como argumentos do kernel, por isso H2D para a matriz "
        "é marcado como N/A. As medianas são calculadas por coluna.",
        markdown_table(
            ("Estratégia", "Lado", "Bloco", "Kernel (s)", "H2D", "D2H (s)", "Total (s)", "Escrita (s)", "D2H (%)"),
            [(row["strategy"], row["size"], block(row), row["kernel_median_s"],
              row["h2d_median_s"] if row["h2d_median_s"] is not None else "N/A", row["d2h_median_s"],
              row["total_median_s"], row["write_median_s"], row["d2h_percent"]) for row in winners],
        ),
        "## 3.3 Configurações de bloco e grade",
        "A menor mediana de tempo de kernel entre as configurações aprovadas define a vencedora de "
        "cada estratégia. A grade é a que o executável lançou na GPU.",
        markdown_table(
            ("Estratégia", "Lado", "Bloco", "Grade", "Amostras", "Kernel (s)", "Corretude", "Vencedora"),
            [(row["strategy"], row["size"], block(row), grid(row), row["repetitions"], row["kernel_median_s"],
              row["correctness"], row["best_for_strategy"]) for row in sweep],
        ),
        *best_configurations,
        chart("block_sweep", "Medianas de tempo de kernel, cópia e total por bloco e estratégia"),
        "## 3.4 Vale dos cavalos-marinhos, FBC e divergência",
        "O zoom é centrado em x = −0,743643887 e y = 0,131825904, com largura 3,0×10⁻³ e limite de 5.000 iterações. "
        "Os ganhos comparam o tempo com o controle `static` usando a mesma resolução, a mesma dimensão "
        "de bloco e o mesmo número de blocos trabalhadores para as três estratégias.",
        "A duração de cada bloco instrumentado vem da diferença de leituras locais de `clock64()`. "
        "O FBC de cada lançamento é `(T_max − T_min) / T_max` e a tabela resume a mediana entre lançamentos. "
        "Zero indica durações iguais entre os blocos e valores próximos de um indicam maior desequilíbrio. "
        "Entram na amostra os blocos que processaram pixels. A medida inclui espera e sincronização "
        "internas ao bloco durante sua execução. Os tempos oficiais vêm de lançamentos separados, "
        "com a instrumentação desativada.",
        markdown_table(
            ("Estratégia", "Bloco", "Grade", "Kernel (s)", "Total (s)", "Ganho kernel", "Ganho total",
             "FBC", "T mínimo (ciclos)", "T máximo (ciclos)", "Blocos medidos", "Corretude"),
            [(row["strategy"], block(row), grid(row), row["kernel_median_s"], row["total_median_s"],
              row["kernel_speedup_vs_static"], row["total_speedup_vs_static"], row["fbc_median"],
              row["fbc_min_cycles_median"], row["fbc_max_cycles_median"], row["fbc_samples_median"],
              row["correctness"]) for row in seahorse],
        ),
        chart("seahorse", "Desempenho e fator de balanceamento no vale dos cavalos-marinhos"),
    ])
    if profile:
        control_metrics = {
            (row["case"], row["size"], row["block_x"], row["block_y"], row["workers_requested"], row["metric"]):
            float(row["value"])
            for row in profile if row["strategy"] == "static"
        }
        profile_table = []
        for row in profile:
            key = (row["case"], row["size"], row["block_x"], row["block_y"], row["workers_requested"], row["metric"])
            baseline_value = control_metrics.get(key)
            value = float(row["value"])
            difference = value - baseline_value if baseline_value is not None else None
            profile_table.append((row["strategy"], row["size"], block(row), row["metric"], value, row["unit"], difference))
        sections.extend([
            "O perfil CUDA mede threads ativas por instrução de warp e threads com predicado verdadeiro "
            "por instrução, conforme a métrica. O perfil é uma evidência de divergência e foi coletado "
            "separadamente dos tempos oficiais.",
            markdown_table(
                ("Estratégia", "Lado", "Bloco", "Métrica do profiler", "Valor", "Unidade", "Variação ante static"),
                profile_table,
            ),
            chart("warp_profile", "Atividade média por instrução de warp"),
        ])
    else:
        sections.append("Métricas de atividade de warp não estão disponíveis nesta execução. O tempo e o "
                        "FBC mostram o efeito das estratégias no desempenho e no equilíbrio entre blocos.")
    if metadata.get("profiling_error"):
        sections.append(f"Erro do profiler registrado em `metadata.json` — {display(metadata['profiling_error'])}")

    sections.extend([
        "## 3.5 Escalabilidade forte e fraca",
        "O recurso variado é o número de blocos trabalhadores efetivamente lançados na mesma GPU. "
        "Ele representa o paralelismo programado e tem significado diferente do número de SMs físicos. "
        "A menor configuração medida de cada estratégia serve de base para os ganhos.",
        "### Forte",
        "A resolução é fixa. A eficiência forte divide o ganho de tempo total pela razão entre o número "
        "de blocos trabalhadores e o da base.",
        scaling_table(strong),
        chart("strong", "Escalabilidade forte na resolução fixa"),
        "### Fraca",
        "A resolução e o número de blocos crescem para manter iguais os pixels por trabalhador. O custo "
        "por pixel varia com o número de iterações. A eficiência fraca é `T_base / T_atual` e aparece "
        "quando a configuração manteve o número de pixels por trabalhador. A parcela D2H é a mediana "
        "de `100 × D2H / total` calculada por repetição.",
        scaling_table(weak),
        *transfer_trend(weak),
        chart("weak", "Escalabilidade fraca e parcela do tempo de cópia"),
    ])
    if resolution:
        sections.extend([
            "### Variação de resolução com configuração automática da GPU",
            markdown_table(
                ("Estratégia", "Lado", "Kernel (s)", "D2H (s)", "Total (s)", "D2H (%)"),
                [(row["strategy"], row["size"], row["kernel_median_s"], row["d2h_median_s"],
                  row["total_median_s"], row["d2h_percent"]) for row in resolution],
            ),
        ])
    sections.extend([
        "## 3.6 Speedup, eficiência e comparação com Serial, OpenMP e MPI",
        "O speedup CUDA usa a mediana serial desta execução. A eficiência CUDA aqui é o speedup de "
        "tempo total dividido pelos SMs da GPU inteira. Cada linha histórica usa sua própria referência "
        "serial e seu denominador de threads ou processos. A coluna de ambiente identifica as rodadas históricas.",
        "As linhas desta tabela usam resoluções diferentes. Compare tempos entre linhas do mesmo tamanho."
        if len({row["size"] for row in comparison}) > 1 else "",
        markdown_table(
            ("Versão", "Estratégia", "Lado", "Ambiente", "Recursos", "Serial (s)", "Cálculo/kernel (s)",
             "Total (s)", "Escopo", "Speedup cálculo", "Speedup total", "Eficiência (%)"),
            [(row["platform"], row["strategy"], row["size"], row["environment"],
              f"{row['resources']} {row['resource_unit']}", row["serial_s"], row["kernel_or_compute_s"],
              row["total_s"], row["time_scope"], row["speedup_compute"], row["speedup_total"],
              row["efficiency_percent"]) for row in comparison],
        ),
        chart("comparison", "Comparação de Serial, CUDA, OpenMP e MPI"),
    ])
    if skipped:
        sections.extend([
            "### Configurações puladas",
            markdown_table(
                ("Experimento", "Caso", "Estratégia", "Lado", "Bloco", "Trabalhadores solicitados", "Motivo"),
                [(row["suite"], row["case"], row["strategy"], row["size"], block(row),
                  row["workers_requested"], row["reason"]) for row in skipped],
            ),
        ])
    (output_dir / "RELATORIO.md").write_text("\n\n".join(section for section in sections if section) + "\n",
                                              encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output_dir", type=Path, help="pasta com CSVs de amostras e metadata.json")
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT, help="repositório com os históricos de CPU")
    args = parser.parse_args()
    generate_report(args.output_dir, args.repo_root)


if __name__ == "__main__":
    main()
