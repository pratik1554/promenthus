const SVG_NS = "http://www.w3.org/2000/svg";

export function sparkline(values: number[], width = 96, height = 28): SVGSVGElement {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  svg.setAttribute("width", String(width));
  svg.setAttribute("height", String(height));
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", "trend");
  svg.classList.add("sparkline");
  if (values.length < 2) return svg;

  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = max - min || 1;
  const pad = 3;
  const stepX = (width - pad * 2) / (values.length - 1);
  const coords = values.map((v, i) => ({
    x: pad + i * stepX,
    y: height - pad - ((v - min) / span) * (height - pad * 2),
  }));

  const polyline = document.createElementNS(SVG_NS, "polyline");
  polyline.setAttribute("points", coords.map((c) => `${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(" "));
  polyline.setAttribute("fill", "none");
  polyline.setAttribute("stroke", "currentColor");
  polyline.setAttribute("stroke-width", "1.6");
  polyline.setAttribute("stroke-linejoin", "round");
  polyline.setAttribute("stroke-linecap", "round");
  svg.appendChild(polyline);

  const last = coords[coords.length - 1];
  const dot = document.createElementNS(SVG_NS, "circle");
  dot.setAttribute("cx", last.x.toFixed(1));
  dot.setAttribute("cy", last.y.toFixed(1));
  dot.setAttribute("r", "2");
  dot.setAttribute("fill", "currentColor");
  svg.appendChild(dot);

  return svg;
}
