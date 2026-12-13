import React from 'react';
import ReactDOM from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import './styles/tokens.css';
import './styles/base.css';
import App from './App';
import { currentTheme } from './interview/appearance';
import { initializeDocumentLocale } from './i18n';
import TelemetryTracker from './components/TelemetryTracker';

document.documentElement.dataset.theme = currentTheme();
initializeDocumentLocale();

ReactDOM.createRoot(document.getElementById('root') as HTMLElement).render(
  <React.StrictMode>
    <BrowserRouter>
      <TelemetryTracker />
      <App />
    </BrowserRouter>
  </React.StrictMode>
);
