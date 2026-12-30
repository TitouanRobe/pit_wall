import { ScatterPlot, type ScatterPlotLayerProps } from "@nivo/scatterplot";
import { memo, useMemo } from "react";
import type { Trace } from "../api";
import { nearestIndex, useStore, type Store } from "../lib/cursor";
import { useNivoTheme, usePalette } from "../lib/mode";
import { useElementWidth } from "../lib/useElementWidth";

type Point = { x: number; y: number };
type Serie = { id: string; data: Point[] };

const MAX_POINTS = 700;
const MARGIN = { top: 8, right: 12, bottom: 34, left: 40 };

function points(trace: Trace, domain: [number, number]): Point[] {
  const idx = trace.s.flatMap((s, i) => (s >= domain[0] && s <= domain[1] ? [i] : []));
  const step = Math.max(1, Math.ceil(idx.length / MAX_POINTS));
  return idx.filter((_, k) => k % step === 0).map((i) => ({ x: trace.g_lat[i], y: trace.g_long[i] }));
}

function CursorLayer({ cursor, traces, colors }: { cursor: Store<number | null>; traces: Trace[]; colors: string[] }) {
  return function Layer({ xScale, yScale }: ScatterPlotLayerProps<Point>) {
    const palette = usePalette();
    const s = useStore(cursor);
    if (s == null) return null;
    return (
      <g>
        {traces.map((trace, k) => {
          const i = nearestIndex(trace.s, s);
          return (
            <circle
              key={k}
              cx={(xScale as (v: number) => number)(trace.g_lat[i])}
              cy={(yScale as (v: number) => number)(trace.g_long[i])}
              r={6}
              fill={colors[k]}
              stroke={palette.ink900}
              strokeWidth={2}
            />
          );
        })}
      </g>
    );
  };
}

const Plot = memo(function Plot({
  data,
  size,
  limit,
  colors,
  layer,
}: {
  data: Serie[];
  size: number;
  limit: number;
  colors: string[];
  layer: (props: ScatterPlotLayerProps<Point>) => React.ReactNode;
}) {
  const theme = useNivoTheme();
  return (
    <ScatterPlot<Point>
      data={data}
      width={size}
      height={size}
      margin={MARGIN}
      theme={theme}
      xScale={{ type: "linear", min: -limit, max: limit }}
      yScale={{ type: "linear", min: -limit, max: limit }}
      colors={colors}
      nodeSize={3}
      blendMode="normal"
      isInteractive={false}
      animate={false}
      gridXValues={[-limit, -limit / 2, 0, limit / 2, limit]}
      gridYValues={[-limit, -limit / 2, 0, limit / 2, limit]}
      axisBottom={{ tickSize: 0, tickPadding: 6, tickValues: 5, format: (v) => `${Number(v).toFixed(1)}`, legend: "Lateral g, right +", legendOffset: 28, legendPosition: "middle" }}
      axisLeft={{ tickSize: 0, tickPadding: 6, tickValues: 5, format: (v) => `${Number(v).toFixed(1)}`, legend: "Longitudinal g", legendOffset: -32, legendPosition: "middle" }}
      layers={["grid", "axes", "nodes", layer]}
    />
  );
});

export function GGDiagram({
  refTrace,
  cmpTrace,
  domain,
  cursor,
}: {
  refTrace: Trace;
  cmpTrace: Trace;
  domain: [number, number];
  cursor: Store<number | null>;
}) {
  const palette = usePalette();
  const [ref, width] = useElementWidth<HTMLDivElement>();
  const colors = useMemo(() => [palette.ref, palette.cmp], [palette]);
  const data = useMemo(
    () => [
      { id: "ref", data: points(refTrace, domain) },
      { id: "cmp", data: points(cmpTrace, domain) },
    ],
    [refTrace, cmpTrace, domain],
  );
  const limit = useMemo(() => {
    const peak = Math.max(...[refTrace, cmpTrace].flatMap((t) => [...t.g_lat, ...t.g_long].map(Math.abs)), 1);
    return Math.ceil(peak * 2) / 2;
  }, [refTrace, cmpTrace]);
  const layer = useMemo(() => CursorLayer({ cursor, traces: [refTrace, cmpTrace], colors }), [cursor, refTrace, cmpTrace, colors]);

  return (
    <div ref={ref} className="aspect-square w-full">
      {width > 0 && <Plot data={data} size={width} limit={limit} colors={colors} layer={layer} />}
    </div>
  );
}
