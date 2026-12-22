// Light/dark theme: follows the computer's setting until the person picks one.
export type Theme = "light" | "dark";
const KEY = "magicalsip.theme";

function stored(): Theme | null {
  try {
    const v = localStorage.getItem(KEY);
    return v === "light" || v === "dark" ? v : null;
  } catch { return null; }
}

export function currentTheme(): Theme {
  return stored() ?? (window.matchMedia?.("(prefers-color-scheme: light)").matches ? "light" : "dark");
}

export function applyTheme(t: Theme = currentTheme()) {
  document.documentElement.dataset.theme = t;
}

export function setTheme(t: Theme) {
  try { localStorage.setItem(KEY, t); } catch { /* private mode: the choice lasts until reload */ }
  applyTheme(t);
}
