'use client';

import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { CloseIcon, DocumentIcon } from './SidebarIcons';

export function TabBar<Id extends string>({ tabs, activeTabId, label, closeLabel, onSelectTab, onCloseTab, onReorderTab }: {
  tabs: readonly { id: Id; label: string }[];
  activeTabId: Id | null;
  label: string;
  closeLabel: string;
  onSelectTab: (id: Id) => void;
  onCloseTab: (id: Id) => void;
  onReorderTab: (source: Id, target: Id, after: boolean) => void;
}) {
  const listRef = useRef<HTMLDivElement>(null);
  const draggedId = useRef<Id | null>(null);
  const [dropTarget, setDropTarget] = useState<{ id: Id; after: boolean } | null>(null);

  // The Pi Web tab strip scrolls sideways with the wheel and keeps the active tab in view.
  useEffect(() => {
    const list = listRef.current;
    if (!list) return;
    const onWheel = (event: WheelEvent) => {
      if (event.ctrlKey || Math.abs(event.deltaY) <= Math.abs(event.deltaX) || list.scrollWidth <= list.clientWidth) return;
      event.preventDefault();
      const step = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? list.clientWidth : 1;
      list.scrollLeft += event.deltaY * step;
    };
    list.addEventListener('wheel', onWheel, { passive: false });
    return () => list.removeEventListener('wheel', onWheel);
  }, []);

  useEffect(() => {
    const list = listRef.current;
    const tab = list?.querySelector<HTMLElement>('.t2-tab[data-active="true"]');
    if (!list || !tab) return;
    const strip = list.getBoundingClientRect();
    const { left, right } = tab.getBoundingClientRect();
    if (left < strip.left) list.scrollLeft -= strip.left - left;
    else if (right > strip.right) list.scrollLeft += right - strip.right;
  }, [activeTabId, tabs.length]);

  function moveFocus(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    const { key } = event;
    if (key === 'Delete') {
      event.preventDefault();
      onCloseTab(tabs[index].id);
      return;
    }
    if (key !== 'ArrowLeft' && key !== 'ArrowRight' && key !== 'Home' && key !== 'End') return;
    event.preventDefault();
    const nextIndex = key === 'Home' ? 0 : key === 'End' ? tabs.length - 1
      : (index + (key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length;
    onSelectTab(tabs[nextIndex].id);
    listRef.current?.querySelectorAll<HTMLButtonElement>('[role="tab"]')[nextIndex]?.focus({ preventScroll: true });
  }

  return <div ref={listRef} role="tablist" aria-label={label} className="tabbar-scroll">
    {tabs.map(({ id, label: tabLabel }, index) => <div key={id} className="t2-tab" data-active={id === activeTabId}
      data-drop={dropTarget?.id === id ? dropTarget.after ? 'after' : 'before' : undefined}
      draggable onDragStart={event => {
        draggedId.current = id;
        event.dataTransfer.effectAllowed = 'move';
        event.dataTransfer.setData('text/plain', id);
      }} onDragOver={event => {
        if (!draggedId.current || draggedId.current === id) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = 'move';
        const rect = event.currentTarget.getBoundingClientRect();
        const after = event.clientX >= rect.left + rect.width / 2;
        setDropTarget(current => current?.id === id && current.after === after ? current : { id, after });
      }} onDrop={event => {
        if (!draggedId.current || draggedId.current === id) return;
        event.preventDefault();
        const rect = event.currentTarget.getBoundingClientRect();
        onReorderTab(draggedId.current, id, event.clientX >= rect.left + rect.width / 2);
        draggedId.current = null;
        setDropTarget(null);
      }} onDragLeave={event => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDropTarget(current => current?.id === id ? null : current);
      }} onDragEnd={() => { draggedId.current = null; setDropTarget(null); }} onMouseDown={event => {
        if (event.button === 1) event.preventDefault();
      }} onAuxClick={event => {
        if (event.button !== 1) return;
        event.preventDefault();
        onCloseTab(id);
      }}>
      <button type="button" role="tab" id={`t2-tab-${id}`} tabIndex={id === activeTabId ? 0 : -1}
        aria-selected={id === activeTabId} aria-controls={`t2-panel-${id}`} onClick={() => onSelectTab(id)} onKeyDown={event => moveFocus(event, index)}>
        <DocumentIcon size={13} /><span>{tabLabel}</span>
      </button>
      <button type="button" className="t2-tab-close" draggable={false} onDragStart={event => event.stopPropagation()}
        aria-label={`${closeLabel} ${tabLabel}`} title={`${closeLabel} ${tabLabel}`} tabIndex={id === activeTabId ? 0 : -1}
        onClick={() => onCloseTab(id)}><CloseIcon size={12} /></button>
    </div>)}
  </div>;
}
