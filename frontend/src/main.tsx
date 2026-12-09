import { StrictMode, Suspense, lazy } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
const LegacyApp = lazy(() => import('./App.tsx'))
import './App.css'
import Shop from './Shop.tsx'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    {import.meta.env.VITE_LEGACY_UI === 'true' && (new URLSearchParams(location.search).get('demo') === '1' ||
    location.pathname === '/legacy-orders') ? (
      <Suspense fallback={<p>正在加载历史界面…</p>}><LegacyApp /></Suspense>
    ) : (
      <Shop />
    )}
  </StrictMode>,
)
