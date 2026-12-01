"""Render the benchmark's CSV tables as publication figures."""

from __future__ import annotations

import csv
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt


COLORS = {"static": "#175C8C", "dynamic": "#A54E1C", "warp": "#22826B"}
PLATFORM_COLORS = {"Serial": "#505D67", "OpenMP": "#A54E1C", "MPI": "#674890", "CUDA": "#175C8C"}
COPY_COLOR = "#79AFCA"


def read_rows(folder: Path, name: str) -> list[dict[str, str]]:
    path = folder / f"{name}.csv"
    if not path.is_file():
        return []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def decorate(ax, label: str, *, horizontal: bool = False) -> None:
    if horizontal:
        ax.set_xlabel(label)
        ax.grid(axis="x", color="#DFE6EA", linewidth=0.7)
    else:
        ax.set_ylabel(label)
        ax.grid(axis="y", color="#DFE6EA", linewidth=0.7)
    ax.set_axisbelow(True)
    ax.spines[["top", "right"]].set_visible(False)


def label_config(row: dict[str, str]) -> str:
    return f"{row['strategy']} · {row['block_x']}×{row['block_y']}"


def correctness(rows):
    positions = list(range(len(rows)))
    labels = [f"{row['case']} · {label_config(row)}" for row in rows]
    styles = {
        "APPROVED_EXACT": ("Exata", "#22826B", "o"),
        "APPROVED_TOLERANCE": ("Tolerância justificada", "#175C8C", "D"),
        "TOLERANCE_PENDING": ("Justificativa pendente", "#A54E1C", "^"),
        "REJECTED": ("Reprovada", "#B03A46", "x"),
    }
    figure, axes = plt.subplots(1, 2, sharey=True, figsize=(11.5, max(3.3, 0.34 * len(rows) + 1.7)),
                                layout="constrained")
    values = (
        [100 * int(row["different_pixels"]) / int(row["size"]) ** 2 for row in rows],
        [int(row["max_abs_difference"]) for row in rows],
    )
    for ax, points, limit, unit in zip(axes, values, (0.01, 1), ("Pixels divergentes (%)", "Diferença máxima (iterações)")):
        ax.axvline(limit, color="#505D67", linestyle="--", label="Limite")
        for status, (label, color, marker) in styles.items():
            selected = [index for index, row in enumerate(rows) if row["status"] == status]
            if selected:
                ax.scatter([points[index] for index in selected], selected, color=color, marker=marker,
                           label=label, zorder=3, clip_on=False)
        if max(points) > 10 * limit:
            ax.set_xscale("symlog", linthresh=limit)
        ax.set_xlim(left=0, right=max(ax.get_xlim()[1], limit * 1.15))
        ax.legend(loc="lower right")
        decorate(ax, unit, horizontal=True)
    axes[0].set_yticks(positions, labels)
    axes[0].invert_yaxis()
    figure.suptitle("Corretude CUDA contra a referência serial")
    return figure


def block_sweep(rows):
    figure, axes = plt.subplots(1, 2, sharey=True, width_ratios=(4, 1),
                                figsize=(12, max(3.5, 0.36 * len(rows) + 1.7)), layout="constrained")
    ax, disk = axes
    positions = list(range(len(rows)))
    kernel = [1000 * float(row["kernel_median_s"]) for row in rows]
    copy = [1000 * float(row["d2h_median_s"]) for row in rows]
    totals = [1000 * float(row["total_median_s"]) for row in rows]
    labels = [
        f"{label_config(row)} · grade {row['grid_x']}×{row['grid_y']}"
        + (" ★" if row["best_for_strategy"].lower() in {"yes", "true", "1", "sim"} else "")
        for row in rows
    ]
    ax.barh(positions, kernel, color="#175C8C", label="Kernel")
    ax.barh(positions, copy, left=kernel, color=COPY_COLOR, label="D2H")
    ax.scatter(totals, positions, marker="|", s=130, color="#212D36", label="Mediana do total", zorder=3)
    ax.set_yticks(positions, labels)
    ax.invert_yaxis()
    ax.legend(loc="lower right")
    figure.suptitle(f"Caso padrão · desempenho por bloco e grade ({rows[0]['size']}²)")
    decorate(ax, "Tempo (ms) · ★ menor tempo de kernel por estratégia", horizontal=True)
    writes = [(idx, 1000 * float(row["write_median_s"])) for idx, row in enumerate(rows) if row["write_median_s"]]
    if writes:
        disk.barh([idx for idx, _ in writes], [value for _, value in writes], color="#674890")
    decorate(disk, "Escrita (ms)", horizontal=True)
    return figure


def seahorse(rows):
    labels = [row["strategy"] for row in rows]
    positions = list(range(len(rows)))
    colors = [COLORS[row["strategy"]] for row in rows]
    figure, axes = plt.subplots(1, 2, figsize=(10.5, 4.1), layout="constrained")
    kernel = [1000 * float(row["kernel_median_s"]) for row in rows]
    copy = [1000 * float(row["d2h_median_s"]) for row in rows]
    axes[0].bar(positions, kernel, color=colors, label="Kernel")
    axes[0].bar(positions, copy, bottom=kernel, color=COPY_COLOR, label="D2H")
    axes[0].scatter(positions, [1000 * float(row["total_median_s"]) for row in rows],
                    marker="_", s=150, color="#212D36", label="Mediana do total", zorder=3)
    axes[0].legend()
    axes[0].set_xticks(positions, labels)
    decorate(axes[0], "Tempo mediano (ms)")
    measured = [(i, float(row["fbc_median"])) for i, row in enumerate(rows) if row["fbc_median"]]
    if measured:
        axes[1].bar([i for i, _ in measured], [value for _, value in measured],
                    color=[colors[i] for i, _ in measured])
    else:
        axes[1].text(0.5, 0.5, "FBC indisponível", ha="center", transform=axes[1].transAxes)
    axes[1].set_xticks(positions, labels)
    axes[1].set_ylim(0, 1)
    decorate(axes[1], "Fator de balanceamento de carga")
    figure.suptitle("Seahorse · desempenho e FBC em execuções separadas")
    return figure


def warp_profile(rows):
    known = {
        "smsp__thread_inst_executed_per_inst_executed.ratio": ("Ativas", "#175C8C", -0.19),
        "smsp__thread_inst_executed_pred_on_per_inst_executed.ratio": ("Com predicado verdadeiro", "#A54E1C", 0.19),
    }
    figure, ax = plt.subplots(figsize=(8, 4.3), layout="constrained")
    strategies = list(dict.fromkeys(row["strategy"] for row in rows))
    for metric, (label, color, offset) in known.items():
        series = [(strategies.index(row["strategy"]) + offset, float(row["value"]))
                  for row in rows if row["metric"] == metric]
        if series:
            ax.bar([x for x, _ in series], [y for _, y in series], width=0.36, label=label, color=color)
    ax.set_xticks(range(len(strategies)), strategies)
    ax.set_ylim(0, 37)
    ax.axhline(32, color="#505D67", linestyle="--", linewidth=1)
    ax.legend(loc="upper right")
    ax.set_title("Seahorse · participação das threads por warp")
    decorate(ax, "Threads por instrução de warp")
    return figure


def scaling(rows, *, weak: bool):
    figure, axes = plt.subplots(1, 3, figsize=(13, 4.3), layout="constrained")
    x_key = "size" if weak else "workers_launched"
    x_label = "Lado da imagem (pixels)" if weak else "Blocos trabalhadores lançados"
    last_key = "scaling_efficiency_percent" if weak else "total_speedup_vs_baseline"
    last_label = "Eficiência fraca (%)" if weak else "Speedup total (×)"
    for strategy in dict.fromkeys(row["strategy"] for row in rows):
        series = sorted((row for row in rows if row["strategy"] == strategy), key=lambda row: int(row[x_key]))
        color = COLORS[strategy]
        for ax, key, scale in zip(axes, ("total_median_s", "d2h_percent", last_key), (1000, 1, 1)):
            points = [(int(row[x_key]), float(row[key]) * scale) for row in series if row[key]]
            if points:
                ax.plot([x for x, _ in points], [y for _, y in points], "o-", label=strategy, color=color)
    ticks = sorted({int(row[x_key]) for row in rows})
    for ax, y_label in zip(axes, ("Tempo total mediano (ms)", "Parcela da cópia D2H (%)", last_label)):
        ax.set_xscale("log", base=2)
        ax.set_xticks(ticks, [str(tick) for tick in ticks])
        ax.set_xlabel(x_label)
        decorate(ax, y_label)
    axes[0].legend()
    figure.suptitle("Escalabilidade fraca · problema e orçamento crescem juntos" if weak
                    else "Escalabilidade forte · resolução fixa")
    return figure


def comparison(rows):
    figure, axes = plt.subplots(1, 3, sharey=True, figsize=(13.2, max(4.2, 0.45 * len(rows) + 1.8)),
                                layout="constrained")
    positions = list(range(len(rows)))
    labels = [f"{row['platform']} · {row['strategy']}\n{row['size']}² · {row['resources']} {row['resource_unit']}"
              for row in rows]
    colors = [PLATFORM_COLORS.get(row["platform"], "#505D67") for row in rows]
    panels = (
        ("kernel_or_compute_s", "total_s", "Tempo (s)", "Cálculo/kernel", "Total"),
        ("speedup_compute", "speedup_total", "Speedup (×)", "Cálculo/kernel", "Total"),
        ("efficiency_percent", "", "Eficiência normalizada (%)", "Conforme escopo da tabela", ""),
    )
    for ax, (primary, secondary, unit, first_label, second_label) in zip(axes, panels):
        points = [(i, float(row[primary])) for i, row in enumerate(rows) if row[primary]]
        if points:
            ax.barh([i for i, _ in points], [value for _, value in points],
                    color=[colors[i] for i, _ in points], alpha=0.75, label=first_label)
        if secondary:
            totals = [(i, float(row[secondary])) for i, row in enumerate(rows) if row[secondary]]
            if totals:
                ax.scatter([value for _, value in totals], [i for i, _ in totals],
                           marker="|", s=155, color="#202A34", label=second_label)
        decorate(ax, unit, horizontal=True)
        if ax.get_legend_handles_labels()[0]:
            ax.legend(loc="lower right")
    axes[0].set_yticks(positions, labels)
    axes[0].invert_yaxis()
    title = "Serial, OpenMP, MPI e CUDA"
    if len({row["size"] for row in rows}) > 1:
        title += " · medições em resoluções diferentes"
    figure.suptitle(title)
    return figure


def generate_plots(output_dir: Path) -> dict[str, str]:
    """Return report-relative figure paths, only for tables with data."""
    matplotlib.rcParams.update({
        "font.size": 10, "axes.titleweight": "bold", "figure.titlesize": 14,
        "figure.titleweight": "bold", "savefig.facecolor": "white",
    })
    charts = (
        ("correctness", "correctness", "corretude", correctness),
        ("block_sweep", "summary_block_sweep", "tempos_blocos_e_grades", block_sweep),
        ("seahorse", "summary_seahorse", "seahorse_tempo_e_fbc", seahorse),
        ("warp_profile", "warp_profile", "seahorse_atividade_warps", warp_profile),
        ("strong", "summary_strong_scaling", "escalabilidade_forte", lambda rows: scaling(rows, weak=False)),
        ("weak", "summary_weak_scaling", "escalabilidade_fraca", lambda rows: scaling(rows, weak=True)),
        ("comparison", "comparison_serial_openmp_mpi_cuda", "comparacao_implementacoes", comparison),
    )
    images = {}
    for key, input_name, output_name, render in charts:
        rows = read_rows(output_dir, input_name)
        if not rows:
            continue
        relative = f"graficos/{output_name}.png"
        destination = output_dir / relative
        destination.parent.mkdir(exist_ok=True)
        figure = render(rows)
        try:
            figure.savefig(destination, dpi=180)
        finally:
            plt.close(figure)
        images[key] = relative
    return images
