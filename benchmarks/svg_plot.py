"""Minimal dependency-free SVG chart generator for benchmark results."""

import math
from pathlib import Path

PALETTE = ["#5b8cff", "#38bdf8", "#34d399", "#a78bfa", "#fbbf24", "#fb7185", "#f97316", "#94a3b8"]


def _esc(text):
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def horizontal_bar_chart(title, subtitle, labels, values, value_labels, out_path, log_scale=False, accent_note=""):
    n = len(labels)
    left, right, top, bottom = 290, 120, 78 if subtitle else 58, 36
    row_h = 46
    width = 960
    height = top + n * row_h + bottom
    plot_w = width - left - right
    max_v = max(values) if values else 1
    min_v = min(values) if values else 0

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
        'font-family="Segoe UI, system-ui, sans-serif">',
        f'<rect width="{width}" height="{height}" rx="12" fill="#0a0f1c"/>',
        f'<text x="28" y="36" font-size="20" font-weight="700" fill="#e7ecf6">{_esc(title)}</text>',
    ]
    if subtitle:
        parts.append(f'<text x="28" y="60" font-size="12" fill="#8f9bb4">{_esc(subtitle)}</text>')

    if log_scale and min_v > 0:
        lo = math.log10(min_v) - 0.25
        hi = math.log10(max_v) + 0.12
        span = hi - lo if hi > lo else 1
        frac = lambda v: max(0.02, (math.log10(max(v, 1e-9)) - lo) / span)
    else:
        scale_max = max_v * 1.05 if max_v > 0 else 1
        frac = lambda v: max(0.005, v / scale_max)

    for i, (label, v, vl) in enumerate(zip(labels, values, value_labels)):
        y = top + i * row_h + 8
        color = PALETTE[i % len(PALETTE)]
        parts.append(
            f'<text x="{left - 14}" y="{y + 20}" text-anchor="end" font-size="13" fill="#d6def0">{_esc(label)}</text>'
        )
        parts.append(
            f'<rect x="{left}" y="{y + 4}" width="{plot_w}" height="22" rx="5" fill="#141d33"/>'
        )
        bw = max(4, plot_w * frac(v))
        parts.append(
            f'<rect x="{left}" y="{y + 4}" width="{bw:.1f}" height="22" rx="5" fill="{color}" opacity="0.9"/>'
        )
        parts.append(
            f'<text x="{left + bw + 10:.1f}" y="{y + 20}" font-size="13" font-weight="600" fill="#e7ecf6">{_esc(vl)}</text>'
        )
    if accent_note:
        parts.append(
            f'<text x="{left}" y="{height - 10}" font-size="11" fill="#68738e">{_esc(accent_note)}</text>'
        )
    parts.append("</svg>")
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text("\n".join(parts), encoding="utf-8")


def grouped_bar_chart(title, subtitle, groups, series_names, values_matrix, out_path, unit="ms"):
    """values_matrix: per group list of values per series."""
    ng = len(groups)
    ns = len(series_names)
    left, right, top, bottom = 80, 30, 86, 64
    group_w = 110
    width = max(760, left + right + ng * group_w + 60)
    height = 380
    plot_h = height - top - bottom
    plot_w = ng * group_w
    max_v = max(max(row) for row in values_matrix) if values_matrix else 1
    scale_max = max_v * 1.12 if max_v > 0 else 1

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
        'font-family="Segoe UI, system-ui, sans-serif">',
        f'<rect width="{width}" height="{height}" rx="12" fill="#0a0f1c"/>',
        f'<text x="28" y="34" font-size="20" font-weight="700" fill="#e7ecf6">{_esc(title)}</text>',
        f'<text x="28" y="56" font-size="12" fill="#8f9bb4">{_esc(subtitle)}</text>',
    ]
    # legend
    lx = left
    for i, name in enumerate(series_names):
        parts.append(f'<rect x="{lx}" y="68" width="12" height="12" rx="3" fill="{PALETTE[i % len(PALETTE)]}"/>')
        parts.append(f'<text x="{lx + 18}" y="79" font-size="12" fill="#c7d0e8">{_esc(name)}</text>')
        lx += 110
    # horizontal grid lines
    for tick in range(5):
        v = scale_max * tick / 4
        y = top + plot_h - (v / scale_max) * plot_h
        parts.append(f'<line x1="{left}" x2="{left + plot_w}" y1="{y:.1f}" y2="{y:.1f}" stroke="#1e2a44" stroke-width="1"/>')
        label = f"{v:.1f}" if scale_max < 100 else f"{v:.0f}"
        parts.append(f'<text x="{left - 8}" y="{y + 4:.1f}" text-anchor="end" font-size="11" fill="#68738e">{label}</text>')

    bar_slot = group_w / (ns + 0.5)
    bw = min(34, bar_slot * 0.8)
    for gi, (gname, row) in enumerate(zip(groups, values_matrix)):
        gx = left + gi * group_w + 18
        for si, v in enumerate(row):
            x = gx + si * (bw + 6)
            bh = (v / scale_max) * plot_h if max_v > 0 else 0
            y = top + plot_h - bh
            parts.append(
                f'<rect x="{x:.1f}" y="{y:.1f}" width="{bw:.1f}" height="{max(1, bh):.1f}" rx="3" fill="{PALETTE[si % len(PALETTE)]}"/>'
            )
            vlabel = f"{v:.2f}" if v < 10 else f"{v:.1f}"
            parts.append(
                f'<text x="{x + bw / 2:.1f}" y="{y - 5:.1f}" text-anchor="middle" font-size="10" fill="#c7d0e8">{vlabel}</text>'
            )
        parts.append(
            f'<text x="{gx + (ns * (bw + 6)) / 2:.1f}" y="{top + plot_h + 22}" text-anchor="middle" font-size="13" fill="#d6def0">{_esc(gname)}</text>'
        )
    parts.append(f'<text x="{width - right}" y="{height - 10}" text-anchor="end" font-size="11" fill="#68738e">{_esc(unit)}</text>')
    parts.append("</svg>")
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text("\n".join(parts), encoding="utf-8")


def fmt_compact(n):
    n = float(n)
    if abs(n) >= 1e9:
        return f"{n / 1e9:.2f}B"
    if abs(n) >= 1e6:
        return f"{n / 1e6:.2f}M"
    if abs(n) >= 1e3:
        return f"{n / 1e3:.1f}k"
    return f"{n:.1f}" if n < 10 and n != int(n) else f"{n:.0f}"
