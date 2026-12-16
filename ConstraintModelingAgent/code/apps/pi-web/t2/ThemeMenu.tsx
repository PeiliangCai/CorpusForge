'use client';

import { useState, type KeyboardEvent } from 'react';
import { DialogSurface } from '@/components/DialogSurface';
import { CheckIcon, ThemeIcon } from '@/components/SidebarIcons';
import { useTheme } from '@/hooks/useTheme';
import { THEME_OPTIONS, type ThemePreference } from '@/lib/theme';
import { useI18n } from './I18n';

export function moveMenuFocus(event: KeyboardEvent<HTMLDialogElement>, selector: string) {
  const { key } = event;
  if (key !== 'ArrowUp' && key !== 'ArrowDown' && key !== 'Home' && key !== 'End') return;
  event.preventDefault();
  const items = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>(selector));
  if (!items.length) return;
  const index = items.findIndex(item => item === document.activeElement);
  const next = key === 'Home' ? 0 : key === 'End' ? items.length - 1
    : (index + (key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
  items[next]?.focus();
}

export function ThemeMenu() {
  const { labels } = useI18n();
  const { preference, setThemePreference } = useTheme();
  const [open, setOpen] = useState(false);
  const close = () => setOpen(false);

  function select(value: ThemePreference, origin: { x: number; y: number }) {
    setThemePreference(value, origin);
    close();
  }

  return <>
    <button type="button" aria-label={labels.theme} title={labels.theme} aria-haspopup="dialog" aria-expanded={open} aria-controls="t2-theme-menu"
      onClick={event => { event.currentTarget.focus({ preventScroll: true }); setOpen(true); }}><ThemeIcon size={16} /></button>
    <DialogSurface className="t2-theme-menu" label={labels.theme} surfaceId="t2-theme-menu" open={open} onClose={close}
      onKeyDown={event => moveMenuFocus(event, '[role="menuitemradio"]')}>
      <div role="menu" aria-label={labels.theme}>
        {THEME_OPTIONS.map(value => <button type="button" role="menuitemradio" key={value} autoFocus={value === preference}
          aria-checked={value === preference} onClick={event => select(value, { x: event.clientX, y: event.clientY })}>
          <span className="t2-theme-check">{value === preference && <CheckIcon size={14} />}</span>
          {labels[value]}
        </button>)}
      </div>
    </DialogSurface>
  </>;
}
