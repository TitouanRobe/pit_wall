import { motion } from "framer-motion";
import { useMode } from "../lib/mode";
import { type Mode, modes } from "../theme";

const LABELS: Record<Mode, string> = { dark: "Dark", light: "Light", cyber: "Cyberpunk" };

function Icon({ mode }: { mode: Mode }) {
  const common = {
    width: 15,
    height: 15,
    viewBox: "0 0 24 24",
    fill: "none",
    stroke: "currentColor",
    strokeWidth: 1.8,
    strokeLinecap: "round" as const,
    strokeLinejoin: "round" as const,
    "aria-hidden": true,
  };
  if (mode === "dark") {
    return (
      <svg {...common}>
        <path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z" />
      </svg>
    );
  }
  if (mode === "light") {
    return (
      <svg {...common}>
        <circle cx="12" cy="12" r="4" />
        <path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" />
      </svg>
    );
  }
  return (
    <svg {...common}>
      <path d="M13 2 4 14h7l-1 8 9-12h-7z" />
    </svg>
  );
}

export function ThemeToggle() {
  const { mode, setMode } = useMode();
  return (
    <div role="radiogroup" aria-label="Theme" className="ml-auto flex shrink-0 rounded-md border border-line p-0.5">
      {modes.map((m) => {
        const active = m === mode;
        return (
          <button
            key={m}
            type="button"
            role="radio"
            aria-checked={active}
            aria-label={`${LABELS[m]} mode`}
            title={`${LABELS[m]} mode`}
            onClick={() => setMode(m)}
            className={`relative flex h-8 w-8 items-center justify-center rounded-[4px] transition-colors ${
              active ? "text-signal" : "text-mute hover:text-bone"
            }`}
          >
            {active && (
              <motion.span
                layoutId="theme-pill"
                className="absolute inset-0 rounded-[4px] bg-ink-800"
                transition={{ duration: 0.16 }}
              />
            )}
            <span className="relative">
              <Icon mode={m} />
            </span>
          </button>
        );
      })}
    </div>
  );
}
