import { Select } from "@mantine/core";
import { motion } from "framer-motion";
import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import type { Opponent, OpponentCapture, OpponentDetail, OpponentTraces, TrackMap } from "../api";
import { TraceChart, type ChartSeries } from "../components/TraceChart";
import { Chip, ErrorBlock, LoadingBlock, PageTitle, SectionTitle, StatTile } from "../components/ui";
import { createStore, nearestIndex, useStore, type Store } from "../lib/cursor";
import { dateTime, distance, lapTime, sessionType, signed } from "../lib/format";
import { usePalette } from "../lib/mode";
import { useApi } from "../lib/useApi";

const MAX_PICKS = 4;
const LIVE_REFRESH_MS = 30_000;

type Pick = { vid: number; lap: number };

function filled(values: (number | null)[] | undefined): number[] | null {
  if (!values) return null;
  let last = values.find((v) => v != null) ?? 0;
  return values.map((v) => (v == null ? last : (last = v)));
}

function bestLap(car: Opponent): number | null {
  const clean = car.laps.filter((l) => !l.in_pits);
  if (!clean.length) return null;
  return clean.reduce((a, b) => (b.time_ms < a.time_ms ? b : a)).lap;
}

function defaultPicks(cars: Opponent[]): Pick[] {
  const timed = cars.filter((c) => bestLap(c) != null);
  const me = timed.find((c) => c.is_player);
  const others = timed.filter((c) => !c.is_player);
  const sameClass = others.filter((c) => !me || c.class === me.class);
  const rival = (sameClass.length ? sameClass : others)[0];
  return [me, rival].filter((c): c is Opponent => !!c).map((c) => ({ vid: c.vid, lap: bestLap(c)! }));
}

function EmptyState() {
  return (
    <>
      <PageTitle eyebrow="Experimental · opponents capture" title="Opponents" />
      <div className="panel max-w-[720px] px-6 py-5">
        <SectionTitle>No capture yet</SectionTitle>
        <p className="text-[14px] leading-relaxed text-bone-dim">
          Start the recorder with the experimental flag, then drive a session with other cars on track:
        </p>
        <pre className="num mt-3 rounded-md border border-line bg-ink-850 px-4 py-3 text-[13px] text-bone">.\lmu record --opponents</pre>
        <p className="mt-3 text-[13px] text-mute">
          Every car in the session is recorded beside your own laps. This page then shows who shares what data and lets you
          overlay their laps on yours.
        </p>
      </div>
    </>
  );
}

function DataChips({ car }: { car: Opponent }) {
  const tel = car.telemetry;
  return (
    <span className="flex flex-wrap gap-1.5">
      {tel.rows ? (
        <Chip tone="ref">Telemetry {tel.hz ? `${Math.round(tel.hz)} Hz` : ""}</Chip>
      ) : (
        <Chip>Scoring only {car.scoring_hz ? `${Math.round(car.scoring_hz)} Hz` : ""}</Chip>
      )}
      {tel.rows > 0 && <Chip tone={tel.inputs ? "signal" : "warn"}>{tel.inputs ? "Pedals" : "No pedals"}</Chip>}
      {tel.rows > 0 && tel.gear && <Chip>Gear</Chip>}
    </span>
  );
}

function FieldTable({
  cars,
  picks,
  colors,
  onToggle,
}: {
  cars: Opponent[];
  picks: Pick[];
  colors: string[];
  onToggle: (car: Opponent) => void;
}) {
  const best = cars.find((c) => c.best_ms != null)?.best_ms ?? null;
  return (
    <div className="panel overflow-x-auto">
      <table className="w-full min-w-[760px] text-[13px]">
        <thead>
          <tr className="border-b border-line text-left">
            <th className="label px-4 py-2.5">#</th>
            <th className="label px-2 py-2.5">Driver</th>
            <th className="label px-2 py-2.5">Car</th>
            <th className="label px-2 py-2.5 text-right">Laps</th>
            <th className="label px-2 py-2.5 text-right">Best</th>
            <th className="label px-2 py-2.5 text-right">Gap</th>
            <th className="label px-2 py-2.5">Data</th>
            <th className="label px-4 py-2.5 text-right">Overlay</th>
          </tr>
        </thead>
        <tbody>
          {cars.map((car, i) => {
            const picked = picks.findIndex((p) => p.vid === car.vid);
            const lap = bestLap(car);
            return (
              <tr
                key={car.vid}
                className={`border-b border-line/60 last:border-b-0 ${car.is_player ? "bg-ink-850" : ""}`}
              >
                <td className="num px-4 py-2 text-mute">{car.best_ms != null ? i + 1 : "-"}</td>
                <td className="px-2 py-2">
                  <span className="flex items-center gap-2">
                    {picked >= 0 && <span className="h-[10px] w-[3px] rounded-full" style={{ background: colors[picked] }} />}
                    <span className="font-medium text-bone">{car.driver}</span>
                    {car.is_player && <Chip tone="signal">You</Chip>}
                    {car.control === "ai" && <Chip>AI</Chip>}
                  </span>
                </td>
                <td className="px-2 py-2 text-bone-dim">
                  {car.vehicle ?? "-"}
                  {car.class && <span className="text-mute"> · {car.class}</span>}
                </td>
                <td className="num px-2 py-2 text-right text-bone-dim">{car.laps.length}</td>
                <td className="num px-2 py-2 text-right text-bone">{lapTime(car.best_ms)}</td>
                <td className="num px-2 py-2 text-right text-bone-dim">
                  {car.best_ms != null && best != null ? (car.best_ms === best ? "Fastest" : signed((car.best_ms - best) / 1000)) : "-"}
                </td>
                <td className="px-2 py-2">
                  <DataChips car={car} />
                </td>
                <td className="px-4 py-2 text-right">
                  <button
                    disabled={lap == null || (picked < 0 && picks.length >= MAX_PICKS)}
                    onClick={() => onToggle(car)}
                    className={`rounded border px-2.5 py-1 font-display text-[12px] font-semibold uppercase tracking-[0.1em] transition-colors disabled:opacity-30 ${
                      picked >= 0 ? "border-signal text-signal" : "border-line text-bone-dim hover:text-bone"
                    }`}
                  >
                    {picked >= 0 ? "Shown" : "Show"}
                  </button>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function PositionMap({ traces, colors, cursor }: { traces: OpponentTraces; colors: string[]; cursor: Store<number | null> }) {
  const palette = usePalette();
  const value = useStore(cursor);
  const lines = traces.laps.map((l) => ({ x: filled(l.trace.x) ?? [], z: filled(l.trace.z) ?? [] }));
  const all = lines.flatMap((l) => l.x.map((x, i) => [x, l.z[i]]));
  if (!all.length) return null;
  const xs = all.map((p) => p[0]);
  const zs = all.map((p) => p[1]);
  const [x0, x1, z0, z1] = [Math.min(...xs), Math.max(...xs), Math.min(...zs), Math.max(...zs)];
  const pad = Math.max(x1 - x0, z1 - z0) * 0.04;
  const i = value == null ? null : nearestIndex(traces.s, value);
  return (
    <svg viewBox={`${x0 - pad} ${z0 - pad} ${x1 - x0 + 2 * pad} ${z1 - z0 + 2 * pad}`} className="h-full w-full" preserveAspectRatio="xMidYMid meet">
      <g transform={`translate(0 ${z0 + z1}) scale(1 -1)`}>
        {lines.map((l, k) => (
          <polyline
            key={k}
            points={l.x.map((x, j) => `${x},${l.z[j]}`).join(" ")}
            fill="none"
            stroke={k === 0 ? palette.lineStrong : colors[k]}
            strokeOpacity={k === 0 ? 1 : 0.5}
            strokeWidth={(x1 - x0) / (k === 0 ? 120 : 400)}
            strokeLinejoin="round"
          />
        ))}
        {i != null &&
          lines.map((l, k) => <circle key={k} cx={l.x[i]} cy={l.z[i]} r={(x1 - x0) / 90} fill={colors[k]} stroke={palette.ink950} strokeWidth={(x1 - x0) / 400} />)}
      </g>
    </svg>
  );
}

function Overlay({ capture, picks, colors, cars }: { capture: OpponentCapture; picks: Pick[]; colors: string[]; cars: Opponent[] }) {
  const query = picks.map((p) => `${p.vid}:${p.lap}`).join(",");
  const traces = useApi<OpponentTraces>(picks.length ? `/opponents/captures/${capture.id}/traces?laps=${query}` : null);
  const map = useApi<TrackMap>(`/tracks/${capture.track_slug}/map`);
  const cursor = useMemo(() => createStore<number | null>(null), []);
  const length = capture.length_m;
  const [domain, setDomain] = useState<[number, number]>([0, length]);
  useEffect(() => setDomain([0, length]), [length]);

  const charts = useMemo(() => {
    const data = traces.data;
    if (!data) return null;
    const series = (key: string) =>
      data.laps
        .map((l, k): ChartSeries | null => {
          const values = filled(l.trace[key]);
          return values ? { id: `${l.vid}-${l.lap}`, label: l.driver, color: colors[k], values } : null;
        })
        .filter((x): x is ChartSeries => !!x);
    const reference = filled(data.laps[0]?.trace.t_lap) ?? [];
    const delta = data.laps.slice(1).map((l, k): ChartSeries => {
      const t = filled(l.trace.t_lap) ?? [];
      return { id: `d-${l.vid}`, label: l.driver, color: colors[k + 1], values: t.map((v, i) => v - reference[i]) };
    });
    return { delta, speed: series("speed_kmh"), throttle: series("throttle_pct"), brake: series("brake_pct"), gear: series("gear") };
  }, [traces.data, colors]);

  if (!picks.length) return <p className="panel px-5 py-4 text-[14px] text-bone-dim">Pick up to {MAX_PICKS} drivers in the table to overlay their best laps.</p>;
  if (traces.error) return <ErrorBlock message={traces.error} />;
  if (!traces.data || !charts) return <LoadingBlock height={420} />;

  const reset = () => setDomain([0, length]);
  const common = { s: traces.data.s, domain, cursor, corners: map.data?.corners ?? [], onZoom: setDomain, onReset: reset };
  const withInputs = charts.throttle.some((c) => c.values.some((v) => v > 1)) || charts.brake.some((c) => c.values.some((v) => v > 1));
  const hasGear = charts.gear.some((c) => c.values.some((v) => v > 0));
  const last = hasGear ? "gear" : withInputs ? "brake" : "speed";
  const first = traces.data.laps[0];
  const sources = traces.data.laps.filter((l) => l.source === "scoring");

  return (
    <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,8fr)_minmax(0,4fr)]">
      <div className="panel min-w-0 overflow-hidden" style={{ opacity: traces.loading ? 0.6 : 1 }}>
        <div className="flex items-center justify-between border-b border-line px-4 py-2.5">
          <span className="num text-[12px] text-bone-dim">
            {distance(domain[0])} to {distance(domain[1])}
          </span>
          <div className="flex items-center gap-4">
            <span className="hidden text-[12px] text-mute md:inline">Drag to zoom. Double click to reset.</span>
            <button
              onClick={reset}
              disabled={domain[0] <= 0 && domain[1] >= length}
              className="font-display text-[12px] font-semibold uppercase tracking-[0.1em] text-signal transition-opacity disabled:opacity-30"
            >
              Full lap
            </button>
          </div>
        </div>
        {charts.delta.length > 0 && (
          <TraceChart {...common} title={`Gap to ${first.driver} (s)`} series={charts.delta} height={120} format={(v) => signed(v, 2)} delta showCornerLabels />
        )}
        <TraceChart
          {...common}
          title="Speed (km/h)"
          series={charts.speed}
          height={190}
          format={(v) => v.toFixed(0)}
          showCornerLabels={!charts.delta.length}
          showXAxis={last === "speed"}
        />
        {withInputs && (
          <>
            <TraceChart {...common} title="Throttle (%)" series={charts.throttle} height={90} yRange={[0, 100]} format={(v) => v.toFixed(0)} />
            <TraceChart
              {...common}
              title="Brake (%)"
              series={charts.brake}
              height={90}
              yRange={[0, 100]}
              format={(v) => v.toFixed(0)}
              showXAxis={last === "brake"}
            />
          </>
        )}
        {hasGear && (
          <TraceChart {...common} title="Gear" series={charts.gear} height={70} yRange={[0, 8]} curve="stepAfter" format={(v) => v.toFixed(0)} showXAxis />
        )}
        {(sources.length > 0 || !withInputs) && (
          <p className="border-t border-line px-4 py-2.5 text-[12px] text-mute">
            {sources.length > 0 && `${sources.map((l) => l.driver).join(", ")}: no telemetry shared, trace rebuilt from scoring at ~5 Hz (speed and position only). `}
            {!withInputs && "No pedal data in the selected laps: the game does not share remote inputs here."}
          </p>
        )}
      </div>
      <div className="min-w-0 space-y-4 xl:sticky xl:top-[84px]">
        <div className="panel p-4">
          <span className="label !text-bone-dim">Positions at the cursor</span>
          <div className="mt-2 aspect-square w-full">
            <PositionMap traces={traces.data} colors={colors} cursor={cursor} />
          </div>
        </div>
        <div className="panel divide-y divide-line">
          {traces.data.laps.map((l, k) => {
            const car = cars.find((c) => c.vid === l.vid);
            return (
              <div key={`${l.vid}-${l.lap}`} className="flex items-center justify-between gap-3 px-4 py-2.5">
                <span className="flex min-w-0 items-center gap-2">
                  <span className="h-[3px] w-4 shrink-0 rounded-full" style={{ background: colors[k] }} />
                  <span className="truncate text-[13px] text-bone">{l.driver}</span>
                </span>
                <span className="flex items-center gap-3">
                  <span className="num text-[13px] text-bone">{lapTime(l.time_ms)}</span>
                  <span className="text-[11px] text-mute">
                    {l.source === "telemetry" ? `tel ${Math.round(l.hz ?? 0)} Hz` : "scoring"}
                    {car && ` · lap ${l.lap}`}
                  </span>
                </span>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}

function CaptureView({ id, captures }: { id: string; captures: OpponentCapture[] }) {
  const palette = usePalette();
  const [, setParams] = useSearchParams();
  const detail = useApi<OpponentDetail>(`/opponents/captures/${id}`);
  const colors = useMemo(() => [palette.bone, palette.ref, palette.cmp, palette.gain], [palette]);
  const [picks, setPicks] = useState<Pick[] | null>(null);
  const live = detail.data?.capture.live ?? false;
  const { reload } = detail;

  useEffect(() => setPicks(null), [id]);
  useEffect(() => {
    if (!live) return;
    const timer = window.setInterval(reload, LIVE_REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [live, reload]);

  if (detail.error) return <ErrorBlock message={detail.error} />;
  if (!detail.data) return <LoadingBlock height={520} />;
  const { capture, vehicles } = detail.data;
  const current = picks ?? defaultPicks(vehicles);
  const toggle = (car: Opponent) => {
    const lap = bestLap(car);
    if (lap == null) return;
    setPicks(current.some((p) => p.vid === car.vid) ? current.filter((p) => p.vid !== car.vid) : [...current, { vid: car.vid, lap }]);
  };
  const withTelemetry = vehicles.filter((v) => v.telemetry.rows > 0 && !v.is_player).length;
  const withInputs = vehicles.filter((v) => v.telemetry.inputs && !v.is_player).length;
  const others = vehicles.filter((v) => !v.is_player).length;

  return (
    <>
      <PageTitle
        eyebrow={
          <span className="flex items-center gap-2">
            Experimental · {sessionType(capture.session_type)}
            {capture.server ? ` · ${capture.server}` : ""}
            {capture.live && (
              <motion.span
                animate={{ opacity: [1, 0.35, 1] }}
                transition={{ duration: 1.6, repeat: Infinity }}
                className="inline-flex items-center gap-1 !text-loss"
              >
                ● Live
              </motion.span>
            )}
          </span>
        }
        title={capture.track}
      >
        <div className="w-full max-w-[420px]">
          <div className="label mb-1.5">Capture</div>
          <Select
            data={captures.map((c) => ({ value: c.id, label: `${dateTime(c.started_at)} · ${c.track} · ${c.cars} cars` }))}
            value={id}
            onChange={(v) => v && setParams({ capture: v })}
            allowDeselect={false}
            maxDropdownHeight={320}
            aria-label="Capture"
          />
        </div>
      </PageTitle>

      <div className="mb-6 grid grid-cols-2 gap-3 md:grid-cols-4">
        <StatTile index={0} label="Other cars" value={others} hint={`${vehicles.length} in the session`} />
        <StatTile index={1} label="Share telemetry" value={`${withTelemetry} / ${others}`} hint="Position, speed, gear" accent={palette.ref} />
        <StatTile index={2} label="Share pedals" value={`${withInputs} / ${others}`} hint="Throttle and brake" accent={withInputs ? palette.signal : palette.loss} />
        <StatTile
          index={3}
          label="Timed laps"
          value={vehicles.reduce((n, v) => n + v.laps.length, 0)}
          hint={capture.live ? "Refreshes every 30 s" : `Saved ${capture.updated_at ? dateTime(capture.updated_at) : ""}`}
        />
      </div>

      <SectionTitle aside="Ranked by best lap, pit laps excluded">Field</SectionTitle>
      <div className="mb-8">
        <FieldTable cars={vehicles} picks={current} colors={colors} onToggle={toggle} />
      </div>

      <SectionTitle aside="Best laps, the first one is the reference">Lap overlay</SectionTitle>
      <Overlay capture={capture} picks={current} colors={colors} cars={vehicles} />
    </>
  );
}

export default function OpponentsPage() {
  const [params] = useSearchParams();
  const captures = useApi<OpponentCapture[]>("/opponents/captures");
  if (captures.error) return <ErrorBlock message={captures.error} />;
  if (!captures.data) return <LoadingBlock height={420} />;
  if (!captures.data.length) return <EmptyState />;
  const id = params.get("capture") ?? captures.data[0].id;
  return <CaptureView key={id} id={id} captures={captures.data} />;
}
