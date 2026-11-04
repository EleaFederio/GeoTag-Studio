import { useEffect, useState } from 'react'
import {
  ChevronRight,
  Circle,
  Monitor,
  MoreHorizontal,
  Plus,
} from 'lucide-react'
import featureData from '../feature.json'

const playlistItems = [
  { title: 'Welcome', kind: 'Announcement', color: 'bg-sky-400' },
  { title: 'Goodness of God', kind: 'Worship · 3 slides', color: 'bg-violet-400' },
  { title: 'Prayer', kind: 'Presentation · 2 slides', color: 'bg-amber-400' },
  { title: 'The Message', kind: 'Sermon · 8 slides', color: 'bg-emerald-400' },
  { title: 'Closing', kind: 'Announcement', color: 'bg-rose-400' },
]

function AudienceView() {
  return (
    <main className="flex min-h-screen items-center justify-center bg-black px-8 text-center text-zinc-100">
      <div>
        <p className="mb-6 text-sm font-medium uppercase tracking-[0.35em] text-zinc-500">
          Vesper Worship Presenter
        </p>
        <h1 className="text-6xl font-semibold tracking-tight sm:text-8xl">
          Welcome
        </h1>
      </div>
    </main>
  )
}

function FeatureOverview() {
  const groups = featureData?.features ?? []

  return (
    <section className="mt-6 rounded-2xl border border-zinc-800 bg-zinc-900/60 p-5">
      <div className="mb-5 flex items-end justify-between gap-3">
        <div>
          <p className="text-xs font-medium uppercase tracking-[0.2em] text-zinc-500">
            Feature Suite
          </p>
          <h2 className="mt-2 text-xl font-semibold text-zinc-100">
            ChurchCast capabilities
          </h2>
        </div>
      </div>

      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-2">
        {groups.map((group, groupIndex) => {
          const [groupName, groupConfig] = Object.entries(group)[0]
          const items = Object.entries(groupConfig ?? {}).filter(
            ([key]) => key !== 'description',
          )

          return (
            <div
              key={`${groupName}-${groupIndex}`}
              className="rounded-xl border border-zinc-800 bg-zinc-950/70 p-4"
            >
              <div className="flex items-center justify-between gap-3">
                <h3 className="text-base font-semibold text-zinc-100">{groupName}</h3>
                <span className="rounded-full border border-violet-500/30 bg-violet-500/10 px-2 py-1 text-[10px] font-medium uppercase tracking-[0.16em] text-violet-300">
                  {items.length} features
                </span>
              </div>

              {groupConfig?.description && (
                <p className="mt-3 text-sm leading-relaxed text-zinc-400">
                  {groupConfig.description}
                </p>
              )}

              <ul className="mt-4 space-y-2">
                {items.map(([itemName, itemValue]) => (
                  <li key={`${groupName}-${itemName}`} className="rounded-lg bg-zinc-900/80 p-2.5">
                    <p className="text-sm font-medium text-zinc-100">{itemName}</p>
                    <p className="mt-1 text-xs leading-relaxed text-zinc-500">
                      {typeof itemValue === 'object' ? itemValue.description : itemValue}
                    </p>
                  </li>
                ))}
              </ul>
            </div>
          )
        })}
      </div>
    </section>
  )
}

function AdminPanel() {
  return (
    <main className="flex min-h-screen flex-col bg-zinc-950 text-zinc-100">
      <div className="grid flex-1 grid-cols-1 md:grid-cols-[250px_minmax(0,1fr)] xl:grid-cols-[250px_minmax(0,1fr)_280px]">
        <aside className="flex flex-col border-b border-zinc-800 bg-zinc-900/70 md:border-r md:border-b-0">
          <div className="flex items-center justify-between px-5 pb-3 pt-5">
            <div>
              <p className="text-xs font-medium uppercase tracking-wider text-zinc-500">
                Service playlist
              </p>
              <h2 className="mt-1 text-sm font-semibold">Sunday Gathering</h2>
            </div>
            <button
              type="button"
              aria-label="Add playlist item"
              className="rounded-lg border border-zinc-700 p-2 text-zinc-400 transition hover:border-zinc-500 hover:text-zinc-100"
            >
              <Plus size={16} />
            </button>
          </div>

          <nav aria-label="Service playlist" className="space-y-1 px-3 pb-4">
            {playlistItems.map((item, index) => (
              <button
                type="button"
                key={item.title}
                className={`flex w-full items-center gap-3 rounded-xl px-3 py-3 text-left transition ${
                  index === 0
                    ? 'bg-violet-500/10 ring-1 ring-inset ring-violet-400/25'
                    : 'text-zinc-400 hover:bg-zinc-800 hover:text-zinc-100'
                }`}
              >
                <span className={`size-2 shrink-0 rounded-full ${item.color}`} />
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-sm font-medium text-zinc-100">
                    {item.title}
                  </span>
                  <span className="mt-0.5 block truncate text-xs text-zinc-500">
                    {item.kind}
                  </span>
                </span>
                {index === 0 && <ChevronRight size={15} className="text-violet-300" />}
              </button>
            ))}
          </nav>
        </aside>

        <section className="flex min-h-[480px] flex-col p-5 sm:p-8">
          <div className="mb-6 flex items-center justify-between">
            <div>
              <p className="text-xs font-medium uppercase tracking-wider text-zinc-500">
                Now editing
              </p>
              <h1 className="mt-1 text-xl font-semibold">Welcome</h1>
            </div>
            <button
              type="button"
              aria-label="More slide options"
              className="rounded-lg p-2 text-zinc-400 transition hover:bg-zinc-800 hover:text-zinc-100"
            >
              <MoreHorizontal size={20} />
            </button>
          </div>

          <div className="flex flex-1 items-center justify-center rounded-2xl border border-zinc-800 bg-zinc-900/60 p-6">
            <div className="flex aspect-video w-full max-w-3xl flex-col items-center justify-center rounded-xl border border-zinc-700/70 bg-gradient-to-br from-zinc-800 to-zinc-900 px-8 text-center shadow-2xl shadow-black/20">
              <p className="mb-4 text-xs font-medium uppercase tracking-[0.3em] text-violet-300">
                Sunday Gathering
              </p>
              <h2 className="text-3xl font-semibold tracking-tight sm:text-5xl">
                Welcome
              </h2>
              <p className="mt-3 text-sm text-zinc-400 sm:text-base">
                We&apos;re glad you&apos;re here
              </p>
            </div>
          </div>

          <div className="mt-5 flex items-center justify-between text-xs text-zinc-500">
            <span>Slide 1 of 1</span>
            <span>16:9 · Audience preview</span>
          </div>

          <FeatureOverview />
        </section>

        <aside className="border-t border-zinc-800 bg-zinc-900/70 p-5 xl:border-l xl:border-t-0">
          <div className="mb-4 flex items-center gap-2">
            <Monitor size={16} className="text-zinc-400" />
            <h2 className="text-sm font-semibold">Multi-Display Routing</h2>
          </div>
          <div className="rounded-xl border border-zinc-800 bg-zinc-900 p-4">
            <div className="flex items-start gap-3">
              <div className="mt-0.5 rounded-lg bg-emerald-400/10 p-2 text-emerald-300">
                <Monitor size={17} />
              </div>
              <div className="min-w-0 flex-1">
                <p className="text-sm font-medium">Audience Display</p>
                <p className="mt-1 truncate text-xs text-zinc-500">
                  Secondary display · Full screen
                </p>
              </div>
              <span className="flex items-center gap-1.5 text-xs text-emerald-300">
                <Circle size={7} fill="currentColor" />
                Active
              </span>
            </div>
          </div>
          <p className="mt-3 text-xs leading-relaxed text-zinc-500">
            Slides are routed to the audience display while you control the
            service from this panel.
          </p>
        </aside>
      </div>
    </main>
  )
}

function App() {
  const [isAudienceView, setIsAudienceView] = useState(() =>
    window.location.hash.includes('#/audience'),
  )

  useEffect(() => {
    function syncRoute() {
      setIsAudienceView(window.location.hash.includes('#/audience'))
    }

    window.addEventListener('hashchange', syncRoute)
    return () => window.removeEventListener('hashchange', syncRoute)
  }, [])

  return isAudienceView ? <AudienceView /> : <AdminPanel />
}

export default App
