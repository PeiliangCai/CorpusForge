'use client';

import { useEffect, useRef, type KeyboardEventHandler, type ReactNode } from 'react';

export function DialogSurface({ open, label, labelledBy, surfaceId, className, onClose, onKeyDown, children }: {
  open: boolean;
  label?: string;
  labelledBy?: string;
  surfaceId?: string;
  className: string;
  onClose: () => void;
  onKeyDown?: KeyboardEventHandler<HTMLDialogElement>;
  children: ReactNode;
}) {
  const panel = useRef<HTMLDialogElement>(null);
  const opener = useRef<HTMLElement | null>(null);

  useEffect(() => {
    const dialog = panel.current;
    if (open && dialog && !dialog.open) {
      opener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      dialog.showModal();
    } else if (!open && dialog?.open) {
      dialog.close();
    }
  }, [open]);

  return <dialog ref={panel} id={surfaceId} className={className} aria-labelledby={labelledBy} aria-label={label}
    onClose={() => {
      onClose();
      if (opener.current?.isConnected && opener.current.getClientRects().length) opener.current.focus({ preventScroll: true });
    }} onKeyDown={event => {
      if (event.key === 'Escape') {
        event.stopPropagation();
        if (event.nativeEvent.isComposing || event.keyCode === 229) event.preventDefault();
      }
      onKeyDown?.(event);
    }} onClick={event => {
      if (event.target !== event.currentTarget) return;
      const { left, right, top, bottom } = event.currentTarget.getBoundingClientRect();
      if (event.clientX < left || event.clientX > right || event.clientY < top || event.clientY > bottom) onClose();
    }}>{children}</dialog>;
}
