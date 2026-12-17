// free signals: https://194-242-56-10.sslip.io/m/gh
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import App from './App';
import { startPresence } from './presence';
import './styles.css';
import './theme.css';
import './reading.css';

void startPresence();

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
