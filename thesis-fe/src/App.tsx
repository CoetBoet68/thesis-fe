import Chat from './components/Chat';

export default function App() {
  return (
    <div className="app">
      <header className="app__header">Meeting Assistant</header>
      <main className="app__main">
        <Chat />
      </main>
    </div>
  );
}
