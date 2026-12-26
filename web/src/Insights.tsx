import { useEffect, useState } from 'react'
import { ArrowLeft, ArrowRight, ChartNoAxesCombined, ChevronRight, Database, Sparkles } from 'lucide-react'
import { useApp, useLoad } from './ui'
import MediaBoard from './MediaBoard'
import ErpBoard, { SalesSnapshot } from './ErpBoard'
import './insights.css'

type Headlines = {
  latest: string | null
  generated_at: string | null
  title: string
  ai: boolean
  erp_status: 'live' | 'unavailable' | 'stale' | 'quiet'
  erp_stamp: string | null
}

function useClock() {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const refresh = () => {
      if (!document.hidden) setNow(Date.now())
    }
    const timer = window.setInterval(refresh, 60000)
    document.addEventListener('visibilitychange', refresh)
    return () => {
      clearInterval(timer)
      document.removeEventListener('visibilitychange', refresh)
    }
  }, [])
  return now
}
const clock = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
})

export function ManagementLinks() {
  const now = useClock()
  const { version } = useApp()
  const { data } = useLoad<Headlines>('/insights/overview', version + Math.floor(now / 60000))
  return (
    <section className="fy-dash-links" aria-label="管理看板与分析">
      <div className="panel">
        <div className="section-head">
          <h2>数据看板</h2>
          <small>{clock.format(now)}</small>
        </div>
        <div className="fy-shortcuts">
          <a href="#insights/media">
            <ChartNoAxesCombined size={20} />
            <b>视频与素材</b>
            <ChevronRight size={16} />
            <small>查看员工上传与成片</small>
          </a>
          <a href="#insights/erp">
            <Database size={20} />
            <b>数据库概况</b>
            <ChevronRight size={16} />
            <small>
              {data?.erp_status === 'stale'
                ? '查看上次同步的数据'
                : data?.erp_status === 'quiet'
                  ? '查看历史销售记录'
                  : data?.erp_status === 'unavailable'
                    ? '查看同步状态'
                    : '查看经营趋势'}
            </small>
          </a>
        </div>
      </div>
      <a href="#analysis" className="panel fy-report-entry">
        <div className="section-head">
          <h2>
            <Sparkles size={20} /> AI 经营分析
          </h2>
          <small>每 2 小时更新</small>
        </div>
        <strong>{data?.title || '查看经营简报和历史分析'}</strong>
        <div className="fy-report-foot">
          <small>{data?.latest ? '截至 ' + clock.format(new Date(data.latest)) : '按北京时间统计'}</small>
          <b>
            {data?.ai ? '查看分析与追问' : '查看统计与历史'} <ArrowRight size={16} />
          </b>
        </div>
      </a>
    </section>
  )
}

export function DataBoard({ path }: { path: string }) {
  const now = useClock()
  const [, section, dateArg, hourArg, span, sourceId] = path.split('/')
  const snapshot = section === 'snapshot' && /^\d+$/.test(dateArg)
  const reportId = snapshot ? dateArg : span === '2h' && /^\d+$/.test(sourceId) ? sourceId : ''
  const isErp = section === 'erp' || section === 'ledger' || snapshot
  const date = /^\d{4}-\d{2}-\d{2}$/.test(dateArg || '') ? dateArg : undefined
  const hour = /^(?:[0-9]|1[0-9]|2[0-3])$/.test(hourArg || '') ? Number(hourArg) : undefined
  return (
    <div className="fy-dash">
      <header>
        <div className="titlebar">
          <h1>
            <a href="#home" aria-label="返回工作台">
              <ArrowLeft size={24} />
            </a>
            数据看板
          </h1>
          <a href={reportId ? '#analysis/' + reportId : '#analysis'} className="primary">
            <Sparkles size={18} />
            {reportId ? '返回该期报告' : 'AI 经营分析'}
          </a>
        </div>
        <div className="fy-dash-tabs">
          <a href="#insights/media" aria-current={!isErp ? 'page' : undefined}>
            视频与素材
          </a>
          <a href="#insights/erp" aria-current={isErp ? 'page' : undefined}>
            数据库概况
          </a>
          <small>{clock.format(now)}</small>
        </div>
      </header>
      {snapshot ? (
        <SalesSnapshot key={path} id={dateArg} />
      ) : isErp ? (
        <ErpBoard key={path} initialDate={date} detail={section === 'ledger'} />
      ) : (
        <MediaBoard key={path} initialDate={date} initialHour={hour} twoHours={span === '2h'} />
      )}
    </div>
  )
}
