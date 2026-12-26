import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { LoginGate } from './Account'
import App from './App'
import '@fontsource-variable/dm-sans'
import '@fontsource-variable/manrope'
import '@fontsource/ibm-plex-mono/500.css'
import './styles.css'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <LoginGate>{(user, signOut) => <App key={user.id} user={user} signOut={signOut} />}</LoginGate>
  </StrictMode>,
)
