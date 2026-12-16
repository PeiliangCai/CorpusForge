import type { Metadata, Viewport } from 'next';
import type { ReactNode } from 'react';
import { THEME_INIT_SCRIPT } from '@/lib/theme';
import '@/t2/workbench.css';

export const metadata: Metadata = {
  title: 'T2 需求确认工作台 · CorpusForge',
  description: 'CorpusForge T2 需求确认、数学模型与同版交接',
  icons: { icon: '/icon.png' },
};

export const viewport: Viewport = { width: 'device-width', initialScale: 1, viewportFit: 'cover' };

export default function RootLayout({ children }: { children: ReactNode }) {
  return <html lang="zh-CN" suppressHydrationWarning>
    <head><script dangerouslySetInnerHTML={{ __html: THEME_INIT_SCRIPT }} /></head>
    <body>{children}</body>
  </html>;
}
