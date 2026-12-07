import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
// React Flow's own styles first, so index.css can refine them. Vite emits both
// as self-hosted CSS files; nothing is loaded from another origin (M04 D1).
import '@xyflow/react/dist/style.css'
import './index.css'
import App from './App.tsx'

const root = document.getElementById('root')
if (root === null) {
  throw new Error('The #root element is missing from index.html')
}

createRoot(root).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
