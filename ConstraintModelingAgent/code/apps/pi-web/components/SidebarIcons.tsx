import type { ReactNode } from 'react';

type IconProps = { size?: number; className?: string };

function SidebarIcon({ size = 13, className, children }: IconProps & { children: ReactNode }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7"
    strokeLinecap="round" strokeLinejoin="round" className={className} aria-hidden="true">{children}</svg>;
}

export function PlusIcon(props: IconProps) {
  return <SidebarIcon {...props}><path d="M12 5v14M5 12h14" /></SidebarIcon>;
}

export function RefreshIcon(props: IconProps) {
  return <SidebarIcon {...props}><path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8M3 3v5h5" /></SidebarIcon>;
}

export function CloseIcon(props: IconProps) {
  return <SidebarIcon {...props}><path d="M18 6 6 18M6 6l12 12" /></SidebarIcon>;
}

export function CheckIcon(props: IconProps) {
  return <SidebarIcon {...props}><path d="M20 6 9 17l-5-5" /></SidebarIcon>;
}

export function NavigationIcon({ expanded, ...props }: IconProps & { expanded: boolean }) {
  return <SidebarIcon {...props}><rect x="3" y="4" width="18" height="16" rx="2" /><path d={expanded ? 'M9 4v16m7-11-3 3 3 3' : 'M9 4v16m4-11 3 3-3 3'} /></SidebarIcon>;
}

export function ThemeIcon(props: IconProps) {
  return <SidebarIcon {...props}><path d="M20.8 13.2A9 9 0 0 1 10.8 3.1 9 9 0 1 0 20.8 13.2Z" /></SidebarIcon>;
}

export function DocumentIcon(props: IconProps) {
  return <SidebarIcon {...props}><path d="M6 3h8l4 4v14H6zM14 3v5h4M9 12h6m-6 4h6" /></SidebarIcon>;
}

export function MessageIcon(props: IconProps) {
  return <SidebarIcon {...props}><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" /></SidebarIcon>;
}
