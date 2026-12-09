import { useEffect, useState } from 'react'
import { Activity, RefreshCw, Server } from 'lucide-react'
import { api, errorMessage } from './lib/api'
import { ExecutionGraph, type BackendEvent } from './ExecutionGraph'
import './SearchDiagnostics.css'
import { RetrievalTimings, type RetrievalStep } from './RetrievalTimings'

type Call = { method: string; path: string; status: number; serviceInstance?: string; durationMs?: number;
  batchId?: string; outcome?: string; traceId?: string; detail: { events: BackendEvent[]; droppedEvents: number } | null }
type QuoteEvent = { at_utc: string; batchId?: string; count: number; stage?: string; lastStage?: string; reason?: string; elapsedMs?: number; status?: number; purchasable?: number }
const quoteStage: Record<string,string> = { queued:'等待处理', source_verification:'核验来源', source_verified:'来源已核验',
  http_dispatch:'发出报价请求', http_returned:'收到报价响应', finished:'完成', failed:'失败', cancelled:'取消' }
type Diagnostics = { quoteEvents?: QuoteEvent[]; retrievalSteps?: RetrievalStep[]; jobId: string; wallSeconds?: number; java: { calls: Call[]; totalCalls?: number;
  failedCalls?: number; droppedCalls?: number; sumCallDurationMs?: number; scope: string } }
type Health = { checkedAt: number; instances: { instance: string; status: string; latencyMs: number }[]; scope: string;
  model?: { status: string; modelLoads: Record<string, number> } }

export function SearchDiagnostics({ csrf, jobId, initiallyOpen=false }: { csrf: string; jobId: string | null; initiallyOpen?: boolean }) {
  const [open, setOpen] = useState(initiallyOpen), [revision, setRevision] = useState(0)
  const [data, setData] = useState<Diagnostics | null>(null), [health, setHealth] = useState<Health | null>(null)
  const [error, setError] = useState(''), [selected, setSelected] = useState(0), [loading, setLoading] = useState(false)
  const [detailsPending, setDetailsPending] = useState(false)
  useEffect(() => { setData(null); setHealth(null); setSelected(0); setError('') }, [jobId, csrf])
  useEffect(() => {
    if (!open || !csrf) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    setLoading(true); setError('')
    const options = { headers: { 'X-CSRF-Token': csrf }, signal: controller.signal }
    async function readDiagnostics(attempt = 0): Promise<void> {
      const value = await api('/search-agent-v2/diagnostics/' + jobId, options) as Diagnostics
      if (controller.signal.aborted) return
      setData(value)
      const firstDetail = value.java.calls.findIndex(call => call.detail)
      if (firstDetail >= 0) setSelected(previous => value.java.calls[previous]?.detail ? previous : firstDetail)
      const pending = attempt < 16 && (value.java.totalCalls == null || ((value.java.totalCalls ?? 0) > 0 && firstDetail < 0))
      setDetailsPending(pending)
      if (pending) timer = setTimeout(() => {
        void readDiagnostics(attempt + 1).catch(e => {
          if (!controller.signal.aborted) { setError(errorMessage(e)); setDetailsPending(false) }
        })
      }, 500)
    }
    void Promise.all([
      api('/search-agent-v2/system/health', options).then(v => { if (!controller.signal.aborted) setHealth(v as Health) }),
      jobId ? readDiagnostics() : Promise.resolve(),
    ]).catch(e => { if (!controller.signal.aborted) setError(errorMessage(e)) })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => { controller.abort(); clearTimeout(timer) }
  }, [open, csrf, jobId, revision])
  const call = data?.java.calls[selected]
  const observed = data?.java.calls.filter(c => c.detail)
  const sql = observed?.length ? observed.reduce((n, c) => n + (c.detail?.events.filter(e => e.kind === 'sql').length ?? 0), 0) : null
  return <details className="search-diagnostics" open={open} onToggle={e => setOpen(e.currentTarget.open)}>
    <summary><Server size={15} /> 本轮检索与报价 <span>分步耗时 · Java 调用链</span></summary>
    {open && <div className="diagnostics-content">
      <header><div><h3>这轮请求，后端做了什么</h3><p>查看真实请求、SQL、缓存和事务记录。</p></div>
        <button type="button" disabled={loading} onClick={() => setRevision(v => v + 1)}><RefreshCw size={14} />{loading ? '读取中' : '刷新'}</button></header>
      {error && <p role="alert" className="diagnostics-error">{error}</p>}
      <div className="diagnostics-metrics">
        <div><span>本轮总耗时</span><strong>{data?.wallSeconds != null ? data.wallSeconds.toFixed(2) + 's' : '—'}</strong></div>
        <div><span>Java 请求</span><strong>{data?.java.totalCalls ?? '—'}</strong></div>
        <div><span>请求失败</span><strong>{data?.java.failedCalls ?? '—'}</strong></div>
        <div><span>采样 SQL</span><strong>{sql ?? '—'}</strong></div>
      </div>
      <RetrievalTimings steps={data?.retrievalSteps} />
      {Boolean(data?.quoteEvents?.length) && <details><summary>报价批次记录</summary>
        <ol>{data?.quoteEvents?.map((event,i) => <li key={i}>{new Date(event.at_utc).toLocaleTimeString()} · {event.batchId?.slice(0,8)} · {event.count} 件{event.elapsedMs != null && ` · +${event.elapsedMs} ms`} · {quoteStage[event.stage ?? ''] ?? '未发出（本轮时间已用完）'}
          {event.status != null && ` · HTTP ${event.status}`}{event.purchasable != null && ` · 可购 ${event.purchasable} 件`}
          {event.lastStage && '（最后阶段：'+(quoteStage[event.lastStage] ?? event.lastStage)+'）'}</li>)}</ol>
      </details>}
      <h4><Activity size={14} /> 实例状态 <small>{health ? new Date(health.checkedAt * 1000).toLocaleTimeString() : ''}</small></h4>
      <div className="diagnostics-instances">{health?.instances.map(row => <div key={row.instance}>
        <i className={row.status === 'UP' ? 'up' : 'down'} /><span>{row.instance}</span><strong>{row.status}</strong><small>{row.latencyMs}ms</small>
      </div>)}</div>
      {health?.model && <p>模型状态：{health.model.status === 'ready' ? '预热完成' : health.model.status === 'warming' ? '正在预热' : health.model.status === 'failed' ? '预热失败' : '按需加载'}
        {Object.keys(health.model.modelLoads).length > 0 && ' · 当前进程加载次数：' + Object.entries(health.model.modelLoads).map(([name, count]) => `${name} ${count}`).join('，')}</p>}
      {data?.java.calls.length ? <>
        <h4>本轮 Java 调用</h4>
        <div className="diagnostics-table"><table><thead><tr><th>接口</th><th>实例</th><th>状态</th><th>耗时</th></tr></thead><tbody>
          {data.java.calls.map((row, i) => <tr key={i} aria-selected={i === selected}>
            <td><button type="button" onClick={() => setSelected(i)}>{row.method} {row.path}</button></td>
            <td>{row.serviceInstance ?? '未返回'}</td><td>{row.outcome === 'cancelled' ? '已取消' : row.status || '未确认'}</td><td>{row.durationMs ?? '—'}ms</td>
          </tr>)}
        </tbody></table></div>
        {call?.detail ? <div className="diagnostics-graph"><p>{call.method} {call.path} · {call.serviceInstance}</p>
          <ExecutionGraph key={call.traceId ?? selected} events={call.detail.events} />
          {call.detail.droppedEvents > 0 && <p>此调用有 {call.detail.droppedEvents} 条事件未纳入采样。</p>}
        </div> : <p>{detailsPending ? 'Java 内部详情正在整理，将自动刷新…' : '此调用没有可读取的 Java 内部详情。'}</p>}
      </> : <p>{loading ? '正在读取后端记录…' : '本轮没有已保存的 Java 调用。问候等直接回答通常无需查询商品。'}</p>}
      {(data?.java.droppedCalls ?? 0) > 0 && <p>另有 {data?.java.droppedCalls} 次调用仅计入汇总。</p>}
      <footer>{data?.java.scope}<br />{health?.scope}</footer>
    </div>}
  </details>
}
