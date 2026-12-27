import { useEffect, useId, useState } from 'react'
import { ArrowLeft, ChevronRight, RefreshCw, Sparkles } from 'lucide-react'
import { api, params } from './api'
import { ErrorLine, Spinner, useLoad } from './ui'
import './erp-board.css'

const metrics = {
  sales: ['销售额', '#3158ff'],
  orders: ['销售单数', '#7455e5'],
  avg: ['单均销售额', '#009683'],
  rate: ['已收款单占比', '#f47b22'],
} as const
type Metric = keyof typeof metrics
type Point = Record<Metric | 'paid', number | null> & { date: string }
type Report = {
  status: 'live' | 'stale' | 'unavailable' | 'quiet' | 'snapshot'
  report_id?: number
  store_count?: number
  can_analyze: boolean
  message: string
  as_of: string | null
  generated_at: string | null
  date: string
  latest: string | null
  basis: string
  comparison: string
  current: Point | null
  previous: Point | null
  series: Point[]
  notes: Partial<Record<Metric, { summary: string; advice: string; ai: boolean }>>
  stores: {
    label: string
    sales: number | null
    orders: number
    paid: number
    previous_orders: number | null
    previous_sales: number | null
  }[]
}

const china = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Asia/Shanghai',
  dateStyle: 'short',
  timeStyle: 'short',
})
const today = () => china.format(new Date()).slice(0, 10)
const stamp = (date: string) => china.format(new Date(date)).slice(5).replace('-', '/')
const short = (date: string) => date.slice(5).replace('-', '/')
const number = (n: number | null) =>
  n == null ? '—' : n.toLocaleString('zh-CN', { maximumFractionDigits: 2 })
const yuan = (n: number | null) =>
  n == null
    ? '金额缺失'
    : n.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + ' 元'

function value(key: Metric, n: number | null) {
  if (n == null) return '—'
  if (key === 'rate') return number(n) + '%'
  if (key === 'orders') return number(n) + ' 单'
  if (key === 'sales' && Math.abs(n) >= 10000) return number(n / 10000) + ' 万元'
  return yuan(n)
}

function Change({
  metric,
  current,
  previous,
}: {
  metric: Metric
  current: number | null
  previous: number | null
}) {
  if (current == null || previous == null) return <span>暂无对比</span>
  const diff = current - previous
  if (!diff) return <span>持平</span>
  const delta =
    metric === 'rate'
      ? number(Math.abs(diff)) + ' 个百分点'
      : metric === 'sales' && previous > 0
        ? number((Math.abs(diff) / previous) * 100) + '%'
        : value(metric, Math.abs(diff))
  return (
    <b className={diff > 0 ? 'erp-up' : 'erp-down'}>
      {diff > 0 ? '↑' : '↓'} {delta}
    </b>
  )
}

function Trend({ series, metric }: { series: Point[]; metric: Metric }) {
  const id = useId()
  const [selected, select] = useState('')
  const [label, color] = metrics[metric]
  const values = series.map((p) => p[metric]).filter((v) => v != null)
  if (!values.length) return <div className="erp-empty">暂无趋势数据</div>
  const bars = metric === 'orders'
  const bottom = bars ? 0 : Math.min(...values)
  const span = Math.max(...values) - bottom
  const last = series.length - 1
  const index = selected ? series.findIndex((p) => p.date === selected) : -1
  const active = index < 0 ? last : index
  const point = series[active]
  const pad = bars ? 200 / series.length : 0
  const x = (i: number) => (last ? pad + ((400 - pad * 2) * i) / last : 200)
  const y = (v: number) => (bars ? 62 - (v / (span || 1)) * 55 : span ? 46 - ((v - bottom) / span) * 36 : 30)
  // 缺失日保留空档，折线只连接连续的有效日期。
  const segments: { x: number; y: number }[][] = []
  if (!bars)
    series.forEach((p, i) => {
      const v = p[metric]
      if (v == null) return
      if (series[i - 1]?.[metric] == null) segments.push([])
      segments[segments.length - 1].push({ x: x(i), y: y(v) })
    })
  const reading =
    short(point.date) +
    ' · ' +
    (metric === 'sales' && point.sales != null ? number(point.sales) + ' 元' : value(metric, point[metric]))
  return (
    <div className="erp-trend">
      {index >= 0 && <output>{reading}</output>}
      <svg viewBox="0 0 400 64" preserveAspectRatio="none" aria-hidden="true">
        <defs>
          <linearGradient id={id} x1="0" x2="0" y1="0" y2="1">
            <stop stopColor={color} stopOpacity=".19" />
            <stop offset="1" stopColor={color} stopOpacity=".02" />
          </linearGradient>
        </defs>
        {[2, 32, 62].map((n) => (
          <path key={n} d={'M0 ' + n + 'h400'} stroke="#e2eaf8" strokeDasharray={n === 62 ? '' : '3 3'} />
        ))}
        {segments.map((points, i) => {
          const line = 'M' + points.map((p) => p.x + ',' + p.y).join(' L')
          return (
            <g key={i}>
              <path d={line + ' V62 H' + points[0].x + ' Z'} fill={'url(#' + id + ')'} />
              <path d={line} fill="none" stroke={color} strokeWidth="2" vectorEffect="non-scaling-stroke" />
            </g>
          )
        })}
        {index >= 0 && (
          <path d={'M' + x(active) + ' 0v62'} stroke={color} strokeDasharray="3 3" opacity=".7" />
        )}
        {series.map((p, i) => {
          const v = p[metric]
          if (v == null) return null
          if (bars)
            return (
              <rect
                key={p.date}
                x={x(i) - pad * 0.68}
                y={y(v)}
                width={pad * 1.36}
                height={62 - y(v)}
                rx={Math.min(5, pad * 0.35)}
                fill={i === active ? color : '#c9c3ff'}
              />
            )
          if (last > 13 && i !== active && series[i - 1]?.[metric] != null) return null
          return (
            <g key={p.date} strokeLinecap="round">
              <path
                d={'M' + x(i) + ' ' + y(v) + 'h0'}
                stroke={color}
                strokeWidth={i === active ? 9 : 7}
                vectorEffect="non-scaling-stroke"
              />
              {i !== active && (
                <path
                  d={'M' + x(i) + ' ' + y(v) + 'h0'}
                  stroke="white"
                  strokeWidth={4}
                  vectorEffect="non-scaling-stroke"
                />
              )}
            </g>
          )
        })}
      </svg>
      <input
        type="range"
        min={0}
        max={last}
        value={active}
        aria-label={label + '每日趋势'}
        aria-valuetext={reading}
        onChange={(e) => select(series[e.target.valueAsNumber].date)}
        onClick={(e) => select(series[e.currentTarget.valueAsNumber].date)}
        onBlur={() => select('')}
      />
      <div className="erp-row">
        <span>{short(series[0].date)}</span>
        {last > 1 && <span>{short(series[Math.floor(last / 2)].date)}</span>}
        {last > 0 && <span>{short(series[last].date)}</span>}
      </div>
    </div>
  )
}

function periodSummary(series: Point[], metric: Metric) {
  const dates = series.filter(
    (p) =>
      p.orders != null && (metric === 'orders' || (metric === 'rate' ? p.paid != null : p.sales != null)),
  )
  if (!dates.length) return '所选时段缺少可用记录。'
  const days = dates.length + (dates.length === series.length ? ' 天' : ' 个有记录的日期')
  const count = dates.reduce((sum, p) => sum + p.orders!, 0)
  if (metric === 'orders') {
    return days + '共 ' + number(count) + ' 单，日均 ' + number(count / dates.length) + ' 单。'
  }
  if (metric === 'rate') {
    const paid = dates.reduce((sum, p) => sum + p.paid!, 0)
    return count
      ? days + '共 ' + number(paid) + ' 单标记已收款，占 ' + value('rate', (paid / count) * 100) + '。'
      : '所选时段暂无销售单。'
  }
  const cents = dates.reduce((sum, p) => sum + Math.round(p.sales! * 100), 0)
  if (metric === 'avg') {
    return count
      ? '按 ' + number(count) + ' 张金额完整的销售单计算，单均 ' + value('avg', cents / 100 / count) + '。'
      : '所选时段暂无可计算的单均金额。'
  }
  const peak = dates.reduce((a, b) => (a.sales! > b.sales! ? a : b))
  return (
    days +
    '合计 ' +
    value('sales', cents / 100) +
    (dates.length > 1 && peak.sales! > 0 ? '，' + short(peak.date) + ' 最高。' : '。')
  )
}

function Notes({ data, metric }: { data: Report; metric: Metric }) {
  const note = data.notes[metric]
  if (!note?.summary && !note?.advice) {
    return (
      <div className="erp-notes">
        <p>
          <b>数据摘要</b>
          {periodSummary(data.series, metric)}
        </p>
      </div>
    )
  }
  return (
    <div className="erp-notes">
      {note.summary && (
        <p>
          <b>{note.ai ? 'AI 总结' : '数据解读'}</b>
          {note.summary}
        </p>
      )}
      {note.advice && (
        <p>
          <b>
            {note.ai ? (
              <>
                <Sparkles size={15} /> AI 建议
              </>
            ) : (
              '建议'
            )}
          </b>
          <strong>{note.advice}</strong>
        </p>
      )}
    </div>
  )
}

function Ledger({ data }: { data: Report }) {
  const [open, expand] = useState('')
  return (
    <>
      <div className="erp-panel erp-summary">
        <div className="erp-row">
          <h3>{data.comparison}</h3>
          <a href={data.report_id ? '#analysis/' + data.report_id : '#analysis'}>
            {data.report_id ? '返回该期报告' : '查看经营分析'} <ChevronRight size={15} />
          </a>
        </div>
        {[data.current, data.previous].map(
          (p) =>
            p && (
              <p key={p.date}>
                <b>{short(p.date)}</b>
                <span>
                  {value('orders', p.orders)} · 销售额 {value('sales', p.sales)}
                </span>
                <span>单均 {value('avg', p.avg)}</span>
              </p>
            ),
        )}
        <Notes data={data} metric="sales" />
      </div>
      <section className="erp-panel">
        <div className="erp-row">
          <h3>每日销售与收款</h3>
          <span>日期从近到远 · 金额单位为元</span>
        </div>
        <table>
          <thead>
            <tr>
              <th>日期</th>
              <th>销售额</th>
              <th>销售单数</th>
              <th className="erp-wide">单均销售额</th>
              <th>已收款单数</th>
              <th className="erp-wide">已收款单占比</th>
            </tr>
          </thead>
          {data.series
            .slice()
            .reverse()
            .map((p) => (
              <tbody key={p.date} className={p.date === data.date ? 'erp-last' : ''}>
                <tr>
                  <td>
                    <span className="erp-wide">{short(p.date)}</span>
                    <button
                      className="erp-narrow"
                      aria-expanded={open === p.date}
                      aria-label={p.date + ' 单均金额和收款占比'}
                      onClick={() => expand(open === p.date ? '' : p.date)}
                    >
                      {short(p.date)}
                      <ChevronRight size={12} />
                    </button>
                  </td>
                  <td>{number(p.sales)}</td>
                  <td>{number(p.orders)}</td>
                  <td className="erp-wide">{number(p.avg)}</td>
                  <td>{number(p.paid)}</td>
                  <td className="erp-wide">{value('rate', p.rate)}</td>
                </tr>
                {open === p.date && (
                  <tr className="erp-narrow">
                    <td colSpan={4}>
                      单均 {value('avg', p.avg)} · 已收款单占比 {value('rate', p.rate)}
                    </td>
                  </tr>
                )}
              </tbody>
            ))}
        </table>
      </section>
      {!!data.stores.length && (
        <section className="erp-panel">
          <div className="erp-row">
            <h3>
              {short(data.date)} 门店销售
              {(data.store_count || 0) > data.stores.length ? '（按单数前 30 家）' : ''}
            </h3>
            <span>{data.comparison}</span>
          </div>
          {data.stores.map((s, i) => (
            <div key={i} className="erp-store">
              <strong>{s.label}</strong>
              <span>
                {value('sales', s.sales)}{' '}
                <Change metric="sales" current={s.sales} previous={s.previous_sales} />
              </span>
              <span>
                {value('orders', s.orders)}{' '}
                <Change metric="orders" current={s.orders} previous={s.previous_orders} />
              </span>
              <span>已收款 {value('orders', s.paid)}</span>
            </div>
          ))}
        </section>
      )}
    </>
  )
}

export function SalesSnapshot({ id }: { id: string }) {
  const { data, error, busy, retry } = useLoad<
    Report & { end: string; supplemented?: boolean; revision?: { as_of: string; current: Point } | null }
  >('/insights/erp?report=' + id)
  if (busy) return <Spinner />
  if (error || !data) return <ErrorLine error={error || '本期销售快照暂不可用'} retry={retry} />
  const original = data.current
  const updated = data.revision?.current
  return (
    <div className="erp-board">
      <div className="erp-row erp-tools">
        <h2>{data.supplemented ? '销售补算' : '销售快照'} · 截至 {stamp(data.end)}</h2>
        <a href={'#insights/erp/' + data.date}>
          查看 {short(data.date)} 账本 <ChevronRight size={15} />
        </a>
      </div>
      <div className="erp-context">
        {data.supplemented && data.as_of
          ? '原报告出具时销售尚未同步完整，现按 ' + stamp(data.as_of) + ' 同步的账本补算。'
          : '本页保留原报告数据。'}
        {data.revision && '账本调整按原截止时间重算。'}
        {data.basis}
      </div>
      {data.revision && original && updated && (
        <section className="erp-alert erp-revision">
          <strong>账本有更新</strong> · {stamp(data.revision.as_of)} 同步
          {original.orders !== updated.orders && (
            <p>销售单从 {number(original.orders)} 单变为 {number(updated.orders)} 单</p>
          )}
          {original.sales !== updated.sales && (
            <p>
              销售额从 <span>{yuan(original.sales)}</span> 变为 <span>{yuan(updated.sales)}</span>
            </p>
          )}
          {original.paid !== updated.paid && (
            <p>标记已收款的单据从 {number(original.paid)} 单变为 {number(updated.paid)} 单</p>
          )}
        </section>
      )}
      <Ledger data={data} />
    </div>
  )
}

function useReport(date: string, days: number) {
  const path = '/insights/erp' + params({ days, date })
  const [snapshot, setSnapshot] = useState<{ path: string; data: Report }>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(true)
  const [analyzing, setAnalyzing] = useState(false)
  const [noteError, setNoteError] = useState('')
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    let loading = false
    let analyzed = ''
    setNoteError('')
    setAnalyzing(false)
    async function load() {
      if (loading) return
      loading = true
      setBusy(true)
      try {
        const result = await api<Report>(path, 'GET', undefined, controller.signal)
        if (controller.signal.aborted) return
        if (result.status === 'unavailable') setError(result.message || '暂时无法连接业务数据库')
        else {
          setSnapshot({ path, data: result })
          setError('')
          if (result.generated_at) setNoteError('')
          if (result.can_analyze && !result.generated_at && analyzed !== result.date) {
            analyzed = result.date
            setAnalyzing(true)
            try {
              const next = await api<Report>(
                '/insights/erp/notes',
                'POST',
                { days, date: result.date },
                controller.signal,
              )
              if (!controller.signal.aborted) setSnapshot({ path, data: next })
            } catch {
              if (!controller.signal.aborted) setNoteError('暂未取得 AI 解读。')
            }
          }
        }
      } catch {
        if (!controller.signal.aborted) setError('经营数据加载失败，请稍后重试。')
      } finally {
        loading = false
        if (!controller.signal.aborted) {
          setBusy(false)
          setAnalyzing(false)
        }
      }
    }
    load()
    const refresh = () => {
      if (!document.hidden) load()
    }
    const timer = date ? undefined : window.setInterval(refresh, 60000)
    if (!date) document.addEventListener('visibilitychange', refresh)
    return () => {
      controller.abort()
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', refresh)
    }
  }, [path, date, days, attempt])
  const data = snapshot?.path === path ? snapshot.data : undefined
  return { data, error, busy, analyzing, noteError, retry: () => setAttempt((n) => n + 1) }
}

type Controls = {
  date: string
  days: number
  detail: boolean
  setDate: (date: string) => void
  show: (detail: boolean) => void
}
function Content({
  date,
  days,
  detail,
  setDate,
  show,
  data,
  error,
  busy,
  analyzing,
  noteError,
  retry,
}: Controls & ReturnType<typeof useReport>) {
  if (!data)
    return (
      <>
        {detail && (
          <button onClick={() => show(false)}>
            <ArrowLeft size={15} /> 返回概况
          </button>
        )}
        <div className="erp-panel erp-state" role="status">
          {busy ? (
            '正在读取经营数据…'
          ) : (
            <>
              <h3>暂时无法读取经营数据</h3>
              <p>{error}</p>
              <button onClick={retry}>
                <RefreshCw size={16} /> 重新加载
              </button>
            </>
          )}
        </div>
      </>
    )
  const stale = !!error || data.status === 'stale'
  const empty = data.current?.sales == null && data.current?.orders == null
  const hasSeries = data.series.some((p) => p.sales != null || p.orders != null)
  return (
    <>
      <div className="erp-row erp-info">
        <span role="status" className={stale || empty ? 'erp-down' : 'erp-up'}>
          ● {stale ? '同步延迟' : empty ? '暂无记录' : date ? '历史数据' : '今日数据'}
          {data.as_of && ' · ' + stamp(data.as_of) + ' 同步'}
        </span>
        {detail ? (
          <button onClick={() => show(false)}>
            <ArrowLeft size={15} /> 返回概况
          </button>
        ) : (
          <button onClick={() => show(true)}>
            近 {days} 天明细 <ChevronRight size={15} />
          </button>
        )}
      </div>
      {stale && (
        <div className="erp-row erp-alert" role="alert">
          <span>{error || data.message || '同步延迟，正在展示上次数据。'}</span>
          <button disabled={busy} onClick={retry}>
            重新加载
          </button>
        </div>
      )}
      {empty && (
        <div className="erp-panel erp-state">
          <h3>{data.date} 暂无销售数据</h3>
          {!stale && data.message && <p>{data.message}</p>}
          {data.latest && data.latest !== data.date && (
            <button onClick={() => setDate(data.latest!)}>跳到最近有数据的日期 · {data.latest}</button>
          )}
        </div>
      )}
      {!error && data.can_analyze && !data.generated_at && (
        <div className="erp-row erp-context" role="status">
          <span>{analyzing ? '正在生成 AI 解读…' : noteError || '数据已更新，可重新分析。'}</span>
          {!analyzing && (
            <button disabled={busy} onClick={retry}>
              <Sparkles size={16} /> 更新 AI 建议
            </button>
          )}
        </div>
      )}
      {hasSeries &&
        (detail ? (
          <Ledger data={data} />
        ) : (
          <>
            <div className="erp-row erp-context">
              <strong>
                {data.as_of?.startsWith(data.date)
                  ? '当日截至 ' + stamp(data.as_of).slice(-5) + ' · 往日全天'
                  : '按单据日期 · 全天'}
              </strong>
              <span>{data.comparison}</span>
            </div>
            <div className="erp-grid">
              {(Object.keys(metrics) as Metric[]).map((metric) => {
                const current = data.current?.[metric] ?? null
                return (
                  <section key={metric} className="erp-panel">
                    <h3>{metrics[metric][0]}</h3>
                    <div className="erp-row erp-value">
                      <strong>{value(metric, current)}</strong>
                      <Change metric={metric} current={current} previous={data.previous?.[metric] ?? null} />
                    </div>
                    <Trend series={data.series} metric={metric} />
                    <Notes data={data} metric={metric} />
                  </section>
                )
              })}
            </div>
            <button className="erp-panel erp-more" onClick={() => show(true)}>
              查看销售单汇总与趋势明细 <ChevronRight size={16} />
            </button>
          </>
        ))}
      <div className="erp-basis">
        <strong>统计口径</strong>
        <p>{data.basis}</p>
        {data.generated_at && Object.values(data.notes).some((n) => n?.ai) && (
          <p>AI 解读生成于 {stamp(data.generated_at)}（北京时间）</p>
        )}
      </div>
    </>
  )
}

export default function ErpBoard({
  initialDate = '',
  detail = false,
}: {
  initialDate?: string
  detail?: boolean
}) {
  const [date, choose] = useState(initialDate === today() ? '' : initialDate)
  const [days, setDays] = useState(7)
  const [ledger, setLedger] = useState(detail)
  const report = useReport(date, days)
  const prior = report.data?.status === 'stale' && report.data.date !== today()
  function setDate(day: string) {
    choose(day === today() ? '' : day)
  }
  function show(open: boolean) {
    setLedger(open)
    window.scrollTo(0, 0)
  }
  return (
    <div className="erp-board">
      <div className="erp-row erp-tools">
        <div className="erp-row">
          <h2>{ledger ? '销售单汇总' : date ? '历史经营' : prior ? '最近汇总' : '今日经营'}</h2>
          <div className="erp-tabs">
            {[7, 30, 90].map((d) => (
              <button key={d} aria-pressed={days === d} onClick={() => setDays(d)}>
                近 {d} 天
              </button>
            ))}
          </div>
        </div>
        <div className="erp-row">
          <label>
            截至{' '}
            <input
              type="date"
              value={date || report.data?.date || today()}
              max={today()}
              aria-label="截止日期（北京时间）"
              onChange={(e) => {
                const day = e.target.value
                if (day && day <= today()) setDate(day)
              }}
            />
          </label>
          {date && <button onClick={() => setDate('')}>回到今天</button>}
        </div>
      </div>
      <Content
        key={date + days}
        {...report}
        date={date}
        days={days}
        detail={ledger}
        setDate={setDate}
        show={show}
      />
    </div>
  )
}
