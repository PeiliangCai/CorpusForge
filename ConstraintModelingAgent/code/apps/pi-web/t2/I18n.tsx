'use client';

import { createContext, useContext, useEffect, useState, type ReactNode } from 'react';

export const languages = [
  { id: 'zh-CN', label: '简体中文' },
  { id: 'zh-TW', label: '繁體中文' },
  { id: 'en', label: 'English' },
] as const;

const simplified = {
  title: '需求确认工作台',
  taskTitle: '读片图文对数据增广',
  tasks: '建模任务',
  taskRail: '任务',
  taskHistory: '任务历史',
  newTask: '新建真实任务',
  example: '载入工程示例',
  createTask: '创建任务',
  allTasks: '任务与历史',
  readingRequest: '读片需求',
  taskName: '任务名称或类型',
  requestText: '自然语言读片需求',
  createHelp: '创建后可继续编辑需求、补充来源并确认配置。',
  exampleHelp: '可使用合成描述和参考影像引用体验确认、工程预检与交接。',
  openTab: '打开工作区标签',
  closedTabs: '可打开的工作区标签',
  noTasks: '暂无任务',
  expandNav: '展开任务导航',
  collapseNav: '收起任务导航',
  resizeNav: '调整任务导航宽度',
  workspaceTabs: '建模工作区',
  requirements: '需求配置',
  evidence: '来源与参考',
  handoff: '模型与交接',
  feedback: '退回与复核',
  history: '配置与运行历史',
  real: '真实任务',
  fixture: '工程示例',
  revision: '修订',
  confirmed: '已确认',
  draft: '草稿',
  readOnly: '历史只读',
  fixtureNote: '工程示例使用合成描述与引用，可用于工程预检。',
  language: '语言',
  theme: '主题',
  auto: '跟随系统',
  light: '浅色',
  dark: '深色',
  refresh: '刷新',
  refreshing: '正在刷新工作台',
  refreshed: '工作台已刷新',
  loading: '正在载入任务…',
  creating: '正在创建任务…',
  created: '已创建真实任务草稿。',
  exampleLoaded: '已载入工程示例草稿。',
  openFailed: '无法打开任务',
  refreshFailed: '无法刷新工作台',
  createFailed: '无法创建任务',
  requestFailed: '工作台请求失败',
  retry: '重试',
  close: '关闭',
  about: '关于工作台',
  aboutText: 'T2 保存需求、证据、配置修订和运行记录，供 T3、T4 读取同版模型和核验规则。',
};

type Messages = typeof simplified;
type Locale = (typeof languages)[number]['id'];

const messages: Record<Locale, Messages> = {
  'zh-CN': simplified,
  'zh-TW': {
    title: '需求確認工作台', taskTitle: '讀片圖文對資料增廣', tasks: '建模任務', taskRail: '任務', taskHistory: '任務歷史',
    newTask: '新增真實任務', example: '載入工程範例', createTask: '建立任務', allTasks: '任務與歷史',
    readingRequest: '讀片需求', taskName: '任務名稱或類型', requestText: '自然語言讀片需求',
    createHelp: '建立後可繼續編輯需求、補充來源並確認配置。',
    exampleHelp: '可使用合成描述和參考影像引用體驗確認、工程預檢與交接。',
    openTab: '開啟工作區分頁', closedTabs: '可開啟的工作區分頁', noTasks: '暫無任務',
    expandNav: '展開任務導覽', collapseNav: '收合任務導覽', resizeNav: '調整任務導覽寬度', workspaceTabs: '建模工作區',
    requirements: '需求配置', evidence: '來源與參考', handoff: '模型與交接', feedback: '退回與複核', history: '配置與執行歷史',
    real: '真實任務', fixture: '工程範例', revision: '修訂', confirmed: '已確認', draft: '草稿', readOnly: '歷史唯讀',
    fixtureNote: '工程範例使用合成描述與引用，可用於工程預檢。', language: '語言', theme: '佈景主題',
    auto: '跟隨系統', light: '淺色', dark: '深色', refresh: '重新整理', refreshing: '正在重新整理工作台', refreshed: '工作台已更新',
    loading: '正在載入任務…', creating: '正在新增任務…', created: '已新增真實任務草稿。', exampleLoaded: '已載入工程範例草稿。',
    openFailed: '無法開啟任務', refreshFailed: '無法重新整理工作台', createFailed: '無法新增任務', requestFailed: '工作台請求失敗',
    retry: '重試', close: '關閉', about: '關於工作台',
    aboutText: 'T2 儲存需求、證據、配置修訂和執行記錄，供 T3、T4 讀取同版模型和查核規則。',
  },
  en: {
    title: 'Requirements Workbench', taskTitle: 'Radiology image–text data augmentation', tasks: 'Modeling tasks', taskRail: 'Tasks', taskHistory: 'Task history',
    newTask: 'Create real task', example: 'Load engineering example', createTask: 'Create task', allTasks: 'Tasks & history',
    readingRequest: 'Radiology requirements', taskName: 'Task name or type', requestText: 'Natural-language radiology requirements',
    createHelp: 'After creating the task, you can edit requirements, add sources and confirm the configuration.',
    exampleHelp: 'Use synthetic descriptions and image references to try confirmation, preflight and handoff.',
    openTab: 'Open workspace tab', closedTabs: 'Available workspace tabs', noTasks: 'No tasks yet',
    expandNav: 'Expand task navigation', collapseNav: 'Collapse task navigation', resizeNav: 'Resize task navigation', workspaceTabs: 'Modeling workspace',
    requirements: 'Requirements', evidence: 'Evidence & references', handoff: 'Model & handoff', feedback: 'Feedback & rechecks', history: 'Revision & run history',
    real: 'Real task', fixture: 'Engineering example', revision: 'Revision', confirmed: 'Confirmed', draft: 'Draft', readOnly: 'Read-only history',
    fixtureNote: 'This engineering example uses synthetic descriptions and references for preflight.', language: 'Language', theme: 'Theme',
    auto: 'Follow system', light: 'Light', dark: 'Dark', refresh: 'Refresh', refreshing: 'Refreshing the workbench', refreshed: 'Workbench refreshed',
    loading: 'Loading tasks…', creating: 'Creating task…', created: 'Real task draft created.', exampleLoaded: 'Engineering example draft loaded.',
    openFailed: 'Could not open the task', refreshFailed: 'Could not refresh the workbench', createFailed: 'Could not create a task', requestFailed: 'Workbench request failed',
    retry: 'Retry', close: 'Close', about: 'About the workbench',
    aboutText: 'T2 stores requirements, evidence, configuration revisions and runs. T3 and T4 can read the same version of the model and review rules.',
  },
};

const storageKey = 't2:pi-web:locale';
const I18n = createContext<{ locale: Locale; labels: Messages; setLocale: (value: Locale) => void } | null>(null);

function browserLocale(): Locale {
  const preferred = navigator.languages.length ? navigator.languages : [navigator.language];
  for (const value of preferred) {
    const language = value.toLowerCase();
    if (language === 'en' || language.startsWith('en-')) return 'en';
    if (/^zh-(tw|hk|mo|hant)(-|$)/.test(language)) return 'zh-TW';
    if (language === 'zh' || language.startsWith('zh-')) return 'zh-CN';
  }
  return 'en';
}

export function I18nProvider({ children }: { children: ReactNode }) {
  const [locale, updateLocale] = useState<Locale>('zh-CN');

  useEffect(() => {
    try {
      const stored = window.localStorage.getItem(storageKey);
      if (stored === 'zh-CN' || stored === 'zh-TW' || stored === 'en') {
        updateLocale(stored);
        return;
      }
    } catch {
      // Browser preferences also work when storage is unavailable.
    }
    updateLocale(browserLocale());
  }, []);

  useEffect(() => {
    document.documentElement.lang = locale;
  }, [locale]);

  function setLocale(value: Locale) {
    updateLocale(value);
    try {
      window.localStorage.setItem(storageKey, value);
    } catch {
      // The current page still switches language.
    }
  }

  return <I18n.Provider value={{ locale, labels: messages[locale], setLocale }}>{children}</I18n.Provider>;
}

export function useI18n() {
  const context = useContext(I18n);
  if (!context) throw new Error('T2 I18nProvider is missing');
  return context;
}
