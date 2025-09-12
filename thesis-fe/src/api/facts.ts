export type Fact = { fact: string; source: 'uselessfacts' | 'numbersapi' | 'wikipedia' | 'local' };

class RateLimitError extends Error {
  code = 429;
  constructor() {
    super('rate_limited');
    this.name = 'RateLimitError';
  }
}

async function fetchJson<T>(url: string): Promise<T> {
  const res = await fetch(url, { headers: { Accept: 'application/json' }, cache: 'no-store' });
  if (res.status === 429) throw new RateLimitError();
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return (await res.json()) as T;
}

export async function fetchRandomFact(): Promise<Fact> {
  type UF = { text: string };
  type NUM = { text: string };
  type WIKI = { title: string; extract: string };

  const providers: ReadonlyArray<() => Promise<Fact>> = [
    async () => {
      const j = await fetchJson<UF>('https://uselessfacts.jsph.pl/api/v2/facts/random?language=en');
      return { fact: j.text.trim(), source: 'uselessfacts' };
    },
    async () => {
      const j = await fetchJson<NUM>('https://numbersapi.com/random/trivia?json');
      return { fact: j.text.trim(), source: 'numbersapi' };
    },
    async () => {
      const j = await fetchJson<WIKI>('https://en.wikipedia.org/api/rest_v1/page/random/summary');
      return { fact: `${j.title}: ${j.extract}`.trim(), source: 'wikipedia' };
    },
  ];

  const total = providers.length;
  const start = Math.floor(Math.random() * total);
  const ordered = providers.slice(start).concat(providers.slice(0, start));

  for (const p of ordered) {
    try {
      const f = await p();
      f.fact = f.fact.replace(/\s+/g, ' ').trim();
      return f;
    } catch {
        console.log("Provider Not Functional")
    }
  }

  const localFacts: ReadonlyArray<string> = [
    'Honey never spoils.',
    'Sharks existed before trees.',
    'Octopuses have three hearts.',
    'A day on Venus is longer than its year.',
  ];
  return { fact: localFacts[Math.floor(Math.random() * localFacts.length)], source: 'local' };
}
