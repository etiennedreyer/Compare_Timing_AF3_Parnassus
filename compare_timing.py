#!/usr/bin/env python3
"""Compare per-event timing between AtlFast3 and Parnassus across JZ slices."""

from __future__ import annotations

import argparse
import csv
import re
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import yaml

SLICES = [f"JZ{i}" for i in range(1, 10)]  # JZ1..JZ9 -> map to JZ9incl on AF3 side
AF3_SLICE_MAP = {f"JZ{i}": f"JZ{i}" for i in range(1, 9)} | {"JZ9": "JZ9incl"}

# Leading truth-jet pT cut applied by Athena's GeneratorFilters/JetFilter_JZX.py
PT_RANGES_GEV = {
    "JZ1": (20, 60),
    "JZ2": (60, 160),
    "JZ3": (160, 400),
    "JZ4": (400, 800),
    "JZ5": (800, 1300),
    "JZ6": (1300, 1800),
    "JZ7": (1800, 2500),
    "JZ8": (2500, 3200),
    "JZ9": (3200, 3900),
}
SLICE_LABELS = {jz: f"{lo}–{hi}" for jz, (lo, hi) in PT_RANGES_GEV.items()}

MS_PER_EVENT_RE = re.compile(r"^\s*ms/event:\s*([0-9.eE+-]+)\s*$")
HARDWARE_RE = re.compile(r"^\s*hardware:\s*(.+?)\s*$")
CACHE_SUFFIX_RE = re.compile(r"\s+\d+\s*K[Bi]?\s*$")
FREQ_SUFFIX_RE = re.compile(r"\s*@\s*[\d.]+\s*GHz", re.IGNORECASE)


def parse_parnassus(path: Path) -> float | None:
    if not path.exists():
        return None
    with path.open() as f:
        for line in f:
            m = MS_PER_EVENT_RE.match(line)
            if m:
                return float(m.group(1))
    return None


def parse_parnassus_hw(path: Path) -> str | None:
    if not path.exists():
        return None
    with path.open() as f:
        for line in f:
            m = HARDWARE_RE.match(line)
            if m:
                return m.group(1)
    return None


def af3_avg(slice_entries: list[dict], avg_label: str) -> float | None:
    for e in slice_entries:
        if e.get("job") == avg_label:
            v = e.get("CPU usage per event [ms]:")
            return float(v) if isinstance(v, (int, float)) else None
    return None


def canon_cpu(s: str) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    s = CACHE_SUFFIX_RE.sub("", s)
    return s


def load_hs23_table(path: Path) -> dict[str, float]:
    """Map canonical CPU model -> mean HS23 score per core (averaged over rows)."""
    accum: dict[str, list[float]] = {}
    with path.open() as f:
        for row in csv.DictReader(f):
            name = canon_cpu(row["CPU"])
            try:
                score = float(row["Score"])
                ncores = float(row["Ncores"])
            except (TypeError, ValueError):
                continue
            if ncores <= 0:
                continue
            accum.setdefault(name, []).append(score / ncores)
    return {k: sum(v) / len(v) for k, v in accum.items()}


def lookup_hs23(model: str, table: dict[str, float]) -> float | None:
    if not isinstance(model, str):
        return None
    c = canon_cpu(model)
    if c in table:
        return table[c]
    lower_map = {k.lower(): k for k in table}
    if c.lower() in lower_map:
        return table[lower_map[c.lower()]]
    nofreq = FREQ_SUFFIX_RE.sub("", c).strip()
    if nofreq in table:
        return table[nofreq]
    nofreq_map = {FREQ_SUFFIX_RE.sub("", k).strip().lower(): k for k in table}
    if nofreq.lower() in nofreq_map:
        return table[nofreq_map[nofreq.lower()]]
    return None


def af3_hs23_mean(entries: list[dict], vendor_filter: str | None,
                  hs23_table: dict[str, float]) -> tuple[float | None, int, int]:
    """Event-weighted mean HS23·s/event over matched jobs.

    Returns (mean_or_None, n_matched, n_total). Skips the synthetic
    `average*` aggregate rows so we always operate on raw per-job data.
    """
    num = 0.0
    den = 0
    matched = total = 0
    for e in entries:
        job = e.get("job", "")
        if isinstance(job, str) and job.startswith("average"):
            continue
        cm = e.get("CPU Model:")
        ms = e.get("CPU usage per event [ms]:")
        n = e.get("Number of events processed:")
        if not (isinstance(cm, str)
                and isinstance(ms, (int, float))
                and isinstance(n, (int, float))):
            continue
        if vendor_filter and vendor_filter.lower() not in cm.lower():
            continue
        total += 1
        hs23 = lookup_hs23(cm, hs23_table)
        if hs23 is None:
            continue
        matched += 1
        num += (ms / 1000.0) * hs23 * n
        den += n
    return (num / den if den else None), matched, total


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--af3", type=Path,
                    default=Path(__file__).resolve().parent / "AF3_timing.yaml")
    ap.add_argument("--parnassus-dir", type=Path,
                    default=Path("/storage/agrp/dreyet/f_delphes/cms-flow-evt/timing_results"))
    ap.add_argument("--parnassus-cpu-tmpl", default="timing_{jz}_5kevts_cpu_bs1_nsteps50.txt")
    ap.add_argument("--parnassus-gpu-tmpl", default="timing_{jz}_5kevts_gpu_bs1024_nsteps50.txt")
    ap.add_argument("--logscale", "-ls", action="store_true", help="Use logarithmic scale for y-axis")
    ap.add_argument("--multiply-gpu", default=True, action=argparse.BooleanOptionalAction,
                    help="Multiply GPU times by 1000 to make them more visible next to CPU/AF3 bars")
    ap.add_argument("--gpu", default=True, action=argparse.BooleanOptionalAction,
                    help="Show Parnassus GPU bars")
    ap.add_argument("--cpu-breakdown", default=True, action=argparse.BooleanOptionalAction,
                    help="Show per-vendor (Intel/AMD) AtlFast3 averages alongside the inclusive one")
    ap.add_argument("--hs23", action="store_true",
                    help="Convert per-event times to HEPScore23-normalized compute work "
                         "(HS23·s/event). Drops GPU bars (HS23 is CPU-only).")
    ap.add_argument("--hs23-table", type=Path,
                    default=Path(__file__).resolve().parent / "HS23scores.csv",
                    help="CSV with HEPScore23 per CPU model.")
    ap.add_argument("--proxy-cpu",
                    default="Intel(R) Xeon(R) Gold 6326 CPU @ 2.90GHz",
                    help="CPU model used as HS23 proxy when the actual host is "
                         "absent from the table (e.g. Parnassus on Gold 5320).")
    ap.add_argument("-o", "--output", type=Path,
                    default=Path(__file__).resolve().parent / "timing_comparison.png")
    args = ap.parse_args()

    af3_data = yaml.safe_load(args.af3.open())

    hs23_table: dict[str, float] = {}
    proxy_hs23: float | None = None
    if args.hs23:
        hs23_table = load_hs23_table(args.hs23_table)
        proxy_hs23 = lookup_hs23(args.proxy_cpu, hs23_table)
        if proxy_hs23 is None:
            raise SystemExit(
                f"Proxy CPU '{args.proxy_cpu}' not found in HS23 table {args.hs23_table}"
            )
        print(f"HS23 mode: proxy CPU = {args.proxy_cpu} "
              f"({proxy_hs23:.2f} HS23/core); "
              f"table has {len(hs23_table)} unique CPUs")

    # Collect numbers per JZ slice
    rows: dict[str, dict] = {}
    coverage: dict[str, tuple[int, int]] = {}  # only populated in --hs23 mode
    proxy_used = False
    for jz in SLICES:
        af3_key = AF3_SLICE_MAP[jz]
        entries = af3_data.get(af3_key, {})
        simul = entries.get("simul", [])
        recon = entries.get("recon", [])

        cpu_path = args.parnassus_dir / args.parnassus_cpu_tmpl.format(jz=jz.lower())
        gpu_path = args.parnassus_dir / args.parnassus_gpu_tmpl.format(jz=jz.lower())
        parn_cpu_ms = parse_parnassus(cpu_path)
        parn_gpu_ms = parse_parnassus(gpu_path)

        if args.hs23:
            # Parnassus CPU: lookup the actual hardware, fall back to proxy
            parn_hw = parse_parnassus_hw(cpu_path)
            parn_hs23 = lookup_hs23(parn_hw, hs23_table) if parn_hw else None
            if parn_hs23 is None:
                parn_hs23 = proxy_hs23  # proxy used (e.g. Gold 5320 case)
                proxy_used = True
            parnassus_cpu_val = (parn_cpu_ms / 1000.0 * parn_hs23
                                 if parn_cpu_ms is not None else None)

            s_mean, s_m, s_t = af3_hs23_mean(simul, None, hs23_table)
            r_mean, r_m, r_t = af3_hs23_mean(recon, None, hs23_table)
            si_mean, _, _ = af3_hs23_mean(simul, "Intel", hs23_table)
            ri_mean, _, _ = af3_hs23_mean(recon, "Intel", hs23_table)
            sa_mean, _, _ = af3_hs23_mean(simul, "AMD", hs23_table)
            ra_mean, _, _ = af3_hs23_mean(recon, "AMD", hs23_table)
            row = {
                "parnassus_cpu":     parnassus_cpu_val,
                "parnassus_gpu":     None,  # HS23 is CPU-only
                "af3_simul":         s_mean,
                "af3_recon":         r_mean,
                "af3_simul_intel":   si_mean,
                "af3_recon_intel":   ri_mean,
                "af3_simul_amd":     sa_mean,
                "af3_recon_amd":     ra_mean,
            }
            coverage[jz] = (s_m + r_m, s_t + r_t)
        else:
            row = {
                "parnassus_cpu":     parn_cpu_ms,
                "parnassus_gpu":     parn_gpu_ms,
                "af3_simul":         af3_avg(simul, "average"),
                "af3_recon":         af3_avg(recon, "average"),
                "af3_simul_intel":   af3_avg(simul, "average (Intel)"),
                "af3_recon_intel":   af3_avg(recon, "average (Intel)"),
                "af3_simul_amd":     af3_avg(simul, "average (AMD)"),
                "af3_recon_amd":     af3_avg(recon, "average (AMD)"),
            }
        rows[jz] = row

    # Plot — bar heights are in mixed units so GPU stays visible next to AF3:
    # GPU bar plotted in ms; the rest plotted in seconds (raw ms / 1000).
    # Per-bar unit annotations above the JZ1 group make this explicit.
    if args.hs23:
        # HS23 mode: single unit, GPU dropped.
        non_gpu_unit = "HS23·s"
        cpu_label = "Parnassus (CPU)*" if proxy_used else "Parnassus (CPU)"
        bar_specs = [
            (cpu_label,           "parnassus_cpu",   None,              "crimson", "HS23·s"),
            ("AtlFast3",          "af3_simul",       "af3_recon",       "green", "HS23·s"),
            ("AtlFast3 (Intel)",  "af3_simul_intel", "af3_recon_intel", "#ff7f0e", "HS23·s"),
            ("AtlFast3 (AMD)",    "af3_simul_amd",   "af3_recon_amd",   "#d62728", "HS23·s"),
        ]
    else:
        non_gpu_unit = "s" if args.multiply_gpu else "ms"
        bar_specs = [
            # label, simul_key, recon_key, color, unit
            ("Parnassus (GPU)",   "parnassus_gpu",   None,              "#17becf", "ms"),
            ("Parnassus (CPU)",   "parnassus_cpu",   None,              "crimson", non_gpu_unit),
            ("AtlFast3",          "af3_simul",       "af3_recon",       "green", non_gpu_unit),
            ("AtlFast3 (Intel)",  "af3_simul_intel", "af3_recon_intel", "#ff7f0e", non_gpu_unit),
            ("AtlFast3 (AMD)",    "af3_simul_amd",   "af3_recon_amd",   "#d62728", non_gpu_unit),
        ]
    if not args.cpu_breakdown:
        bar_specs = [s for s in bar_specs if "Intel" not in s[0] and "AMD" not in s[0]]
    mixed_units = len({spec[4] for spec in bar_specs}) > 1

    def display_factor(unit: str) -> float:
        if unit == "ms":     return 1.0     # stored in ms, display in ms
        if unit == "s":      return 1e-3    # stored in ms, display in s
        if unit == "HS23·s": return 1.0     # stored in HS23·s directly
        return 1.0

    def slice_mean(key: str, scale: int = 1) -> float | None:
        vals = [rows[jz][key] for jz in SLICES if rows[jz].get(key) is not None]
        if not vals:
            return None
        return (sum(vals) / len(vals)) / scale

    def fmt_mean(v, unit: str, decimals=None):
        if v is None:
            return ""
        if unit == "ms":
            return f"<{v:.3g} ms/evt>"
        if unit == "s":  # value stored in ms
            if decimals is not None:
                return f"<{v / 1000:.{decimals}f} s/evt>"
            return f"<{v / 1000:.3g} s/evt>"
        if unit == "HS23·s":
            if decimals is not None:
                return f"<{v:.{decimals}f} HS23·s/evt>"
            return f"<{v:.3g} HS23·s/evt>"
        return ""


    n_groups = len(SLICES)
    n_bars = len(bar_specs)
    group_width = 0.85
    bar_w = group_width / n_bars
    x = np.arange(n_groups)

    plt.rcParams.update({
        "font.size": 17,
        "axes.titlesize": 19,
        "axes.labelsize": 18,
        "xtick.labelsize": 15,
        "ytick.labelsize": 15,
        "legend.fontsize": 15,
    })
    fig, ax = plt.subplots(figsize=(10, 7))
    legend_done = set()

    for i, (label, simul_key, recon_key, color, unit) in enumerate(bar_specs):
        hide_gpu = (not args.gpu and label == "Parnassus (GPU)")
        f = display_factor(unit)
        offset = (i - (n_bars - 1) / 2) * bar_w
        for gi, jz in enumerate(SLICES):
            row = rows[jz]
            simul_v = row.get(simul_key)
            recon_v = row.get(recon_key) if recon_key else None
            if simul_v is None and recon_v is None:
                continue
            xpos = x[gi] + offset
            if recon_key is None:
                if label not in legend_done:
                    decimals = 1 if label.startswith("Parnassus (CPU)") else None
                    if hide_gpu:
                        lbl = " "
                    else:
                        lbl = f"{label}\n{fmt_mean(slice_mean(simul_key), unit, decimals)}"
                    legend_done.add(label)
                else:
                    lbl = None
                h = (simul_v or 0) * f
                alpha = 0.0 if hide_gpu else 1.0
                edge = "none" if hide_gpu else "black"
                lw = 0.0 if hide_gpu else 0.4
                ax.bar(xpos, h, bar_w, color=color, label=lbl,
                       alpha=alpha, edgecolor=edge, linewidth=lw)
                top = h
            else:
                s = (simul_v or 0) * f
                r = (recon_v or 0) * f
                key_s = f"{label} simul"
                key_r = f"{label} recon"
                dec_s = 1 if label == "AtlFast3" else None
                lbl_s = (f"{label} simul\n{fmt_mean(slice_mean(simul_key), unit, dec_s)}"
                         if key_s not in legend_done else None)
                lbl_r = (f"{label} recon\n{fmt_mean(slice_mean(recon_key), unit)}"
                         if key_r not in legend_done else None)
                ax.bar(xpos, s, bar_w, color=color, label=lbl_s,
                       edgecolor="black", linewidth=0.4)
                ax.bar(xpos, r, bar_w, bottom=s, color=color, alpha=0.55,
                       hatch="//", label=lbl_r, edgecolor="black", linewidth=0.4)
                legend_done.update([key_s, key_r])
                top = s + r
            if gi == 0 and mixed_units and not hide_gpu:
                ax.text(xpos, top, f"[{unit}]", ha="center", va="bottom",
                        fontsize=11, color="black", fontweight="bold")

    ax.set_xticks(x)
    ax.set_xticklabels([SLICE_LABELS[jz] for jz in SLICES],
                       rotation=35, ha="right")
    ax.set_xlabel("Leading truth jet transverse momentum [GeV]", labelpad=14)
    if args.hs23:
        ax.set_ylabel(r"$\langle\mathrm{HS23\cdot sec/event}\rangle$")
        # ax.set_title("Per-event timing")
        if proxy_used:
            fig.text(0.01, 0.01,
                     f"* Parnassus host not in HS23 table; "
                     f"using proxy '{args.proxy_cpu}' ({proxy_hs23:.1f} HS23/core)",
                     fontsize=9, color="gray", ha="left", va="bottom")
    else:
        ax.set_ylabel("Time per event" if mixed_units else f"Time per event [{non_gpu_unit}]")
        # ax.set_title("Per-event timing: AtlFast3 vs Parnassus")
    if args.logscale:
        ax.set_yscale("log")
        ax.set_ylim(1e1, 8e5)
    ax.grid(True, axis="y", which="both", linestyle=":", alpha=0.5)
    # Keep linear-scale headroom while placing the legend inside the axes.
    ymin, ymax = ax.get_ylim()
    if not args.logscale:
        ax.set_ylim(ymin, ymax * 1.45)
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, 0.98), ncol=2, frameon=False)
    fig.tight_layout()
    fig.savefig(args.output, dpi=150)
    print(f"Wrote {args.output}")

    # Console summary
    header = ["JZ"] + [s[0] for s in bar_specs]
    if args.hs23:
        header.append("AF3 matched/total")
    print("\n" + " | ".join(f"{h:>22}" for h in header))
    for jz in SLICES:
        row = rows[jz]
        cells = [jz]
        for label, sk, rk, _, _ in bar_specs:
            s = row.get(sk)
            r = row.get(rk) if rk else None
            if s is None and r is None:
                cells.append("-")
            else:
                tot = (s or 0) + (r or 0)
                cells.append(f"{tot:.2f}" if args.hs23 else f"{tot:.0f}")
        if args.hs23:
            m, t = coverage.get(jz, (0, 0))
            cells.append(f"{m}/{t}")
        print(" | ".join(f"{c:>22}" for c in cells))


if __name__ == "__main__":
    main()
