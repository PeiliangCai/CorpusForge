import { I18nProvider } from '@/t2/I18n';
import { T2Workbench } from '@/t2/T2Workbench';

export default function Home() {
  return <I18nProvider><T2Workbench /></I18nProvider>;
}
