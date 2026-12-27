import { useEffect, useRef, useState } from 'react'
import {
  ArrowLeft,
  ArrowUp,
  ArrowUpRight,
  ChevronRight,
  Clapperboard,
  Clock3,
  FileText,
  MessageSquare,
  Sparkles,
} from 'lucide-react'
import { api, errorText } from './api'
import { Empty, ErrorLine, Spinner, useLoad } from './ui'
import './business-report.css'

type Forecast = {
  low: number
  high: number
  point?: number
  actual: number | null
  method: string
  series: { at: string; value: number }[]
}
type OrderRevision = { original: number; orders: number; as_of: string }
type Report = {
  id: number
  start: string
  end: string
  generated_at: string
  next_at: string
  retrospective: boolean
  ai: boolean
  title: string
  summary: string
  advice: string
  media: string
  erp_status: string
  supplement?: { as_of: string; orders: number; period_orders: number | null }
  period_revision?: OrderRevision
  actual_revision?: OrderRevision
  forecast: Forecast | null
  forecast_note?: string
  actual: number | null
  suggestions: string[]
  erp_date: string | null
  media_date: string
  media_hour: number
}
type Message = { role: 'user' | 'assistant'; content: string; created_at: string }
type ResponseData = {
  report: Report | null
  history: Report[]
  messages: Message[]
  can_chat: boolean
  message: string
}

// All timestamps are supplied in Beijing time.
const time = (at: string) => at.slice(11, 16)
const stamp = (at: string) => at.slice(5, 10).replace('-', '月') + '日 ' + time(at)
const period = (r: Report) => time(r.end) + '–' + time(r.next_at)
const range = (f: Forecast) => (f.low === f.high ? f.low : f.low + '–' + f.high) + ' 单'

function comparison(f: Forecast, actual: number) {
  if (actual < f.low) return '低于下限 ' + (f.low - actual) + ' 单'
  if (actual > f.high) return '高于上限 ' + (actual - f.high) + ' 单'
  return '在区间内'
}

function activity(r: Report) {
  const update = r.period_revision
  if (!update) return r.media
  return r.media + '\n' + stamp(update.as_of) + ' 同步后，本时段新增单量更新为 ' + update.orders + ' 单。'
}

function Sources({ r }: { r: Report }) {
  return (
    <div className="br-sources">
      {r.erp_date && (
        <a href={'#insights/snapshot/' + r.id}>
          <FileText size={16} />
          销售单明细
          <ChevronRight size={14} />
        </a>
      )}
      <a href={`#insights/media/${r.media_date}/${r.media_hour}/2h/${r.id}`}>
        <Clapperboard size={16} />
        素材与成片来源
        <ChevronRight size={14} />
      </a>
    </div>
  )
}

function Trend({ f, next, replayed }: { f: Forecast; next: string; replayed: boolean }) {
  const recent = f.series.slice(-4)
  if (!recent.length) return null
  const top = Math.max(1, f.high, f.actual ?? 0, ...recent.map((p) => p.value))
  const y = (v: number) => 100 - (v / top) * 85
  const x = (i: number) => (100 * i) / recent.length
  const last = recent.length - 1
  const points = recent.map((p, i) => x(i) + ',' + y(p.value))
  const estimate = f.point ?? (f.low + f.high) / 2
  const forecastLines = f.actual == null || f.low === f.high ? [estimate] : [f.low, f.high]
  if (f.actual != null) points.push('100,' + y(f.actual))
  return (
    <figure className="br-trend">
      <figcaption>
        <span>{f.point == null ? '实际' : '单量'}</span>
        <span>{replayed ? '回算' : '预测'}{f.actual != null && '区间'}</span>
        <small>每 2 小时新增单数</small>
      </figcaption>
      <div className="br-plot">
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
          <line x1={x(last)} x2={x(last)} y2="100" stroke="#adb6ca" strokeDasharray="3 3" />
          <polygon points={points[last] + ' 100,' + y(f.low) + ' 100,' + y(f.high)} fill="#dce7ff" />
          <polyline points={points.join(' ')} stroke="currentColor" fill="none" strokeWidth="2" />
          {forecastLines.map((value) => (
            <line
              key={value}
              x1={x(last)}
              y1={y(recent[last].value)}
              x2="100"
              y2={y(value)}
              stroke="currentColor"
              strokeWidth={f.actual == null ? 2 : 1}
              strokeDasharray="5 4"
            />
          ))}
        </svg>
        {recent.map(({ at, value }, i) => (
          <span key={at} style={{ left: x(i) + '%' }}>
            <b style={{ top: y(value) + '%' }}>{value}</b>
            <em>{time(at)}</em>
          </span>
        ))}
        <span style={{ left: '100%' }}>
          {f.actual == null ? (
            <b style={{ top: y(estimate) + '%' }} aria-label={(replayed ? '回算' : '预测') + range(f)}>
              {f.point}
            </b>
          ) : (
            <b style={{ top: y(f.actual) + '%' }} aria-label={'实际新增 ' + f.actual + ' 单'}>
              {f.actual}
            </b>
          )}
          <em>{time(next)}</em>
        </span>
      </div>
    </figure>
  )
}

function Brief({
  r,
  history,
  chat,
  latest,
  canChat,
}: {
  r: Report
  history: () => void
  chat: () => void
  latest: boolean
  canChat: boolean
}) {
  const f = r.forecast
  return (
    <div className="br-brief">
      <section>
        <h2>
          <Sparkles size={20} />
          {r.ai ? '本期摘要' : '本期统计'}
        </h2>
        <h3>{r.title}</h3>
        {r.summary && <p>{r.summary}</p>}
        {r.advice && (
          <p>
            <b>AI 建议　</b>
            {r.advice}
          </p>
        )}
        {r.media && <p className="br-media">{activity(r)}</p>}
        {r.erp_status && <small>{r.erp_status.replace('最近同步', '报告取数时间')}</small>}
        {r.supplement && (
          <p>
            <b>销售补算　</b>
            {r.supplement.period_orders != null && `本期新增 ${r.supplement.period_orders} 单，`}
            {stamp(r.start).slice(0, 6)} 累计 {r.supplement.orders} 单。
            <br />
            <small>按 {stamp(r.supplement.as_of)} 同步的账本计算，保留原报告。</small>
          </p>
        )}
        <Sources r={r} />
      </section>
      <section>
        <div className="br-row">
          <h2>{r.retrospective ? '复盘对照时段' : latest ? '未来两小时' : '当期预测'}</h2>
          <small>{period(r)}</small>
        </div>
        {f ? (
          <>
            <div className="br-estimate">
              <strong>{range(f)}</strong>
              {f.point != null
                ? (r.retrospective ? '回算约 ' : '预计新增约 ') + f.point + ' 单'
                : r.retrospective ? '回算新增销售单' : '预计新增销售单'}
            </div>
            <Trend f={f} next={r.next_at} replayed={r.retrospective} />
            <p>
              {f.point != null && (f.actual == null
                ? '实线为当时已入账单量。'
                : '末点为实际新增，此前各点为当时已入账单量。')}
              {f.method}
            </p>
          </>
        ) : (
          <p>
            {r.forecast_note || (r.supplement
              ? '出报告时销售尚未同步完整，本期未提供预测。'
              : !r.erp_date
                ? '暂无可用于预测的销售单数据。'
                : !r.ai
                  ? '智能分析暂未完成，本期只显示统计数据。'
                  : '本期没有足够依据给出预测范围。')}
          </p>
        )}
        {r.actual != null && (
          <p>
            <b>实际新增 {r.actual} 单</b>
            {f && ' · ' + comparison(f, r.actual)}
          </p>
        )}
        {r.actual_revision && (
          <small>
            {time(r.next_at)} 报告为 {r.actual_revision.original} 单 · 账本同步于 {stamp(r.actual_revision.as_of)}
          </small>
        )}
        <div className="br-row">
          <small>
            {r.retrospective ? '历史数据复盘' : latest ? '下期截至 ' + time(r.next_at) : '历史报告'}
          </small>
          <button onClick={history}>
            历史分析 <ChevronRight size={16} />
          </button>
        </div>
      </section>
      <button className="br-open" onClick={chat} disabled={!canChat}>
        <MessageSquare size={20} />
        {canChat ? '继续追问' : '智能追问暂未连接'}
      </button>
    </div>
  )
}

function Conversation({
  r,
  data,
  open,
  retry,
}: {
  r: Report
  data: ResponseData
  open: boolean
  retry: () => void
}) {
  const [messages, setMessages] = useState(data.messages)
  useEffect(() => setMessages(data.messages), [data.messages])
  const [question, setQuestion] = useState('')
  const [sending, setSending] = useState(false)
  const [error, setError] = useState('')
  const log = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (log.current) log.current.scrollTop = log.current.scrollHeight
  }, [messages, sending, open])
  async function ask(input: string) {
    const text = input.trim()
    if (!data.can_chat || sending || !text) return
    setError('')
    setQuestion(text)
    setSending(true)
    try {
      const result = await api<{ messages: Message[] }>('/insights/chat', 'POST', {
        report_id: r.id,
        question: text,
      })
      setMessages(result.messages)
      setQuestion('')
    } catch (e) {
      setError(errorText(e))
    } finally {
      setSending(false)
    }
  }
  const suggestions = r.suggestions.filter((s) => !messages.some((m) => m.role === 'user' && m.content === s))
  return (
    <section className="br-chat" aria-label="继续追问">
      <div className="br-row">
        <h2>
          <MessageSquare size={22} />
          继续追问
        </h2>
        <small>基于 {time(r.end)} 的报告</small>
      </div>
      <div className="br-log" ref={log} role="log" aria-label="本期对话">
        {!messages.length && !sending && (
          <div className="br-answer">
            <Sparkles size={20} />
            <p>
              <b>{stamp(r.end)} · 本期数据</b>
              <br />
              {activity(r)}
            </p>
            <Sources r={r} />
          </div>
        )}
        {messages.map((m, i) =>
          m.role === 'user' ? (
            <p key={i} className="br-user">
              {m.content}
            </p>
          ) : (
            <div key={i} className="br-answer">
              <Sparkles size={20} />
              <p>{m.content}</p>
              <Sources r={r} />
            </div>
          ),
        )}
        {sending && (
          <>
            <p className="br-user">{question}</p>
            <p role="status">正在分析…</p>
          </>
        )}
      </div>
      {data.can_chat && !question && suggestions.length > 0 && (
        <div className="br-suggestions">
          <small>可以继续问</small>
          {suggestions.slice(0, 2).map((s) => (
            <button key={s} onClick={() => ask(s)}>
              <span>{s}</span>
              <ArrowUpRight size={18} />
            </button>
          ))}
        </div>
      )}
      {!data.can_chat && <ErrorLine error={data.message || '追问暂不可用'} retry={retry} />}
      <ErrorLine error={error} retry={() => ask(question)} />
      <form
        onSubmit={(e) => {
          e.preventDefault()
          ask(question)
        }}
      >
        <textarea
          aria-label="继续提问"
          rows={1}
          maxLength={1000}
          value={question}
          readOnly={sending || !data.can_chat}
          disabled={!data.can_chat}
          placeholder="继续提问…"
          onChange={(e) => {
            setError('')
            setQuestion(e.target.value)
          }}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing && e.keyCode !== 229) {
              e.preventDefault()
              ask(question)
            }
          }}
        />
        <button aria-label="发送问题" disabled={!data.can_chat || sending || !question.trim()}>
          <ArrowUp size={22} />
        </button>
      </form>
    </section>
  )
}

function Archive({ items, select }: { items: Report[]; select: (id: number) => void }) {
  return (
    <div className="br-archive">
      {items.map((r, i) => {
        const f = r.forecast
        return (
          <button key={r.id} onClick={() => select(r.id)}>
            <span className="br-entry">
              <strong>
                <Clock3 size={17} />
                截至 {stamp(r.end)}
                {!i && <small>本期</small>}
              </strong>
              <b>{r.title}</b>
              <small>
                {stamp(r.generated_at)} 生成{r.retrospective && ' · 历史复盘'}
              </small>
            </span>
            <span className="br-result">
              <span>
                <small>对应时段</small>
                {period(r)}
              </span>
              <span>
                <small>{r.retrospective ? '回算新增' : '预测新增'}</small>
                <strong>{f ? range(f) : '暂无预测'}</strong>
              </span>
              <span>
                <small>实际新增</small>
                {r.actual != null ? (
                  r.actual + ' 单'
                ) : (
                  <small>{f && !r.retrospective ? '等待更新' : '暂无数据'}</small>
                )}
              </span>
            </span>
            <ChevronRight size={17} />
          </button>
        )
      })}
      <small>时段结束后按最新账本显示实际单量，后续补录和改单会更新结果。历史回算仅供参考。</small>
    </div>
  )
}

export default function BusinessReport({ initialId: id }: { initialId?: number }) {
  const [view, setView] = useState<'brief' | 'chat' | 'history'>('brief')
  const { data, busy, error, retry } = useLoad<ResponseData>(
    '/insights/report' + (id === undefined ? '' : '?id=' + id),
  )
  const r = data?.report
  const switching = r && r.id !== (id ?? data?.history[0]?.id ?? r.id)
  const archive = view === 'history'
  const chat = view === 'chat'
  const latest = id === undefined || id === data?.history[0]?.id
  const latestEnd = data?.history[0]?.end || ''
  const [hasNewReport, setHasNewReport] = useState(false)
  useEffect(() => {
    if (!latestEnd) return
    const controller = new AbortController()
    async function check() {
      if (document.hidden || Date.now() < Date.parse(latestEnd) + 7200000) return
      try {
        const overview = await api<{ latest: string }>(
          '/insights/overview',
          'GET',
          undefined,
          controller.signal,
        )
        if (!controller.signal.aborted && overview.latest > latestEnd) setHasNewReport(true)
      } catch {
        // Keep the opened conversation available during a network interruption.
      }
    }
    const timer = window.setInterval(check, 60000)
    document.addEventListener('visibilitychange', check)
    return () => {
      controller.abort()
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', check)
    }
  }, [latestEnd])
  function show(page: typeof view, reportId?: number) {
    if (reportId !== undefined && reportId !== id) {
      location.hash = 'analysis/' + reportId
      return
    }
    setView(page)
    window.scrollTo(0, 0)
  }
  function current() {
    if (id !== undefined) {
      location.hash = 'analysis'
      return
    }
    show('brief')
    if (hasNewReport) {
      setHasNewReport(false)
      retry()
    }
  }
  return (
    <div className={'br-page br-view-' + view}>
      <header>
        <div className="br-row">
          <h1>
            {archive || chat || !latest ? (
              <button
                aria-label="返回"
                onClick={() => show(!latest && !archive && !chat ? 'history' : 'brief')}
              >
                <ArrowLeft />
              </button>
            ) : (
              <a aria-label="返回工作台" href="#home">
                <ArrowLeft />
              </a>
            )}
            {archive ? (
              '历史分析'
            ) : (
              <>
                <span>{r?.ai === false ? '经营分析' : 'AI 经营分析'}</span>
                {chat && <span className="br-only-chat">继续追问</span>}
              </>
            )}
          </h1>
          {archive ? (
            <button onClick={current}>返回本期</button>
          ) : (
            <>
              {chat && (
                <button className="br-only-chat" onClick={() => show('brief')}>
                  查看本期分析
                </button>
              )}
              {!latest && <button onClick={current}>返回本期</button>}
              <a href="#insights/erp">数据看板</a>
              {r && (
                <button className="br-desktop" onClick={() => show('history')}>
                  历史分析
                  <ChevronRight size={16} />
                </button>
              )}
            </>
          )}
        </div>
        {r && !switching && !archive && (
          <small>
            截至 {stamp(r.end)} ·{' '}
            {r.generated_at.slice(0, 10) === r.end.slice(0, 10)
              ? time(r.generated_at)
              : stamp(r.generated_at)}{' '}
            生成{r.retrospective ? ' · 历史复盘' : ' · 每 2 小时更新'}
          </small>
        )}
        {archive && <small>每 2 小时更新 · 预测与实际分开展示</small>}
      </header>
      {hasNewReport && (
        <button className="secondary" onClick={current}>
          有新一期报告，点击查看 <ChevronRight size={16} />
        </button>
      )}
      {error && <ErrorLine error={error} retry={retry} />}
      {(busy || switching) && !error && <Spinner />}
      {data &&
        (!r ? (
          <Empty title={data.message || '暂无经营分析'}>
            <button onClick={retry}>重新加载</button>
          </Empty>
        ) : (
          <>
            {archive && <Archive items={data.history} select={(n) => show('brief', n)} />}
            <div className="br-grid" hidden={archive || !!switching}>
              <Brief
                r={r}
                latest={latest}
                canChat={data.can_chat}
                history={() => show('history')}
                chat={() => show('chat')}
              />
              <Conversation key={r.id} r={r} data={data} open={chat} retry={retry} />
            </div>
          </>
        ))}
    </div>
  )
}
