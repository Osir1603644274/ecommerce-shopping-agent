import { useEffect, useState, useSyncExternalStore } from 'react'
import { ChevronDown, Server } from 'lucide-react'
import { api, errorMessage } from './lib/api'
import { observerSnapshot, subscribeObserver } from './lib/backendObserver'
import type { ObservedRequest } from './lib/backendObserver'
import './BackendObserver.css'
import { ExecutionGraph } from './ExecutionGraph'
import { requestExplanation } from './lib/explainExecution'
import type { ExecutionMetadata } from './ExecutionDetail'
import { requestJourney } from './lib/requestJourney'

type Event = ExecutionMetadata & { kind: string; name: string; outcome: string; durationMs: number; affectedRows: number | null }
type Call = ExecutionMetadata & { method: string; path: string; status: number; traceId: string | null;
  detail: { events: Event[]; droppedEvents: number } | null }
type Trace = { calls: Call[]; scope: string }

type ObserverProps = {
  csrf: string
  loggedIn: boolean
  recording: boolean
  onRecordingChange: (enabled: boolean) => void
}

function RequestTrace({ csrf, request }: { csrf: string; request: ObservedRequest }) {
  const [data, setData] = useState<Trace | null>(null)
  const [error, setError] = useState('')
  const [callIndex, setCallIndex] = useState(0)
  const { ticket } = request
  useEffect(() => {
    if (!ticket) return
    const controller = new AbortController()
    api('/backend-traces/' + encodeURIComponent(ticket), { signal: controller.signal, headers: { 'X-CSRF-Token': csrf } })
      .then(value => {
        if (controller.signal.aborted) return
        const trace = value as Trace | null
        if (!trace || !Array.isArray(trace.calls) || trace.calls.some(call => !call || typeof call.path !== 'string'
          || typeof call.method !== 'string' || (call.detail != null && !Array.isArray(call.detail.events))))
          throw new Error('后端记录格式不完整，无法绘制可靠的流程。')
        setData(trace)
      })
      .catch(e => { if (!controller.signal.aborted) setError(errorMessage(e)) })
    return () => controller.abort()
  }, [ticket, csrf])
  const journey = data && requestJourney(data.calls, request.path)
  return <>
      <details className="backend-technical"><summary>查看页面请求</summary>
        <p>这个接口由上方操作触发，用于把需求交给服务端。</p>
        <code>{request.method} {request.path}</code>
        <p>返回状态 {request.status || '未收到回复'} · 用时 {Math.round(request.durationMs)} ms</p>
        {request.cause?.code && <code>{request.cause.code}</code>}
      </details>
      {!ticket && <p>这次操作未收到 Java 追踪回执。记录可能未启用，或请求未返回。</p>}
      {error && <p role="alert">记录暂不可用或已过期：{error}</p>}
      {ticket && !data && !error && <p role="status">读取本次后端记录…</p>}
      {data && <>
        <details className="backend-technical"><summary>记录范围</summary><p>{data.scope}</p></details>
        {!data.calls.length && <p>本次没有捕获到已接入的同步 Java 调用；这不代表整个后台没有动作。</p>}
        {journey && data.calls.length > 1 && <nav className="backend-journey" aria-label="这次点击涉及的后台环节">
          <h3>一次操作，分几个环节完成</h3>
          <p>{journey.explanation}</p>
          <ol>{journey.notes.map((note, i) => <li key={i}>
            <button type="button" aria-pressed={callIndex === i} onClick={() => setCallIndex(i)}><span>{i + 1}</span>{note.title}
              <small>{data.calls[i].status === 0 ? '回复未确认' : data.calls[i].status >= 400 ? '请求未完成' : '已收到回复'}</small></button>
          </li>)}</ol><p>编号是调用记录的展示顺序，不表示每个环节一定串行执行。</p>
        </nav>}
        {journey && data.calls.slice(callIndex, callIndex + 1).map(call => <article key={callIndex} className="backend-call">
          <h3>{journey.notes[callIndex].title}</h3>
          <p>{journey.notes[callIndex].why}</p>
          <details className="backend-technical"><summary>接口与传入数据</summary>
            <p>Agent 为这次页面请求调用了下面的 Java 接口。</p><code>{call.method} {call.path}</code>
            <p>返回状态：{call.status || '未收到回复'}</p><pre>{JSON.stringify(call.input ?? {}, null, 2)}</pre>
          </details>
          {!call.detail ? <p>Java 未提供详情或记录已过期。</p> : <>
            {call.detail.droppedEvents > 0 && <p>记录已截断，图中只展示已保存的部分。</p>}
            <ExecutionGraph key={call.traceId ?? callIndex} events={call.detail.events} />
          </>}
        </article>)}
      </>}
  </>
}

export function BackendObserver({ csrf, loggedIn, recording, onRecordingChange, scope }: ObserverProps & { scope?: number | null }) {
  const [selected, setSelected] = useState<number | null>(null)
  const allRequests = useSyncExternalStore(subscribeObserver, observerSnapshot)
  const inTransaction = scope !== undefined
  const requests = inTransaction
    ? allRequests.filter(request => scope !== null && request.cause?.transactionScope === scope).toReversed()
    : allRequests
  const active = requests.find(request => request.id === selected) ?? (inTransaction ? requests.at(-1) : undefined)
  return <section id={inTransaction ? undefined : 'backend-observer'} className="backend-observer"
    aria-label={inTransaction ? '本次交易 Java 执行详情' : 'Java 后端执行详情'}>
    <label>
      <input type="checkbox" checked={recording} disabled={!loggedIn} onChange={event => {
        onRecordingChange(event.target.checked)
        setSelected(null)
      }} />
      记录 Java 后端执行详情
    </label>
    {!loggedIn && <small>登录后查看自己当前会话的 Java 请求。</small>}
    {loggedIn && !recording && <p>启用后开始记录接下来的操作。</p>}
    {recording && loggedIn && <>
      {requests.length === 0 && <p>{inTransaction
        ? '当前页面还没有这次交易的调用记录。'
        : '现在点击订单、收藏或优惠与抢购中的操作，记录会出现在这里。'}</p>}
      {requests.length > 0 && <div className="backend-request-list">{requests.map(request => <button
        key={request.id} type="button" className="button secondary"
        aria-pressed={active?.id === request.id} onClick={() => setSelected(request.id)}>
        {request.cause?.label ?? requestExplanation(request.path, request.method)}
        <small>{!inTransaction && (request.cause?.trigger === 'user' ? '你的操作 · ' : request.cause ? '页面自动请求 · ' : '页面请求 · ')}
          {request.status === 0 ? '未收到回复' : request.status < 400 ? '已收到回复' : '请求未完成'}
          {inTransaction && ` · ${Math.round(request.durationMs)} ms`}
        </small>
      </button>)}</div>}
      {active && <RequestTrace key={active.id} csrf={csrf} request={active} />}
    </>}
  </section>
}

export function TransactionBackendObserver(props: ObserverProps & { scope: number | null }) {
  const [open, setOpen] = useState(false)
  return <details className="transaction-java-details" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>
      <Server size={16} aria-hidden="true" />
      本次交易 Java 调用
      <ChevronDown size={16} aria-hidden="true" className="transaction-java-chevron" />
    </summary>
    {open && <BackendObserver key={props.scope} {...props} />}
  </details>
}
