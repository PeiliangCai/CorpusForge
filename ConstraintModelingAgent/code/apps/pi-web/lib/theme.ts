export const THEME_OPTIONS = ['auto', 'light', 'dark'] as const;

export type ThemePreference = (typeof THEME_OPTIONS)[number];
export type ResolvedTheme = Exclude<ThemePreference, 'auto'>;

export function isThemePreference(value: unknown): value is ThemePreference {
  return THEME_OPTIONS.some(option => option === value);
}

export function isDarkTheme(theme: ResolvedTheme): boolean {
  return theme === 'dark';
}

// Match Pi Web's setting before React starts so the initial paint uses the selected palette.
export const THEME_INIT_SCRIPT = `(function(){var t="auto";try{var s=localStorage.getItem("pi-theme");if(s==="light"||s==="dark")t=s}catch(e){}if(t==="auto")t=window.matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light";var r=document.documentElement;r.dataset.theme=t;r.classList.toggle("dark",t==="dark")})();`;
