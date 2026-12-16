'use client';

import { PlusIcon } from '@/components/SidebarIcons';
import { useI18n } from './I18n';

export function TaskCreation({ name, requestText, blocked, onName, onRequest, onCreate, onExample }: {
  name: string;
  requestText: string;
  blocked: boolean;
  onName: (value: string) => void;
  onRequest: (value: string) => void;
  onCreate: () => void;
  onExample: () => void;
}) {
  const { labels } = useI18n();
  return <div className="t2-create-page">
    <div className="t2-heading"><h1>{labels.createTask}</h1></div>
    <div className="t2-create-grid">
      <form className="t2-home-card" onSubmit={event => { event.preventDefault(); onCreate(); }}>
        <h2>{labels.readingRequest}</h2>
        <div className="t2-home-content">
          <label>{labels.taskName}<input disabled={blocked} value={name} onChange={event => onName(event.target.value)} placeholder={labels.taskTitle} /></label>
          <label>{labels.requestText}<textarea disabled={blocked} rows={6} value={requestText} onChange={event => onRequest(event.target.value)} /></label>
          <p>{labels.createHelp}</p>
          <button type="submit" className="t2-primary" disabled={blocked}><PlusIcon size={15} />{labels.newTask}</button>
        </div>
      </form>
      <section className="t2-home-card" aria-label={labels.fixture}>
        <h2>{labels.fixture}</h2>
        <div className="t2-home-content"><p>{labels.exampleHelp}</p>
          <button type="button" className="t2-button" disabled={blocked} onClick={onExample}>{labels.example}</button>
        </div>
      </section>
    </div>
  </div>;
}
