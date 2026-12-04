import { MantineProvider } from "@mantine/core";
import { createContext, type CSSProperties, type ReactNode, useContext, useLayoutEffect, useMemo, useState } from "react";
import { applyMode, cssVariablesResolver, heat, type Mode, mantineTheme, modes, nivoThemeFor, type Palette, palettes, tierColors } from "../theme";

const STORAGE_KEY = "pitwall-theme";

type ModeState = { mode: Mode; setMode: (mode: Mode) => void };

const ModeContext = createContext<ModeState>({ mode: "dark", setMode: () => {} });

function storedMode(): Mode {
  try {
    const stored = localStorage.getItem(STORAGE_KEY);
    return modes.find((m) => m === stored) ?? "dark";
  } catch {
    return "dark";
  }
}

export function ThemeRoot({ children }: { children: ReactNode }) {
  const [mode, setMode] = useState<Mode>(storedMode);

  useLayoutEffect(() => {
    applyMode(mode);
    try {
      localStorage.setItem(STORAGE_KEY, mode);
    } catch {
      /* storage can be blocked, the choice then lasts for the visit only */
    }
  }, [mode]);

  const value = useMemo(() => ({ mode, setMode }), [mode]);

  return (
    <ModeContext value={value}>
      <MantineProvider theme={mantineTheme} cssVariablesResolver={cssVariablesResolver} forceColorScheme={mode === "light" ? "light" : "dark"}>
        {children}
      </MantineProvider>
    </ModeContext>
  );
}

export const useMode = () => useContext(ModeContext);

export function usePalette(): Palette {
  return palettes[useMode().mode];
}

export function useNivoTheme() {
  const palette = usePalette();
  return useMemo(() => nivoThemeFor(palette), [palette]);
}

export function useHeat() {
  return heat[useMode().mode];
}

export function useTierColors() {
  return tierColors[useMode().mode];
}

export function useNeon() {
  const neon = useMode().mode === "cyber";
  return useMemo(
    () => ({
      text: (color?: string): CSSProperties =>
        neon && color ? { color, textShadow: `0 0 5px ${color}55` } : { color },
      shape: (color: string): CSSProperties | undefined =>
        neon ? { filter: `drop-shadow(0 0 3px ${color}66)` } : undefined,
      box: (color: string): CSSProperties | undefined =>
        neon ? { boxShadow: `0 0 6px ${color}66` } : undefined,
    }),
    [neon],
  );
}
