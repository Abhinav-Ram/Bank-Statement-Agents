// Theme-aware chart colours. Recharts writes colours as SVG attributes (no CSS var()), so the
// values are picked in JS and re-picked when the theme toggles.
// Slots: validated reference palette (dataviz skill), checked against both surfaces.
import { useEffect, useState } from "react";

export function useTheme(): "light" | "dark" {
  const get = (): "light" | "dark" =>
    document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
  const [t, setT] = useState(get);
  useEffect(() => {
    const mo = new MutationObserver(() => setT(get()));
    mo.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => mo.disconnect();
  }, []);
  return t;
}

export const CHART = {
  light: { s1: "#2a78d6", s2: "#eb6834", grid: "#e4e3df", axis: "#52514e", surface: "#ffffff" },
  dark: { s1: "#3987e5", s2: "#d95926", grid: "#3a3a38", axis: "#c3c2b7", surface: "#1d232a" },
};
