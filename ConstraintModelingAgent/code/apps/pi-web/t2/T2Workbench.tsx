'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { DialogSurface } from '@/components/DialogSurface';
import { MessageIcon, NavigationIcon, PlusIcon, RefreshIcon } from '@/components/SidebarIcons';
import { TabBar } from '@/components/TabBar';
import { useIsMobile } from '@/hooks/useIsMobile';
import { useResizablePanel } from '@/hooks/useResizablePanel';
import { useViewportHeight } from '@/hooks/useViewportHeight';
import { getSidebarMaxWidth, SIDEBAR_MAX_WIDTH, SIDEBAR_MIN_WIDTH } from '@/lib/panel-layout';
import { movePanelTab } from '@/lib/panel-tab-order';
import { DetailDisclosure } from './DetailDisclosure';
import { GlobalToasts, type GlobalToastNotice } from './GlobalToasts';
import { languages, useI18n } from './I18n';
import { TaskCreation } from './TaskCreation';
import { ThemeMenu, moveMenuFocus } from './ThemeMenu';
import ModelingPanels, { type ModelingTab, type TaskDetail } from './modeling/ModelingPanels';
import { request, taskPath } from './modeling/client';

const MODELING_TABS = ['requirements', 'evidence', 'handoff', 'feedback', 'history'] as const satisfies readonly ModelingTab[];
const FIRST_TAB = MODELING_TABS[0];
const GLOBAL_TABS = ['createTask', 'allTasks'] as const;
const TABS = [...GLOBAL_TABS, ...MODELING_TABS];
const TASKS_PATH = '/api/tasks';
const DEFAULT_TITLE = '读片图文对数据增广';

type WorkspaceTab = (typeof TABS)[number];
type TaskSummary = TaskDetail['task'];
type NoticeKind = 'success' | 'error' | 'busy';
type TaskSelection = { mode: 'existing'; id: string } | { mode: 'real' | 'fixture' };

function isModelingTab(tab: WorkspaceTab | null): tab is ModelingTab {
  return tab !== null && MODELING_TABS.some(value => value === tab);
}

function readTask(taskId: string, revision?: number) {
  return request<TaskDetail>(taskPath(taskId, revision ? `?revision=${revision}` : ''));
}

function noticeText(prefix: string, error: unknown) {
  return error instanceof Error && error.message ? `${prefix} · ${error.message}` : prefix;
}

function initialLocation() {
  const params = new URLSearchParams(window.location.search);
  const taskId = params.get('task');
  const revision = Number(params.get('revision'));
  const tab = TABS.find(value => value === params.get('tab')) ?? (taskId ? FIRST_TAB : 'createTask');
  return { taskId, revision: Number.isSafeInteger(revision) && revision > 0 ? revision : undefined, tab };
}

export function T2Workbench() {
  const { locale, labels, setLocale } = useI18n();
  const mobile = useIsMobile();
  useViewportHeight();
  const [desktopNavigationOpen, setDesktopNavigationOpen] = useState(true);
  const [mobileNavigationOpen, setMobileNavigationOpen] = useState(false);
  const [tasks, setTasks] = useState<TaskSummary[]>([]);
  const [task, setTask] = useState<TaskDetail | null>(null);
  const [tab, setTab] = useState<WorkspaceTab | null>('createTask');
  const [openTabs, setOpenTabs] = useState<WorkspaceTab[]>(['createTask']);
  const [tabMenuOpen, setTabMenuOpen] = useState(false);
  const [newTaskName, setNewTaskName] = useState('');
  const [newRequestText, setNewRequestText] = useState('');
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<unknown>(null);
  const [selecting, setSelecting] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [actionNotice, setActionNotice] = useState<GlobalToastNotice | null>(null);
  const [refreshNotice, setRefreshNotice] = useState<GlobalToastNotice | null>(null);
  const taskRef = useRef<TaskDetail | null>(null);
  const beforeTaskSwitch = useRef<(() => Promise<unknown>) | null>(null);
  const operationPending = useRef(false);
  const listVersion = useRef(0);
  const lastModelingTab = useRef<ModelingTab>(FIRST_TAB);
  const contentRef = useRef<HTMLDivElement>(null);
  const expandNavRef = useRef<HTMLButtonElement>(null);
  const collapseNavRef = useRef<HTMLButtonElement>(null);
  const viewToggleRef = useRef<HTMLButtonElement>(null);
  const moveNavFocus = useRef(false);
  const focusTab = useRef(false);
  const sidebarWidth = useRef(224);
  const sidebarMax = useCallback(() => getSidebarMaxWidth(window.innerWidth), []);
  const sidebar = useResizablePanel({ ariaLabel: labels.resizeNav, cssVariable: '--t2-sidebar-width', defaultWidth: 224,
    getMaxWidth: sidebarMax, growthDirection: 'right', minWidth: SIDEBAR_MIN_WIDTH, maxWidth: SIDEBAR_MAX_WIDTH,
    storageKey: 't2:pi-web:sidebar-width', widthRef: sidebarWidth, persistClamp: false });

  const notify = useCallback((message: string, kind: NoticeKind = 'success') => {
    setActionNotice({ text: message, failed: kind === 'error', busy: kind === 'busy' });
  }, []);

  const displayTask = useCallback((value: TaskDetail) => {
    taskRef.current = value;
    setTask(value);
    setTasks(current => {
      const previous = current.find(item => item.id === value.task.id);
      if (!previous) return [value.task, ...current];
      if (previous.revision > value.task.revision) return current;
      return current.map(item => item.id === value.task.id ? value.task : item);
    });
  }, []);

  const refreshTaskList = useCallback(async () => {
    const version = ++listVersion.current;
    const next = await request<TaskSummary[]>(TASKS_PATH);
    if (listVersion.current !== version) return;
    setTasks(current => {
      const known = new Map(current.map(item => [item.id, item]));
      return next.map(item => {
        const previous = known.get(item.id);
        return previous && previous.revision > item.revision ? previous : item;
      });
    });
  }, []);

  const selectTab = useCallback((next: WorkspaceTab) => {
    if (isModelingTab(next)) lastModelingTab.current = next;
    setOpenTabs(current => current.includes(next) ? current : [...current, next]);
    setTab(next);
  }, []);

  const showTaskTabs = useCallback((next: WorkspaceTab) => {
    setOpenTabs(current => [...new Set([...current.filter(id => !isModelingTab(id)), ...MODELING_TABS, next])]);
    selectTab(next);
  }, [selectTab]);

  useEffect(() => {
    let active = true;
    const { taskId, revision, tab: initialTab } = initialLocation();
    async function load() {
      try {
        await refreshTaskList();
        if (!active) return;
        if (taskId) {
          const selected = await readTask(taskId, revision);
          if (!active) return;
          displayTask(selected);
          showTaskTabs(initialTab);
        } else if (!isModelingTab(initialTab)) {
          selectTab(initialTab);
        }
      } catch (error) {
        if (active) setLoadError(error ?? true);
      } finally {
        if (active) setLoading(false);
      }
    }
    void load();
    return () => { active = false; };
  }, [displayTask, refreshTaskList, selectTab, showTaskTabs]);

  useEffect(() => {
    if (loading) return;
    const url = new URL(window.location.href);
    if (task) {
      url.searchParams.set('task', task.task.id);
      if (task.readOnly) url.searchParams.set('revision', String(task.revision));
      else url.searchParams.delete('revision');
    } else {
      url.searchParams.delete('task');
      url.searchParams.delete('revision');
    }
    if (tab && (task || tab !== 'createTask')) url.searchParams.set('tab', tab);
    else url.searchParams.delete('tab');
    if (url.href !== window.location.href) window.history.replaceState(window.history.state, '', url);
  }, [loading, tab, task]);

  useEffect(() => { contentRef.current?.scrollTo(0, 0); }, [tab, task?.task.id]);

  useEffect(() => {
    if (!mobile) setMobileNavigationOpen(false);
  }, [mobile]);

  useEffect(() => {
    if (!moveNavFocus.current) return;
    moveNavFocus.current = false;
    (desktopNavigationOpen ? collapseNavRef : expandNavRef).current?.focus({ preventScroll: true });
  }, [desktopNavigationOpen]);

  useEffect(() => {
    if (!focusTab.current) return;
    focusTab.current = false;
    (tab ? document.getElementById(`t2-tab-${tab}`) : viewToggleRef.current)?.focus({ preventScroll: true });
  }, [openTabs, tab]);

  function closeTab(id: WorkspaceTab) {
    const remaining = openTabs.filter(value => value !== id);
    const next = id === tab ? remaining[Math.min(openTabs.indexOf(id), remaining.length - 1)] ?? null : tab;
    if (isModelingTab(next)) lastModelingTab.current = next;
    focusTab.current = true;
    setOpenTabs(remaining);
    setTab(next);
  }

  function toggleNavigation(open: boolean) {
    if (mobile) {
      setMobileNavigationOpen(open);
    } else {
      moveNavFocus.current = true;
      setDesktopNavigationOpen(open);
    }
  }

  function openFromNavigation(next: WorkspaceTab) {
    selectTab(next);
    if (mobile) setMobileNavigationOpen(false);
  }

  const onTaskChange = useCallback((value: TaskDetail) => {
    const current = taskRef.current;
    if (current?.task.id !== value.task.id || current.task.revision > value.task.revision) return;
    displayTask(value);
  }, [displayTask]);

  async function refresh() {
    if (loading || operationPending.current) return;
    operationPending.current = true;
    setRefreshing(true);
    setRefreshNotice(null);
    const current = taskRef.current;
    try {
      const [, fresh] = await Promise.all([refreshTaskList(), current && readTask(current.task.id, current.readOnly ? current.revision : undefined)]);
      // A save or a history selection made during this read is already newer in the UI.
      if (fresh && taskRef.current === current) displayTask(fresh);
      setLoadError(null);
      setRefreshNotice({ text: labels.refreshed });
    } catch (error) {
      setRefreshNotice({ text: noticeText(labels.refreshFailed, error), failed: true });
    } finally {
      operationPending.current = false;
      setRefreshing(false);
    }
  }

  async function switchTask(selection: TaskSelection) {
    if (loading || operationPending.current) return;
    const { mode } = selection;
    const current = taskRef.current;
    if (mode === 'existing' && current?.task.id === selection.id && !current.readOnly) {
      openFromNavigation(lastModelingTab.current);
      return;
    }
    operationPending.current = true;
    setSelecting(true);
    if (mode !== 'existing') notify(labels.creating, 'busy');
    try {
      await beforeTaskSwitch.current?.();
      let selected: TaskDetail;
      if (mode === 'existing') {
        selected = await readTask(selection.id);
      } else if (mode === 'fixture') {
        selected = await request<TaskDetail>(`${TASKS_PATH}/example`, { method: 'POST' });
      } else {
        selected = await request<TaskDetail>(TASKS_PATH, {
          method: 'POST', json: { taskType: newTaskName.trim() || DEFAULT_TITLE, mode: 'real', requestText: newRequestText },
        });
        setNewTaskName('');
        setNewRequestText('');
      }
      displayTask(selected);
      showTaskTabs(FIRST_TAB);
      if (mobile) setMobileNavigationOpen(false);
      if (mode !== 'existing') notify(mode === 'fixture' ? labels.exampleLoaded : labels.created);
      else setActionNotice(null);
    } catch (error) {
      notify(noticeText(mode === 'existing' ? labels.openFailed : labels.createFailed, error), 'error');
    } finally {
      operationPending.current = false;
      setSelecting(false);
    }
  }

  const blocked = loading || selecting || refreshing;
  const taskTitle = (value: TaskSummary) => value.task_type === DEFAULT_TITLE ? labels.taskTitle : value.task_type;
  const modelingTab = isModelingTab(tab) ? tab : lastModelingTab.current;
  const workspaceTitle = isModelingTab(tab) && task ? taskTitle(task.task) : tab ? labels[tab] : labels.title;
  const navigationOpen = mobile ? mobileNavigationOpen : desktopNavigationOpen;
  const availableTabs = task ? TABS : GLOBAL_TABS;
  const closedTabs = availableTabs.filter(value => !openTabs.includes(value));
  const closeTabMenu = () => setTabMenuOpen(false);

  function taskRows() {
    if (!tasks.length) return <p className="t2-sidebar-empty">{loading ? labels.loading : labels.noTasks}</p>;
    return tasks.map(value => <button type="button" key={value.id} className="t2-task-row" disabled={blocked}
      aria-current={task?.task.id === value.id ? 'true' : undefined} onClick={() => void switchTask({ mode: 'existing', id: value.id })}>
      <strong title={taskTitle(value)}>{taskTitle(value)}</strong>
      <small>{labels[value.mode]} · {labels.revision} {value.revision} · #{value.id.slice(0, 8)}</small>
    </button>);
  }

  const rail = <nav className="t2-nav-rail" aria-label={labels.taskHistory}>
    <button type="button" ref={expandNavRef} className="t2-nav-toggle" aria-label={labels.expandNav} title={labels.expandNav}
      aria-controls="t2-task-navigation" aria-expanded={navigationOpen} onClick={event => { event.currentTarget.focus({ preventScroll: true }); toggleNavigation(true); }}>
      <NavigationIcon size={18} expanded={false} /><span aria-hidden="true">{labels.taskRail}</span>
    </button>
  </nav>;

  const sidebarContent = <>
    <div className="t2-sidebar-heading"><strong>{labels.tasks}</strong><span>{tasks.length}</span>
      <button type="button" ref={collapseNavRef} autoFocus={mobile} className="t2-nav-toggle t2-sidebar-collapse"
        aria-label={labels.collapseNav} title={labels.collapseNav} aria-controls="t2-task-navigation" aria-expanded={true}
        onClick={() => toggleNavigation(false)}><NavigationIcon size={18} expanded /></button>
    </div>
    <div className="t2-sidebar-actions">
      <button type="button" className="t2-new-task" onClick={() => openFromNavigation('createTask')}><PlusIcon size={16} />{labels.createTask}</button>
    </div>
    <div className="t2-task-list-region" aria-busy={loading || refreshing}>
      <nav className="t2-task-list" aria-label={labels.taskHistory}>{taskRows()}</nav>
      {refreshing && <div className="t2-refresh-overlay" aria-hidden="true" />}
    </div>
    <div className="t2-sidebar-bottom">
      <button type="button" className="t2-history-entry" onClick={() => openFromNavigation('allTasks')}><MessageIcon size={15} />{labels.allTasks}</button>
      <DetailDisclosure title={labels.about}><p>{labels.aboutText}</p><p>Pi Web 0.15.0 · CorpusForge T2</p></DetailDisclosure>
    </div>
  </>;

  return <div className="t2-workbench" ref={sidebar.panelRef}>
    <header className="t2-topbar"><div className="t2-brand"><span>T2</span><strong>{labels.title}</strong></div>
      <div className="t2-top-actions">
        <select aria-label={labels.language} value={locale} onChange={event => setLocale(event.target.value as typeof locale)}>
          {languages.map(language => <option value={language.id} key={language.id}>{language.label}</option>)}
        </select>
        <button type="button" onClick={() => void refresh()} disabled={blocked} aria-busy={refreshing}
          aria-label={refreshing ? labels.refreshing : labels.refresh} title={refreshing ? labels.refreshing : labels.refresh}><RefreshIcon size={16} /></button>
        <ThemeMenu />
      </div>
    </header>
    <span className="t2-sr-only" role="status">{refreshing ? labels.refreshing : ''}</span>
    <GlobalToasts dismissLabel={labels.close} items={[
      ...(refreshNotice ? [{ id: 'refresh', notice: refreshNotice, onDismiss: () => setRefreshNotice(null),
        action: refreshNotice.failed ? <button type="button" className="t2-button" onClick={() => void refresh()}>{labels.retry}</button> : undefined }] : []),
      ...(actionNotice ? [{ id: 'action', notice: actionNotice, onDismiss: () => setActionNotice(null) }] : []),
    ]} />
    <div className="t2-body">
      <div className="t2-navigation" data-expanded={navigationOpen}>
        {mobile ? <>{rail}<DialogSurface open={mobileNavigationOpen} className="t2-sidebar t2-sidebar-drawer" label={labels.taskHistory}
          surfaceId="t2-task-navigation" onClose={() => setMobileNavigationOpen(false)}>{sidebarContent}</DialogSurface></>
          : desktopNavigationOpen ? <aside className="t2-sidebar" id="t2-task-navigation" aria-label={labels.tasks}>{sidebarContent}</aside>
            : <div id="t2-task-navigation">{rail}</div>}
      </div>
      {!mobile && desktopNavigationOpen && <div className="t2-resize" {...sidebar.separatorProps} />}
      <main className="t2-main">
        <div className="t2-workspace-bar"><span title={workspaceTitle}>{workspaceTitle}</span>
          {!!closedTabs.length && <button type="button" className="t2-view-toggle" ref={viewToggleRef} aria-haspopup="dialog" aria-expanded={tabMenuOpen}
            aria-controls="t2-view-menu" onClick={event => { event.currentTarget.focus({ preventScroll: true }); setTabMenuOpen(true); }}><PlusIcon size={14} />{labels.openTab}</button>}
          <DialogSurface open={tabMenuOpen} label={labels.openTab} surfaceId="t2-view-menu" className="t2-view-menu" onClose={closeTabMenu}
            onKeyDown={event => moveMenuFocus(event, '[role="menuitem"]')}>
            <div role="menu" aria-label={labels.closedTabs}>
              {closedTabs.map(value => <button type="button" key={value} role="menuitem"
                onClick={() => { focusTab.current = closedTabs.length === 1; closeTabMenu(); selectTab(value); }}>{labels[value]}</button>)}
            </div>
          </DialogSurface>
        </div>
        <TabBar tabs={openTabs.map(id => ({ id, label: labels[id] }))} activeTabId={tab} label={labels.workspaceTabs} closeLabel={labels.close}
          onSelectTab={selectTab} onCloseTab={closeTab} onReorderTab={(from, to, after) => setOpenTabs(current => movePanelTab(current, from, to, after))} />
        <div className="t2-content-region" aria-busy={loading || selecting || refreshing}>
          <div className="t2-content" ref={contentRef} data-view={tab ?? 'empty'}>
            {Boolean(loadError) && <div className="t2-load-error" role="alert">
              {noticeText(labels.requestFailed, loadError)} <button type="button" className="t2-button" onClick={() => void refresh()}>{labels.retry}</button>
            </div>}
            <div role="tabpanel" id="t2-panel-createTask" aria-labelledby="t2-tab-createTask" hidden={tab !== 'createTask'} tabIndex={0}>
              <TaskCreation name={newTaskName} requestText={newRequestText} blocked={blocked}
                onName={setNewTaskName} onRequest={setNewRequestText} onCreate={() => void switchTask({ mode: 'real' })}
                onExample={() => void switchTask({ mode: 'fixture' })} />
            </div>
            <div role="tabpanel" id="t2-panel-allTasks" aria-labelledby="t2-tab-allTasks" hidden={tab !== 'allTasks'} tabIndex={0}>
              <div className="t2-heading"><h1>{labels.allTasks}</h1></div>
              <section className="t2-home-card" aria-label={labels.taskHistory}>
                <h2>{labels.taskHistory}</h2><div className="t2-history-list">{taskRows()}</div>
              </section>
            </div>
            {task && <div role="tabpanel" id={`t2-panel-${modelingTab}`} aria-labelledby={`t2-tab-${modelingTab}`} hidden={!isModelingTab(tab)} tabIndex={0}>
              <div className="t2-heading"><h1>{labels[modelingTab]}</h1><div className="t2-task-meta">
                <span className="t2-badge" data-mode={task.task.mode}>{labels[task.task.mode]}</span>
                <span>{labels.revision} {task.revision} · {task.confirmation ? labels.confirmed : labels.draft}</span>
                {task.readOnly && <span className="t2-badge">{labels.readOnly}</span>}
              </div></div>
              {task.task.mode === 'fixture' && <p className="t2-fixture-note">{labels.fixtureNote}</p>}
              <ModelingPanels task={task} tab={modelingTab} locale={locale} onTaskChange={onTaskChange} onSelectTab={selectTab}
                notify={notify} beforeTaskSwitch={beforeTaskSwitch} switching={selecting} />
            </div>}
            {tab === null && <div className="t2-empty-tabs" aria-label={labels.closedTabs}>
              {availableTabs.map(value => <button type="button" className="t2-button" key={value} onClick={() => selectTab(value)}>{labels[value]}</button>)}
            </div>}
          </div>
          {refreshing && <div className="t2-refresh-overlay" aria-hidden="true" />}
        </div>
      </main>
      {refreshing && <div className="t2-refresh-center" aria-hidden="true"><span><RefreshIcon size={24} className="t2-refresh-spinner" />
        <span className="t2-refresh-caption">{labels.refreshing}</span></span></div>}
    </div>
  </div>;
}
