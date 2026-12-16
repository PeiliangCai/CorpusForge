const MOBILE_MAX_WIDTH = 640;
const SPLIT_PANEL_MIN_WIDTH = 960;

export const SIDEBAR_MIN_WIDTH = 180;
export const SIDEBAR_MAX_WIDTH = 480;

const COMPACT_WORKSPACE_MIN_WIDTH = 320;
const DESKTOP_WORKSPACE_MIN_WIDTH = 420;

export function clampPanelWidth(width: number, minWidth: number, maxWidth: number): number {
  const finiteWidth = Number.isFinite(width) ? width : minWidth;
  const effectiveMax = Math.max(minWidth, maxWidth);
  return Math.round(Math.max(minWidth, Math.min(effectiveMax, finiteWidth)));
}

export function getSidebarMaxWidth(viewportWidth: number): number {
  if (viewportWidth <= MOBILE_MAX_WIDTH) return SIDEBAR_MAX_WIDTH;

  const workspaceWidth = viewportWidth < SPLIT_PANEL_MIN_WIDTH ? COMPACT_WORKSPACE_MIN_WIDTH : DESKTOP_WORKSPACE_MIN_WIDTH;
  return Math.min(SIDEBAR_MAX_WIDTH, viewportWidth - workspaceWidth);
}
