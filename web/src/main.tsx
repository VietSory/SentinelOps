import { lazy, Suspense } from 'react';
import { createRoot } from 'react-dom/client';
import { LocaleProvider } from '@/i18n/LocaleContext';
import './index.css';

const App = lazy(() => {
  const { pathname, search } = window.location;
  if (pathname.startsWith('/ui/demo/')) return import('./App');
  if (pathname === '/ui/' && new URLSearchParams(search).get('view') === 'trace') {
    return import('./live/TraceDetail');
  }
  return import('./live/LiveApp');
});
createRoot(document.getElementById('root')!).render(
  <LocaleProvider><Suspense fallback={<p role="status">SentinelOps · Loading…</p>}><App /></Suspense></LocaleProvider>,
);
