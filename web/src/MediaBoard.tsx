import { useEffect, useState, type ReactNode } from 'react'
import { ArrowLeft, ChartColumn, ChevronRight, RefreshCw, Sparkles } from 'lucide-react'
import { intl, labels, params, type Kind } from './api'
import { Empty, ErrorLine, IconBox, Spinner, useApp, useLoad } from './ui'
import './media-board.css'

const kinds = ['image', 'video', 'voice', 'audio'] as const
type Contributor = { id: number; name: string; role: string; department: string; total: number } & Record<
  (typeof kinds)[number],
  number
>
type Entry = { id: number; code: string; title: string }
type Submission = Entry & { user_id: number; name: string; created_at: string }
type Upload = Submission & { kind: Kind; works: Entry[] }
type Work = Submission & { sources: (Entry & { name: string; user_id: number; kind: Kind; usage: string })[] }
type Period = { date: string; hour: number | 'day'; span?: number }
type Report = {
  start: string
  end: string
  summary: string
  advice?: string
  ai: boolean
  generated_at: string | null
  people: Contributor[]
  total: number
  uploads: Upload[]
  works: Work[]
  adopted: number
  used_sources: number
  latest_activity: Period | null
}
type View = 'board' | 'uploads' | 'sources'
const digits = (n: number) => String(n).padStart(2, '0')
const hourRange = (hour: number) => digits(hour) + ':00–' + digits(hour + 1) + ':00'
const chinaTime = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Asia/Shanghai',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
})

export default function MediaBoard({
  initialDate,
  initialHour,
  twoHours = false,
}: {
  initialDate?: string
  initialHour?: number
  twoHours?: boolean
}) {
  const { version } = useApp()
  const [period, setPeriod] = useState<Period | undefined>(
    initialDate && initialHour !== undefined
      ? { date: initialDate, hour: initialHour, span: twoHours ? 2 : 1 }
      : undefined,
  )
  const [view, setView] = useState<View>('board')
  const [person, setPerson] = useState<number>()
  const [tick, setTick] = useState(0)
  // 仅在概览跟随最近完整小时，避免阅读明细时跨小时切走。
  useEffect(() => {
    if (period || view !== 'board') return
    const hourMs = 3600000
    const pastHour = Date.now() % hourMs
    // 整点先显示统计，待服务器生成总结后读取一次。
    const next = pastHour < 300000 ? 300000 : hourMs
    const refresh = () => {
      if (!document.hidden) setTick((t) => t + 1)
    }
    const timer = window.setTimeout(refresh, next - pastHour)
    document.addEventListener('visibilitychange', refresh)
    return () => {
      window.clearTimeout(timer)
      document.removeEventListener('visibilitychange', refresh)
    }
  }, [period, view, tick])
  const { data, busy, error, retry } = useLoad<Report>(
    '/insights/media' + (period ? params(period) : ''),
    version + tick,
  )
  const now = chinaTime.format(new Date())
  const today = now.slice(0, 10)
  const currentHour = Number(now.slice(11, 13))
  const date = period?.date || data?.start.slice(0, 10) || today
  const hour = period?.hour ?? Number(data?.start.slice(11, 13) || 0)
  function select(next?: Period) {
    setPeriod(next)
    setView('board')
    setPerson(undefined)
  }
  function show(next: View, id?: number) {
    setView(next)
    setPerson(id)
    window.scrollTo(0, 0)
  }
  const paired = period?.span === 2
  const latest = data?.latest_activity
  const available = data && !busy && !error
  return (
    <div className="mb-board">
      <div className="mb-controls">
        <div className="mb-dates">
          <input
            aria-label="统计日期（北京时间）"
            type="date"
            max={today}
            value={date}
            onChange={(e) => {
              const day = e.target.value
              if (day && day <= today)
                select({
                  date: day,
                  hour: day === today && hour !== 'day' && hour > currentHour ? 'day' : hour,
                })
            }}
          />
          <select
            aria-label="统计时段（北京时间）"
            value={paired ? 'two' : hour}
            onChange={(e) =>
              select({ date, hour: e.target.value === 'day' ? 'day' : Number(e.target.value) })
            }
          >
            {paired && typeof hour === 'number' && (
              <option value="two">
                {digits(hour)}:00–{digits(hour + 2)}:00
              </option>
            )}
            <option value="day">当日累计</option>
            {Array.from({ length: date === today ? currentHour + 1 : 24 }, (_, i) => (
              <option key={i} value={i}>
                {date === today && i === currentHour ? digits(i) + ':00 至今' : hourRange(i)}
              </option>
            ))}
          </select>
        </div>
        <div className="mb-choice">
          <button aria-pressed={!period} onClick={() => (period ? select() : retry())}>
            最近完整小时
          </button>
          <button
            aria-pressed={date === today && hour === 'day'}
            onClick={() =>
              date === today && hour === 'day' ? retry() : select({ date: today, hour: 'day' })
            }
          >
            今天累计
          </button>
          <button aria-label="刷新统计" onClick={retry} disabled={busy}>
            <RefreshCw size={16} />
          </button>
        </div>
      </div>
      {busy ? <Spinner /> : error ? <ErrorLine error={error} retry={retry} /> : null}
      {available && (
        <div key={data.start + data.end + view} className="mb-stack">
          {view === 'board' ? (
            <>
              <section className="mb-summary">
                <div className="mb-line">
                  <h2>
                    {data.ai ? <Sparkles size={17} /> : <ChartColumn size={17} />}
                    {data.ai ? (hour === 'day' ? 'AI 当日总结' : 'AI 小时总结') : '时段统计'}
                  </h2>
                  <small>
                    北京时间 ·{' '}
                    {hour === 'day'
                      ? '当日累计'
                      : date === today && hour === currentHour
                        ? digits(hour) + ':00 至今'
                        : paired
                          ? digits(hour) + ':00–' + digits(hour + 2) + ':00'
                          : hourRange(hour)}
                  </small>
                </div>
                <p>{data.summary}</p>
                {data.ai && data.advice && (
                  <p>
                    <b>AI 建议　</b>
                    {data.advice}
                  </p>
                )}
                {!data.total && latest && (latest.date !== date || latest.hour !== hour) && (
                  <button className="mb-link" onClick={() => select(latest)}>
                    前往最近一次有提交的时段 <ChevronRight size={15} />
                  </button>
                )}
                {data.ai && data.generated_at && (
                  <small>生成于 {chinaTime.format(new Date(data.generated_at))}</small>
                )}
              </section>
              {!data.total && !data.works.length ? (
                <section className="mb-card">
                  <Empty title="本时段没有上传素材或新入库成片" desc="可切换日期或时段查看其他提交。" />
                </section>
              ) : (
                <>
                  <section className="mb-card">
                    <div className="mb-line">
                      <h2>{data.people.some((p) => p.role === 'admin') ? '上传分布' : '员工上传分布'}</h2>
                      {data.total > 0 && (
                        <button className="mb-link" onClick={() => show('uploads')}>
                          {intl(data.total)} 份明细 <ChevronRight size={15} />
                        </button>
                      )}
                    </div>
                    {data.total ? (
                      <Distribution people={data.people} detail={(id) => show('uploads', id)} />
                    ) : (
                      <p>本时段没有上传素材</p>
                    )}
                  </section>
                  <section className="mb-card">
                    <div className="mb-line">
                      <h2>新入库成片</h2>
                      {data.works.length > 0 && (
                        <button className="mb-link" onClick={() => show('sources')}>
                          查看来源 <ChevronRight size={15} />
                        </button>
                      )}
                    </div>
                    {data.works.length ? (
                      <Expand items={data.works} render={(w) => <WorkEntry key={w.id} work={w} />} />
                    ) : (
                      <p>本时段没有新入库成片</p>
                    )}
                  </section>
                </>
              )}
            </>
          ) : (
            <>
              <div className="mb-line">
                <button className="mb-back" onClick={() => show('board')} aria-label="返回概览">
                  <ArrowLeft size={18} />
                  {view === 'uploads' ? '上传明细' : '成片来源'}
                </button>
                {view === 'uploads'
                  ? data.works.length > 0 && (
                      <button className="mb-link" onClick={() => show('sources')}>
                        查看成片来源
                      </button>
                    )
                  : data.total > 0 && (
                      <button className="mb-link" onClick={() => show('uploads')}>
                        查看上传明细
                      </button>
                    )}
              </div>
              {view === 'uploads' ? (
                <>
                  <div className="mb-line">
                    <small>
                      {data.people.length} 人上传 {data.total} 份，{data.adopted} 份用于本期新成片
                    </small>
                    {person && (
                      <button className="mb-link" onClick={() => setPerson(undefined)}>
                        查看所有人
                      </button>
                    )}
                  </div>
                  <UploadList people={data.people} uploads={data.uploads} person={person} />
                </>
              ) : (
                <>
                  <p className="mb-summary">
                    {data.works.length} 条新成片共引用 {data.used_sources} 份不同素材，其中 {data.adopted}{' '}
                    份来自本时段。
                  </p>
                  <Expand items={data.works} render={(w) => <SourceTree key={w.id} work={w} />} />
                </>
              )}
            </>
          )}
        </div>
      )}
    </div>
  )
}

function Expand<T>({ items, render }: { items: T[]; render: (item: T, i: number) => ReactNode }) {
  const [limit, setLimit] = useState(10)
  return (
    <>
      {items.slice(0, limit).map(render)}
      {items.length > limit && (
        <button className="mb-more" onClick={() => setLimit(limit + 20)}>
          展开更多（剩余 {items.length - limit}）
        </button>
      )}
    </>
  )
}

function Name({ person: p }: { person: Contributor }) {
  return (
    <span className="mb-name">
      <span className="avatar">{Array.from(p.name)[0]}</span>
      <b>
        {p.name}
        {p.role === 'admin' && <small> 管理员</small>}
      </b>
    </span>
  )
}

function Distribution({ people, detail }: { people: Contributor[]; detail: (id: number) => void }) {
  const max = people.reduce((n, p) => Math.max(n, p.total), 0)
  return (
    <>
      <div className="mb-legend">
        {kinds.map((k) => (
          <span key={k}>
            <i className={'mb-' + k} />
            {labels[k]}
          </span>
        ))}
      </div>
      <Expand
        items={people}
        render={(p) => (
          <button
            className="mb-bar"
            aria-label={
              p.name +
              '，' +
              kinds
                .filter((k) => p[k])
                .map((k) => labels[k] + p[k] + '份')
                .join('，') +
              '，查看上传明细'
            }
            key={p.id}
            onClick={() => detail(p.id)}
          >
            <Name person={p} />
            <span className="mb-track">
              {kinds.map(
                (k) =>
                  p[k] > 0 && (
                    <span
                      key={k}
                      className={'mb-' + k}
                      style={{ width: (p[k] / max) * 100 + '%' }}
                      title={labels[k] + p[k] + '份'}
                    >
                      <b>{p[k]}</b>
                    </span>
                  ),
              )}
            </span>
            <strong>{intl(p.total)} 份</strong>
          </button>
        )}
      />
    </>
  )
}

function UploadList({
  people,
  uploads,
  person,
}: {
  people: Contributor[]
  uploads: Upload[]
  person?: number
}) {
  const { open } = useApp()
  const grouped = new Map<number, Upload[]>()
  for (const u of uploads) {
    if (!grouped.has(u.user_id)) grouped.set(u.user_id, [])
    grouped.get(u.user_id)!.push(u)
  }
  return (
    <Expand
      items={person ? people.filter((p) => p.id === person) : people}
      render={(p) => (
        <section className="mb-card" key={p.id}>
          <div className="mb-line">
            <Name person={p} />
            <small>
              {p.department && p.department + ' · '}
              {p.total} 份
            </small>
          </div>
          <Expand
            items={grouped.get(p.id)!}
            render={(u) => (
              <div key={u.id} className="mb-upload">
                <button onClick={() => open(u.id)}>
                  <small>{u.code}</small>
                  <span>{labels[u.kind]}</span>
                  <span>{u.title || labels[u.kind]}</span>
                </button>
                {u.works.length > 0 && (
                  <details>
                    <summary>已采用</summary>
                    <Expand
                      items={u.works}
                      render={(w) => (
                        <button key={w.id} className="mb-link" onClick={() => open(w.id)}>
                          {w.code} · {w.title}
                          <ChevronRight size={14} />
                        </button>
                      )}
                    />
                  </details>
                )}
              </div>
            )}
          />
        </section>
      )}
    />
  )
}

function WorkEntry({ work: w, tree = false }: { work: Work; tree?: boolean }) {
  const { open } = useApp()
  const names = Array.from(new Map(w.sources.map((s) => [s.user_id, s.name])).values())
  return (
    <button className="mb-work" onClick={() => open(w.id)}>
      <IconBox kind="work" />
      <span>
        <b>{w.title || w.code}</b>
        <small>
          {w.name}入库
          {tree
            ? ' · ' + w.created_at.slice(11, 16)
            : names.length
              ? ' · ' + names.slice(0, 3).join('、') + (names.length > 3 ? '等' : '') + '供稿'
              : ' · 未关联来源'}
        </small>
      </span>
      <small>{tree ? w.code : w.created_at.slice(11, 16)}</small>
      <ChevronRight size={15} />
    </button>
  )
}

function SourceTree({ work }: { work: Work }) {
  const { open } = useApp()
  return (
    <section className="mb-card mb-tree">
      <WorkEntry work={work} tree />
      {work.sources.length ? (
        <div className="mb-branches">
          <Expand
            items={work.sources}
            render={(s) => (
              <button className="mb-source" key={s.id + s.usage} onClick={() => open(s.id)}>
                <span>
                  {s.name} · {s.title || labels[s.kind]}
                  <small>
                    {s.code}　{labels[s.kind]}
                  </small>
                </span>
                <span className="mb-tag">{s.usage}</span>
              </button>
            )}
          />
        </div>
      ) : (
        <p>这条成片尚未关联来源</p>
      )}
    </section>
  )
}
