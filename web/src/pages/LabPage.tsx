import { Select } from "@mantine/core";
import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import type { ChannelStatus, LabSession, SessionListItem, TrackMap } from "../api";
import { TraceChart, type ChartSeries } from "../components/TraceChart";
import { Chip, ErrorBlock, LoadingBlock, PageTitle, SectionTitle, StatTile, type ChipTone } from "../components/ui";
import { createStore } from "../lib/cursor";
import { distance, lapTime, sessionType, shortDate } from "../lib/format";
import { usePalette } from "../lib/mode";
import { useApi } from "../lib/useApi";
import type { Palette } from "../theme";

const WHEELS = ["fl", "fr", "rl", "rr"] as const;
type Wheel = (typeof WHEELS)[number];
const WHEEL_LABELS: Record<Wheel, string> = { fl: "FL", fr: "FR", rl: "RL", rr: "RR" };

type Line = { key: string; label: string; color: string };
type Chart = {
  title: string;
  lines: Line[];
  height?: number;
  digits?: number;
  yRange?: [number, number];
  step?: boolean;
};
type Section = { title: string; aside?: string; charts: Chart[] };

const wheelColors = (p: Palette): Record<Wheel, string> => ({ fl: p.ref, fr: p.cmp, rl: p.gain, rr: p.best });

function perWheel(base: string, p: Palette): Line[] {
  const colors = wheelColors(p);
  return WHEELS.map((w) => ({ key: `${base}_${w}`, label: WHEEL_LABELS[w], color: colors[w] }));
}

function rawVsFiltered(raw: string, filtered: string, p: Palette): Line[] {
  return [
    { key: raw, label: "Raw", color: p.boneDim },
    { key: filtered, label: "Filtered", color: p.signal },
  ];
}

function sections(p: Palette, treadWheel: Wheel): Section[] {
  return [
    {
      title: "Driver inputs",
      aside: "Filtered minus raw shows what the aids take away",
      charts: [
        { title: "Speed (km/h)", lines: [{ key: "speed_kmh", label: "Speed", color: p.bone }], height: 150, digits: 0 },
        { title: "Throttle (%)", lines: rawVsFiltered("throttle_pct", "throttle_filtered_pct", p), yRange: [0, 100], digits: 0 },
        { title: "Brake (%)", lines: rawVsFiltered("brake_pct", "brake_filtered_pct", p), yRange: [0, 100], digits: 0 },
        { title: "Steering (%)", lines: rawVsFiltered("steering_pct", "steering_filtered_pct", p), digits: 0 },
        { title: "Clutch (%)", lines: [{ key: "clutch_pct", label: "Clutch", color: p.boneDim }], yRange: [0, 100], digits: 0 },
        { title: "Steering torque (Nm)", lines: [{ key: "steering_torque_nm", label: "Torque", color: p.cmp }], digits: 1 },
      ],
    },
    {
      title: "Car dynamics",
      aside: "Positive to the right, like lateral g",
      charts: [
        {
          title: "Lateral g and yaw rate",
          lines: [
            { key: "g_lat", label: "g lat", color: p.boneDim },
            { key: "yaw_rate_rads", label: "Yaw rad/s", color: p.signal },
          ],
          digits: 2,
        },
        { title: "Lateral velocity (m/s)", lines: [{ key: "vel_lat_ms", label: "Lateral", color: p.cmp }], digits: 2 },
        { title: "Vertical g", lines: [{ key: "g_vert", label: "g vert", color: p.ref }], digits: 2 },
      ],
    },
    {
      title: "Tyres",
      charts: [
        {
          title: `Tread ${WHEEL_LABELS[treadWheel]}, left / centre / right (°C)`,
          lines: [
            { key: `tyre_temp_l_c_${treadWheel}`, label: "Left", color: p.ref },
            { key: `tyre_temp_c_c_${treadWheel}`, label: "Centre", color: p.signal },
            { key: `tyre_temp_r_c_${treadWheel}`, label: "Right", color: p.cmp },
            { key: `tyre_optimal_c_${treadWheel}`, label: "Optimal", color: p.mute },
          ],
          height: 120,
          digits: 1,
        },
        { title: "Tread centre (°C)", lines: perWheel("tyre_temp_c_c", p), height: 120, digits: 1 },
        { title: "Inner layer (°C)", lines: perWheel("tyre_inner_c", p), digits: 1 },
        { title: "Carcass (°C)", lines: perWheel("tyre_carcass_c", p), digits: 1 },
        { title: "Pressure (kPa)", lines: perWheel("tyre_pressure_kpa", p), digits: 1 },
        { title: "Wear (fraction left)", lines: perWheel("tyre_wear", p), digits: 4 },
        { title: "Load (N)", lines: perWheel("tyre_load_n", p), digits: 0 },
        { title: "Grip fraction", lines: perWheel("grip_fract", p), digits: 2 },
        { title: "Wheel speed (rad/s)", lines: perWheel("wheel_rot_rads", p), digits: 1 },
      ],
    },
    {
      title: "Brakes",
      charts: [
        { title: "Disc temperature (°C)", lines: perWheel("brake_temp_c", p), height: 120, digits: 0 },
        { title: "Brake pressure (fraction)", lines: perWheel("brake_pressure", p), digits: 2 },
        { title: "Rear brake bias (%)", lines: [{ key: "brake_bias_rear_pct", label: "Rear", color: p.signal }], digits: 2 },
      ],
    },
    {
      title: "Chassis and aero",
      charts: [
        {
          title: "Ride height front / rear (mm)",
          lines: [
            { key: "front_ride_height_mm", label: "Front", color: p.ref },
            { key: "rear_ride_height_mm", label: "Rear", color: p.cmp },
          ],
          digits: 1,
        },
        { title: "Ride height per wheel (mm)", lines: perWheel("ride_height_mm", p), digits: 1 },
        { title: "Suspension deflection (mm)", lines: perWheel("susp_deflection_mm", p), digits: 1 },
        {
          title: "Downforce and drag (N)",
          lines: [
            { key: "front_downforce_n", label: "Front", color: p.ref },
            { key: "rear_downforce_n", label: "Rear", color: p.cmp },
            { key: "drag_n", label: "Drag", color: p.mute },
          ],
          digits: 0,
        },
        {
          title: "Surface (0 dry, 1 wet, 2 grass, 3 dirt, 4 gravel, 5 kerb, 6 special)",
          lines: perWheel("surface", p),
          yRange: [0, 6],
          step: true,
          digits: 0,
        },
      ],
    },
    {
      title: "Engine, energy and aids",
      charts: [
        {
          title: "Water / oil temperature (°C)",
          lines: [
            { key: "water_temp_c", label: "Water", color: p.ref },
            { key: "oil_temp_c", label: "Oil", color: p.cmp },
          ],
          digits: 1,
        },
        { title: "Engine torque (Nm)", lines: [{ key: "engine_torque_nm", label: "Torque", color: p.signal }], digits: 0 },
        {
          title: "Fuel (L) and virtual energy (%)",
          lines: [
            { key: "fuel_l", label: "Fuel", color: p.signal },
            { key: "virtual_energy_pct", label: "Energy", color: p.gain },
          ],
          digits: 2,
        },
        {
          title: "Hybrid: battery (%), regen (kW)",
          lines: [
            { key: "battery_pct", label: "Battery", color: p.gain },
            { key: "regen_kw", label: "Regen", color: p.ref },
          ],
          digits: 1,
        },
        {
          title: "Aid settings",
          lines: [
            { key: "tc_level", label: "TC", color: p.signal },
            { key: "tc_slip", label: "Slip", color: p.cmp },
            { key: "tc_cut", label: "Cut", color: p.ref },
            { key: "abs_level", label: "ABS", color: p.gain },
            { key: "motor_map", label: "Map", color: p.best },
          ],
          step: true,
          digits: 0,
        },
        {
          title: "Anti-roll bars",
          lines: [
            { key: "arb_front", label: "Front", color: p.ref },
            { key: "arb_rear", label: "Rear", color: p.cmp },
          ],
          step: true,
          digits: 0,
        },
        {
          title: "Speed limiter / lap invalidated / track limit steps",
          lines: [
            { key: "speed_limiter", label: "Limiter", color: p.signal },
            { key: "lap_invalidated", label: "Invalid", color: p.loss },
            { key: "track_limits_steps", label: "TL steps", color: p.cmp },
          ],
          step: true,
          digits: 0,
        },
      ],
    },
  ];
}

function filled(values: (number | null)[]): number[] {
  const out = new Array<number>(values.length);
  let last = values.find((v) => v != null) ?? 0;
  values.forEach((v, i) => {
    if (v != null) last = v;
    out[i] = last;
  });
  return out;
}

const STATUS: Record<ChannelStatus, { label: string; tone: ChipTone; hint: string }> = {
  live: { label: "Live", tone: "ref", hint: "Varies over the session" },
  constant: { label: "Constant", tone: "default", hint: "Same value all session" },
  zero: { label: "Zero", tone: "warn", hint: "Always 0, LMU does not feed it for this car" },
  missing: { label: "Missing", tone: "default", hint: "Not in this file (older recorder)" },
};

function Inventory({ rows }: { rows: LabSession["inventory"] }) {
  const order: ChannelStatus[] = ["live", "constant", "zero", "missing"];
  const sorted = [...rows].sort((a, b) => order.indexOf(a.status) - order.indexOf(b.status));
  const fmt = (v: number | null) => (v == null ? "-" : Math.abs(v) >= 1000 ? v.toFixed(0) : String(Number(v.toFixed(3))));
  return (
    <div className="panel overflow-hidden">
      <div className="flex items-center justify-between border-b border-line px-4 py-2.5">
        <span className="label !text-bone-dim">Channel inventory</span>
        <span className="text-[12px] text-mute">Whole session</span>
      </div>
      <div className="max-h-[78vh] overflow-y-auto">
        <table className="w-full text-[12px]">
          <thead className="sticky top-0 bg-ink-900">
            <tr className="border-b border-line text-left">
              <th className="label px-4 py-2">Channel</th>
              <th className="label px-2 py-2">Status</th>
              <th className="label px-2 py-2 text-right">Min</th>
              <th className="label px-4 py-2 text-right">Max</th>
            </tr>
          </thead>
          <tbody>
            {sorted.map((r) => (
              <tr key={r.name} className="border-b border-line/60 last:border-b-0" title={STATUS[r.status].hint}>
                <td className="num px-4 py-1.5 text-bone">{r.name}</td>
                <td className="px-2 py-1.5">
                  <Chip tone={STATUS[r.status].tone}>{STATUS[r.status].label}</Chip>
                </td>
                <td className="num px-2 py-1.5 text-right text-bone-dim">{fmt(r.min)}</td>
                <td className="num px-4 py-1.5 text-right text-bone-dim">{fmt(r.max)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function WheelToggle({ value, onChange }: { value: Wheel; onChange: (w: Wheel) => void }) {
  return (
    <div className="flex gap-1" role="tablist" aria-label="Wheel for the tread chart">
      {WHEELS.map((w) => (
        <button
          key={w}
          role="tab"
          aria-selected={value === w}
          onClick={() => onChange(w)}
          className={`rounded border px-2 py-0.5 font-display text-[12px] font-semibold uppercase tracking-[0.1em] transition-colors ${
            value === w ? "border-signal text-signal" : "border-line text-bone-dim hover:text-bone"
          }`}
        >
          {WHEEL_LABELS[w]}
        </button>
      ))}
    </div>
  );
}

function LabView({ data, sessions, loading }: { data: LabSession; sessions: SessionListItem[]; loading: boolean }) {
  const palette = usePalette();
  const [, setParams] = useSearchParams();
  const map = useApi<TrackMap>(`/tracks/${data.session.track}/map`);
  const cursor = useMemo(() => createStore<number | null>(null), []);
  const s = data.trace.s;
  const length = s[s.length - 1] ?? 0;
  const [domain, setDomain] = useState<[number, number]>([0, length]);
  const [treadWheel, setTreadWheel] = useState<Wheel>("fl");

  useEffect(() => setDomain([s[0] ?? 0, length]), [s, length]);

  const status = useMemo(() => new Map(data.inventory.map((r) => [r.name, r.status])), [data.inventory]);
  const counts = useMemo(() => {
    const c: Record<ChannelStatus, number> = { live: 0, constant: 0, zero: 0, missing: 0 };
    data.inventory.forEach((r) => (c[r.status] += 1));
    return c;
  }, [data.inventory]);

  const visible = useMemo(
    () =>
      sections(palette, treadWheel)
        .map((section) => ({
          ...section,
          charts: section.charts
            .map((chart) => ({
              chart,
              series: chart.lines
                .filter((l) => data.trace.channels[l.key] && (status.get(l.key) ?? "live") !== "zero")
                .map((l): ChartSeries => ({ id: l.key, label: l.label, color: l.color, values: filled(data.trace.channels[l.key]) })),
            }))
            .filter(({ chart, series }) => series.length && chart.lines.some((l) => (status.get(l.key) ?? "live") === "live")),
        }))
        .filter((section) => section.charts.length),
    [palette, treadWheel, data, status],
  );

  const sessionOptions = sessions.map((x) => ({
    value: String(x.id),
    label: `${shortDate(x.started_at)} · ${x.track_name} · ${x.car_name}`,
  }));
  const reset = () => setDomain([s[0] ?? 0, length]);
  const zoomed = domain[0] > (s[0] ?? 0) || domain[1] < length;
  const common = { s, domain, cursor, corners: map.data?.corners ?? [], onZoom: setDomain, onReset: reset };
  const lastChart = visible.at(-1)?.charts.at(-1)?.chart;

  return (
    <div style={{ opacity: loading ? 0.6 : 1 }} className="transition-opacity">
      <PageTitle eyebrow={`Lab · raw schema v${data.schema_version} · test bench, not a product view`} title={data.session.track_name}>
        <div className="w-full max-w-[460px]">
          <div className="label mb-1.5">Session</div>
          <Select
            data={sessionOptions}
            value={String(data.session.id)}
            onChange={(v) => v && setParams({ session: v })}
            allowDeselect={false}
            searchable
            maxDropdownHeight={320}
            aria-label="Session"
          />
        </div>
      </PageTitle>

      <div className="mb-6 grid grid-cols-2 gap-3 md:grid-cols-4">
        <StatTile index={0} label="Live channels" value={counts.live} hint={`of ${data.inventory.length} extended`} accent={palette.ref} />
        <StatTile index={1} label="Always zero" value={counts.zero} hint="Not fed by LMU here" accent={palette.loss} />
        <StatTile index={2} label="Constant" value={counts.constant} hint="Setup values, no change" />
        <StatTile
          index={3}
          label="Frames"
          value={data.frames.toLocaleString("en-GB")}
          hint={`${data.session.car_name} · ${sessionType(data.session.session_type)}`}
        />
      </div>

      {data.schema_version < 2 && (
        <div className="mb-6">
          <ErrorBlock message="This session was recorded before raw schema v2. Only the base channels exist, pick a newer session." />
        </div>
      )}

      <div className="mb-4 flex flex-wrap gap-2" role="tablist" aria-label="Lap">
        {data.laps.map((l) => {
          const active = l.lap_number === data.lap_number;
          return (
            <button
              key={l.lap_number}
              role="tab"
              aria-selected={active}
              onClick={() => setParams({ session: String(data.session.id), lap: String(l.lap_number) })}
              className={`panel px-3 py-2 text-left transition-colors ${active ? "!border-signal" : "hover:border-line-strong"}`}
            >
              <span className="label block">
                Lap {l.lap_number}
                {l.lap_kind && l.lap_kind !== "flying" ? ` · ${l.lap_kind.replace("_", " ")}` : ""}
              </span>
              <span className={`num text-[14px] ${active ? "text-signal" : "text-bone"}`}>{lapTime(l.lap_time_ms)}</span>
            </button>
          );
        })}
      </div>

      <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,8fr)_minmax(0,4fr)]">
        <div className="panel min-w-0 overflow-hidden">
          <div className="flex items-center justify-between border-b border-line px-4 py-2.5">
            <span className="num text-[12px] text-bone-dim">
              Lap {data.lap_number} · {distance(domain[0])} to {distance(domain[1])}
            </span>
            <div className="flex items-center gap-4">
              <span className="hidden text-[12px] text-mute md:inline">Drag to zoom. Double click to reset.</span>
              <button
                onClick={reset}
                disabled={!zoomed}
                className="font-display text-[12px] font-semibold uppercase tracking-[0.1em] text-signal transition-opacity disabled:opacity-30"
              >
                Full lap
              </button>
            </div>
          </div>
          {visible.map((section, si) => (
            <div key={section.title}>
              <div className="flex items-center justify-between gap-4 border-b border-line bg-ink-850 px-4 py-2">
                <span className="font-display text-[14px] font-semibold uppercase tracking-[0.12em] text-bone">{section.title}</span>
                {section.title === "Tyres" ? (
                  <WheelToggle value={treadWheel} onChange={setTreadWheel} />
                ) : (
                  section.aside && <span className="text-[12px] text-mute">{section.aside}</span>
                )}
              </div>
              {section.charts.map(({ chart, series }, ci) => (
                <TraceChart
                  key={chart.title}
                  {...common}
                  title={chart.title}
                  series={series}
                  height={chart.height ?? 90}
                  yRange={chart.yRange ?? null}
                  curve={chart.step ? "stepAfter" : "linear"}
                  format={(v) => v.toFixed(chart.digits ?? 1)}
                  showCornerLabels={si === 0 && ci === 0}
                  showXAxis={chart === lastChart}
                />
              ))}
            </div>
          ))}
        </div>
        <div className="min-w-0 xl:sticky xl:top-[84px]">
          <Inventory rows={data.inventory} />
        </div>
      </div>
    </div>
  );
}

export default function LabPage() {
  const [params] = useSearchParams();
  const sessions = useApi<SessionListItem[]>("/sessions");
  const sessionId = Number(params.get("session")) || sessions.data?.[0]?.id;
  const lap = params.get("lap");
  const lab = useApi<LabSession>(sessionId ? `/lab/sessions/${sessionId}${lap ? `?lap=${lap}` : ""}` : null);

  if (sessions.error) return <ErrorBlock message={sessions.error} />;
  if (sessions.data && !sessions.data.length) {
    return (
      <>
        <PageTitle eyebrow="Lab" title="Raw channels" />
        <SectionTitle>No session recorded yet</SectionTitle>
      </>
    );
  }
  if (lab.error) return <ErrorBlock message={lab.error} />;
  if (!lab.data || !sessions.data) return <LoadingBlock height={520} />;
  return <LabView data={lab.data} sessions={sessions.data} loading={lab.loading} />;
}
