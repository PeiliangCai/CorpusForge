'use client';

import { useId, useState, type ReactNode } from 'react';
import { DialogSurface } from '@/components/DialogSurface';
import { CloseIcon } from '@/components/SidebarIcons';
import { useI18n } from './I18n';

export function DetailDisclosure({ title, children, className = '' }: {
  title: string;
  children: ReactNode | ((close: () => void) => ReactNode);
  className?: string;
}) {
  const [open, setOpen] = useState(false);
  const titleId = useId();
  const { labels } = useI18n();
  const close = () => setOpen(false);

  return <div className={`t2-detail-disclosure ${className}`}>
    <button type="button" className="t2-link" aria-haspopup="dialog" aria-expanded={open}
      onClick={event => { event.currentTarget.focus({ preventScroll: true }); setOpen(true); }}>{title}</button>
    <DialogSurface className="t2-detail-dialog" labelledBy={titleId} open={open} onClose={close}>
      <header className="t2-detail-heading"><h2 id={titleId}>{title}</h2>
        <button type="button" autoFocus className="t2-icon-button" aria-label={labels.close} onClick={close}><CloseIcon size={18} /></button>
      </header>
      <div className="t2-notes-content" tabIndex={0}>{open && (typeof children === 'function' ? children(close) : children)}</div>
    </DialogSurface>
  </div>;
}
