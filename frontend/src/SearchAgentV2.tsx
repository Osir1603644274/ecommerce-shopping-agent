import type { Product, Snapshot, Replay, V2Selection, V2Action, V2Conversation } from './lib/searchAgentView'
export type { V2Selection, V2Action, V2Conversation } from './lib/searchAgentView'
import { requirements, phaseLabel } from './lib/searchAgentView'
import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import {
  ArrowUp,
  ArrowDown,
  Pause,
  Play,
  Search,
  Plus,
  Square,
  SquarePen,
} from 'lucide-react'
import { api, errorMessage, isSessionError } from './lib/api'
import { readTurnEvents, turnRetryDelay } from './lib/searchAgentStream'
import { MessageBody } from './DeferredMessageBody'
import { TurnHistory } from './TurnHistory'
import type { GuideMessage } from './lib/searchAgentView'
import './SearchAgentV2.css'

const GuideSupport = lazy(() => import('./GuideSupport').then(module => ({ default: module.GuideSupport })))
const AgentInspector = lazy(() => import('./AgentInspector').then(module => ({ default: module.AgentInspector })))

type Props = {
  csrf: string
  onBusy: (value: boolean) => void
  conversationId?: string
  blocked: boolean
  onSelect: (value: V2Selection) => Promise<unknown>
  onInvalidate: () => void
  onExpired: () => void
  command?: V2Action
  onSnapshot?: (revision: string) => void
  onCommandHandled?: (nonce: number) => void
}

const EMPTY_HISTORY: GuideMessage[] = []

type ProductHistory = {
  taskId: string
  jobId: string | null
  history?: GuideMessage[]
  batches: { index: number; jobId: string; products: Product[] }[]
}

export function V2History({
  csrf,
  ready,
  revision,
  disabled,
  onActivate,
  onTitle,
}: {
  csrf: string
  ready: boolean
  revision: string
  disabled: boolean
  onTitle: (title: string) => void
  onActivate: (taskId: string) => void
}) {
  const [rows, setRows] = useState<V2Conversation[]>([]),
    [current, setCurrent] = useState('')
  useEffect(() => {
    let live = true
    if (!csrf || !ready) { setRows([]); onTitle('') }
    if (csrf && ready)
      void api('/search-agent-v2/conversations', { headers: { 'X-CSRF-Token': csrf } })
        .then((v) => {
          const data = v as { conversations: V2Conversation[]; currentTaskId: string }
          if (live) {
            setRows(data.conversations)
            setCurrent(data.currentTaskId)
            onTitle(data.conversations.find(row => row.taskId === data.currentTaskId)?.title ?? '')
          }
        })
        .catch(() => { if (live) { setRows([]); onTitle('') } })
    return () => {
      live = false
    }
  }, [csrf, ready, revision, onTitle])
  return (
    <section className="chat-history-rail v2-history" aria-label="对话记录">
      <h2>最近对话</h2>
      {rows.length ? (
        rows.map((row) => (
          <button
            key={row.taskId}
            disabled={disabled}
            aria-current={current === row.taskId ? 'page' : undefined}
            title={row.title}
            onClick={() => onActivate(row.taskId)}
          >
            <span>{row.title}</span>
            {row.updatedAt > 0 && <time dateTime={new Date(row.updatedAt * 1000).toISOString()}>
              {new Date(row.updatedAt * 1000).toLocaleDateString('zh-CN', {month:'numeric', day:'numeric'})}
            </time>}
          </button>
        ))
      ) : (
        <p>你的对话会保存在这里</p>
      )}
    </section>
  )
}

function ElapsedTime() {
  const [elapsedSeconds, setElapsedSeconds] = useState(0)
  useEffect(() => {
    const startedAt = performance.now()
    const timer = window.setInterval(() => {
      setElapsedSeconds((performance.now() - startedAt) / 1000)
    }, 100)
    return () => window.clearInterval(timer)
  }, [])
  return <span role="timer">已用 {elapsedSeconds.toFixed(1)} 秒</span>
}

// Indicative milestones: a turn may skip a stage or run a second search.
function estimatedProgress(events: Snapshot['events']) {
  let percent = 0
  for (const { phase } of events) {
    if (phase === 'quote' || phase.includes('evaluate')) percent = Math.max(percent, 85)
    else if (/colbert|(?:^|-)ce$|din/.test(phase)) percent = Math.max(percent, 65)
    else if (phase.includes('recall')) percent = Math.max(percent, 40)
    else if (phase.includes('plan') || phase.includes('update')) percent = Math.max(percent, 15)
  }
  return percent
}

export function SearchAgentV2({
  csrf,
  onBusy,
  conversationId,
  blocked,
  onSelect,
  onInvalidate,
  onExpired,
  command,
  onSnapshot,
  onCommandHandled,
}: Props) {
  const [traceDock, setTraceDock] = useState<HTMLDivElement | null>(null)
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null)
  const [past, setPast] = useState<ProductHistory | null>(null)
  const [historyError, setHistoryError] = useState('')
  const [historyAttempt, setHistoryAttempt] = useState(0)
  const taskId = snapshot?.taskId
  const [handoff, setHandoff] = useState<{ scope: string; question: string; productIds: string[] } | null>(null)
  const supportScope = conversationId + '/' + (taskId ?? '')
  const jobId = snapshot?.jobId
  const status = snapshot?.status
  useEffect(() => {
    setHistoryError('')
    setPast(null)
    if (!taskId || !jobId) return
    const controller = new AbortController()
    api('/search-agent-v2/product-history/' + encodeURIComponent(taskId), {
      signal: controller.signal, headers: { 'X-CSRF-Token': csrf },
    }).then(value => {
      if (!controller.signal.aborted) setPast(value as ProductHistory)
    }).catch(e => {
      if (!controller.signal.aborted) setHistoryError(errorMessage(e))
    })
    return () => controller.abort()
  }, [taskId, jobId, status, csrf, historyAttempt])
  const [modelStatus, setModelStatus] = useState('')
  useEffect(() => {
    let cancelled = false, timer: ReturnType<typeof setTimeout> | undefined
    const poll = async () => {
      try {
        const value = await api('/search-agent-v2/model-readiness') as { status: string }
        if (cancelled) return
        setModelStatus(value.status)
        if (value.status === 'warming') timer = setTimeout(() => void poll(), 1200)
      } catch { /* Older deployments may not provide startup status. */ }
    }
    void poll()
    return () => { cancelled = true; clearTimeout(timer) }
  }, [csrf])
  const [text, setText] = useState(''),
    [error, setError] = useState(''),
    [pending, setPending] = useState(false)
  const [replays, setReplays] = useState<Replay[]>([]),
    [replay, setReplay] = useState(''),
    [filters, setFilters] = useState(false),
    [atBottom, setAtBottom] = useState(true)
  const revision = useRef(0)
  const [subscriptionRevision, setSubscriptionRevision] = useState(0)
  const operation = useRef(0)
  const owner = useRef(csrf)
  useLayoutEffect(() => {
    owner.current = csrf
    return () => { revision.current++; operation.current++ }
  }, [csrf, conversationId])
  const live = useRef(true),
    composer = useRef<HTMLTextAreaElement>(null),
    scroller = useRef<HTMLDivElement>(null),
    followBottom = useRef(true),
    commandSeen = useRef(0)
  useEffect(() => {
    live.current = true
    return () => {
      live.current = false
    }
  }, [])
  const accept = useCallback(
    (value: Snapshot) => {
      if (!live.current || owner.current !== csrf) return
      setSnapshot(value)
      setReplay(value.replayId ?? '')
      setError('')
      onBusy(value.status === 'running' || value.status === 'paused')
      onSnapshot?.(value.taskId + ':' + value.jobId + ':' + value.status)
    },
    [csrf, onBusy, onSnapshot],
  )
  const fail = useCallback(
    (e: unknown) => {
      if (!live.current || owner.current !== csrf) return
      if (isSessionError(e)) {
        onBusy(false)
        onExpired()
      } else setError(errorMessage(e))
    },
    [csrf, onBusy, onExpired],
  )
  const refresh = useCallback(async (signal?: AbortSignal) => {
    if (!csrf || !conversationId) return
    const readRevision = revision.current
    const value = (await api('/search-agent-v2/state', {
      signal,
      headers: { 'X-CSRF-Token': csrf },
    })) as Snapshot
    if (signal?.aborted || readRevision !== revision.current) return
    accept(value)
    return value
  }, [csrf, conversationId, accept])
  useEffect(() => {
    let cancelled = false
    const controller = new AbortController()
    const initialRevision = revision.current
    setPending(false)
    setSnapshot(null)
    void refresh(controller.signal).catch((e) => {
      if (!cancelled && initialRevision === revision.current) fail(e)
    })
    if (csrf && conversationId)
      void api('/search-agent-v2/replays', { signal: controller.signal, headers: { 'X-CSRF-Token': csrf } })
        .then((v) => {
          if (!cancelled) setReplays((v as { cases: Replay[] }).cases)
        })
        .catch((e) => {
          if (!cancelled) fail(e)
        })
    return () => {
      cancelled = true
      controller.abort()
    }
  }, [csrf, conversationId, refresh, fail])
  useEffect(() => {
    if (snapshot?.status !== 'running' || !snapshot.jobId) return
    const expected = revision.current
    const job = snapshot.jobId
    const controller = new AbortController()
    const { signal } = controller
    let timer: ReturnType<typeof setTimeout>
    let failures = 0
    const subscribe = async () => {
      const started = performance.now()
      try {
        const final = await readTurnEvents(job, csrf, signal, update => {
          if (!signal.aborted && expected === revision.current && owner.current === csrf)
            setSnapshot(previous => previous?.jobId === job && previous.status === 'running'
              ? { ...previous, events: update.events, draft: update.draft, traceRevision: update.traceRevision } : previous)
        })
        if (!signal.aborted && expected === revision.current) accept(final)
      } catch (error) {
        if (signal.aborted || expected !== revision.current) return
        if (isSessionError(error)) { fail(error); return }
        try {
          const value = await refresh(signal)
          if (value?.jobId !== job || value.status !== 'running') return
        } catch (recoveryError) {
          if (signal.aborted) return
          if (isSessionError(recoveryError)) { fail(recoveryError); return }
        }
        if (performance.now() - started >= 60_000) failures = 0
        if (!signal.aborted && expected === revision.current) timer = setTimeout(() => void subscribe(), turnRetryDelay(failures++))
      }
    }
    void subscribe()
    return () => {
      controller.abort()
      clearTimeout(timer)
    }
  }, [snapshot?.status, snapshot?.jobId, subscriptionRevision, csrf, refresh, fail, accept])
  const running = snapshot?.status === 'running',
    paused = snapshot?.status === 'paused',
    active = running || paused,
    history = (past?.taskId === taskId && past?.jobId === jobId ? past?.history : undefined)
      ?? snapshot?.result?.state.history ?? EMPTY_HISTORY,
    products = snapshot?.result?.products ?? []
  const query = snapshot?.result?.state.query
  const usage = snapshot?.result?.context_usage
  const used = usage ? usage.input + (usage.output ?? 0) : 0
  const percent = usage ? Math.round(100 * used / usage.window) : 0
  const completedResult = snapshot?.status === 'completed' ? snapshot.result : null
  const searches = completedResult?.trace ?? []
  const chips = requirements(snapshot?.result?.state.constraints ?? {})
  useLayoutEffect(() => {
    const node = scroller.current
    if (node && followBottom.current) node.scrollTop = node.scrollHeight
  }, [history.length, running, snapshot?.events.length, snapshot?.taskId, products.length, snapshot?.draft])
  useEffect(() => {
    const node = composer.current
    if (node) {
      node.style.height = 'auto'
      node.style.height = Math.min(node.scrollHeight, 180) + 'px'
    }
  }, [text])
  async function send() {
    if (!snapshot || !text.trim() || active || pending || blocked) return
    const current = ++operation.current
    setHandoff(null)
    setPending(true)
    setError('')
    followBottom.current = true
    try {
      const value = (await api('/search-agent-v2/turn', {
        method: 'POST',
        headers: { 'X-CSRF-Token': csrf },
        body: JSON.stringify({
          message: text,
          request_id: crypto.randomUUID(),
          replay_id: replay || null,
        }),
      })) as Snapshot
      if (!live.current || owner.current !== csrf || current !== operation.current) return
      if (value.handoff?.to === 'customer_support') {
        setHandoff({ scope: supportScope, question: value.handoff.question, productIds: value.handoff.productIds })
        setText('')
        requestAnimationFrame(() => scroller.current?.scrollTo({ top: scroller.current.scrollHeight }))
        return
      }
      setSubscriptionRevision(++revision.current)
      accept(value)
      setText('')
      onInvalidate()
    } catch (e) {
      if (current === operation.current) fail(e)
    } finally {
      if (current === operation.current) setPending(false)
    }
  }
  const control = useCallback(
    async (action: 'cancel' | 'reset' | 'activate' | 'pause' | 'resume', taskId?: string) => {
      const current = ++operation.current
      setPending(true)
      setError('')
      try {
        const path =
          action === 'activate'
            ? '/search-agent-v2/conversations/activate'
            : '/search-agent-v2/' + action + (action === 'pause' || action === 'resume' ? '/' + jobId : '')
        const value = (await api(path, {
          method: 'POST',
          headers: { 'X-CSRF-Token': csrf },
          ...(taskId ? { body: JSON.stringify({ taskId }) } : {}),
        })) as Snapshot
        if (!live.current || owner.current !== csrf || current !== operation.current) return
        followBottom.current = true
        setSubscriptionRevision(++revision.current)
        accept(value)
        if (action === 'reset' || action === 'activate') onInvalidate()
      } catch (e) {
        if (current === operation.current) fail(e)
      } finally {
        if (current === operation.current) setPending(false)
      }
    },
    [csrf, accept, fail, onInvalidate, jobId],
  )
  useEffect(() => {
    if (!command || command.owner !== csrf || command.nonce === commandSeen.current) return
    commandSeen.current = command.nonce
    onCommandHandled?.(command.nonce)
    void control(command.kind, command.taskId)
  }, [command, control, csrf, onCommandHandled])
  const welcome = !history.length && !running && !snapshot?.jobId && !error && !snapshot?.error && !snapshot?.notice && !historyError && !handoff
  return (
    <section
      className={'sa-v2 ' + (welcome ? 'sa-v2-empty-state' : '')}
      aria-label="SearchAgent 新链路"
    >
      <div
        className="sa-v2-transcript"
        ref={scroller}
        onScroll={() => {
          const node = scroller.current
          if (node) {
            const bottom = node.scrollHeight - node.scrollTop - node.clientHeight < 100
            followBottom.current = bottom
            setAtBottom(bottom)
          }
        }}
      >
        <div className="sa-v2-conversation">
          {historyError && <p role="alert">历史商品读取失败 · {historyError} <button onClick={() => setHistoryAttempt(n => n + 1)}>重试</button></p>}
          <TurnHistory history={history} batches={past?.taskId === taskId && past?.jobId === jobId ? past?.batches : undefined}
            taskId={taskId} jobId={jobId} status={status} result={snapshot?.result}
            commerceEnabled={snapshot?.commerceEnabled} archivedPrices={snapshot?.archivedPrices}
            blocked={blocked} pending={pending} conversationId={conversationId} onSelect={onSelect} onError={setError} />
          {active && snapshot?.message && (
            <article className="sa-v2-message user">
              <div className="sa-v2-message-body">
                <p>{snapshot.message}</p>
              </div>
            </article>
          )}
          {paused && <div className="sa-v2-working" role="status">已暂停，继续后将从最近的检查点恢复。</div>}
          {running && (
            <div className="sa-v2-working">
              <span className="sa-v2-working-dot" />
              <span role="status">{snapshot?.draft ? '正在生成回答，完成后核验' : phaseLabel(snapshot?.events.at(-1)?.phase)}</span>
              <span title="按已进入的处理阶段估算">预计进度 {estimatedProgress(snapshot.events)}%</span>
              <ElapsedTime key={jobId} />
            </div>
          )}
          {running && snapshot?.draft && (
            <article className="sa-v2-message assistant sa-v2-draft" aria-label="正在生成的回答">
              <div className="sa-v2-message-body"><MessageBody text={snapshot.draft} /></div>
            </article>
          )}
          {(error || snapshot?.error) && (
            <div role="alert" className="sa-v2-error">
              {error || snapshot?.error}
              <button onClick={() => void refresh().catch(fail)} className="text-button">
                重新连接
              </button>
            </div>
          )}
          {snapshot?.notice && <p className="sa-v2-notice">{snapshot.notice}</p>}
          {handoff?.scope === supportScope && <Suspense fallback={<p role="status">加载中…</p>}><GuideSupport key={supportScope + handoff.question}
            csrf={csrf} question={handoff.question} productIds={handoff.productIds}
            onExpired={onExpired} onClose={() => setHandoff(null)} /></Suspense>}
          {snapshot?.jobId && (
            <Suspense fallback={<p role="status">加载中…</p>}><AgentInspector dock={traceDock} key={`${csrf}:${snapshot.taskId}:${snapshot.jobId}`} taskId={snapshot.taskId} jobId={snapshot.jobId} csrf={csrf}
              running={running} traceRevision={snapshot.traceRevision ?? 0} /></Suspense>
          )}
        </div>
      </div>
      <div className="sa-v2-compose-area">
        {!atBottom && (
          <button
            className="sa-v2-jump icon-button"
            aria-label="回到最新消息"
            onClick={() => {
              const node = scroller.current
              if (node) {
                node.scrollTop = node.scrollHeight
                followBottom.current = true
              }
            }}
          >
            <ArrowDown size={17} />
          </button>
        )}
        <div className="sa-v2-compose-inner">
          {welcome && <div className="sa-v2-welcome"><h1>今天想找点什么？</h1></div>}
          {completedResult?.answer_mode !== 'purchase_history' && (query?.trim() || searches.length > 0) && (
            <dl className="sa-v2-current-query">
              {query?.trim() && (
                <>
                  <dt>当前 Query</dt>
                  <dd>{query}</dd>
                </>
              )}
              {completedResult && (
                <>
                  <dt>本轮实际检索</dt>
                  <dd>
                    {searches.length ? (
                      <ol aria-label="本轮实际检索 Query">
                        {searches.map(({ query: executedQuery }) => (
                          <li key={executedQuery}>{executedQuery}</li>
                        ))}
                      </ol>
                    ) : completedResult.candidate_reuse
                      ? `未检索 · 复用 ${completedResult.candidate_reuse.count} 件融合候选`
                      : '未检索'}
                  </dd>
                </>
              )}
            </dl>
          )}
          {filters && (
            <div className="sa-v2-requirements">
              <span>当前需求</span>
              {chips.length ? (
                chips.map((chip) => (
                  <span className="sa-v2-requirement" key={chip}>
                    {chip}
                  </span>
                ))
              ) : (
                <p>直接在对话中补充预算、品牌或用途。</p>
              )}
            </div>
          )}
          <form
            className="sa-v2-composer"
            onSubmit={(e) => {
              e.preventDefault()
              void send()
            }}
          >
            <label className="sr-only" htmlFor="sa-message">
              购物需求
            </label>
            <textarea
              id="sa-message"
              ref={composer}
              value={text}
              maxLength={1500}
              rows={1}
              onChange={(e) => setText(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault()
                  void send()
                }
              }}
              placeholder="描述你的购物需求，或继续比较商品…"
              disabled={!csrf || !snapshot || active || blocked}
            />
            <div className="sa-v2-compose-bottom">
              <button
                type="button"
                className={'sa-v2-filter-button ' + (filters ? 'active' : '')}
                aria-expanded={filters}
                onClick={() => setFilters((v) => !v)}
              >
                <Plus size={15} />
                {chips.length ? '已记住 ' + chips.length + ' 项需求' : '需求条件'}
              </button>
              <div className="composer-mode"><label className="sr-only" htmlFor="sa-replay">
            个性化模式
          </label>
          <select
            id="sa-replay"
            value={replay}
            disabled={active || pending || history.length > 0 || blocked}
            onChange={(e) => {
              setReplay(e.target.value)
              const r = replays.find((x) => x.id === e.target.value)
              if (r) setText(r.query)
            }}
          >
            <option value="">新用户</option>
            {replays.map((r) => (
              <option key={r.id} value={r.id}>
                历史回放 · {r.query}
              </option>
            ))}
          </select></div>
              {!active && (
                <button type="button" className="sa-v2-context" aria-label={usage ? `上下文窗口，已使用 ${percent}%` : '上下文窗口，暂无用量记录'} aria-describedby="sa-context-detail">
                  <svg width="17" height="17" viewBox="0 0 20 20" aria-hidden="true">
                    <circle cx="10" cy="10" r="7" fill="none" stroke="#dadfdd" strokeWidth="3" />
                    <circle cx="10" cy="10" r="7" fill="none" stroke="currentColor" strokeWidth="3"
                      pathLength="100" strokeDasharray={`${percent} 100`} transform="rotate(-90 10 10)" />
                  </svg>
                  {usage && `${percent}%`}
                  <span role="tooltip" id="sa-context-detail">
                    {usage ? <>上下文窗口 · 本轮最近一次模型调用<br />
                    {used.toLocaleString()} / {usage.window.toLocaleString()} tokens<br />
                    输入 {usage.input} · 输出 {usage.output ?? '未记录'}<br />
                    输入上限 {usage.input_limit} · 已压缩 {usage.compressed_turns} 轮</> : '暂无本轮模型用量记录'}
                  </span>
                </button>
              )}
              {(paused || (running && snapshot?.canPause)) && (
                <button type="button" className="sa-v2-send"
                  title={paused ? '继续本轮' : '暂停本轮'} aria-label={paused ? '继续本轮' : '暂停本轮'}
                  disabled={pending} onClick={() => void control(paused ? 'resume' : 'pause')}>
                  {paused ? <Play size={15} fill="currentColor" /> : <Pause size={15} fill="currentColor" />}
                </button>
              )}
              {active ? (
                <button
                  type="button"
                  className="sa-v2-send"
                  title="取消本轮"
                  aria-label="取消本轮"
                  disabled={pending}
                  onClick={() => void control('cancel')}
                >
                  <Square size={13} fill="currentColor" />
                </button>
              ) : (
                <button
                  className="sa-v2-send"
                  title="发送"
                  aria-label="发送"
                  disabled={!csrf || !snapshot || !text.trim() || pending || blocked}
                >
                  <ArrowUp size={19} />
                </button>
              )}
            </div>
          </form>
          {welcome && (<div className="sa-v2-suggestions">
                {['华为手机10000元以内', '帮我找一款保温杯', '适合通勤的运动鞋'].map((value) => (
                  <button
                    key={value}
                    onClick={() => {
                      setText(value)
                      composer.current?.focus()
                    }}
                  >
                    <Search size={14} />
                    {value}
                  </button>
                ))}
              </div>)}
          <div className="composer-status"><div className="sa-v2-model">
          <span className="sa-v2-model-dot" />
          {modelStatus === 'warming' ? '本地模型预热中，发送后将排队处理' : modelStatus === 'failed' ? '模型预热未完成' : '本地购物助手'}
        </div><button
            className="icon-button"
            title="新建会话"
            aria-label="新建会话"
            disabled={active || pending || blocked}
            onClick={() => void control('reset')}
          >
            <SquarePen size={18} />
          </button></div>
          <p className="sa-v2-footnote">
            {snapshot?.commerceEnabled
              ? '商品为历史资料，本地演示价格；下单和模拟支付均需确认。'
              : '本地演示 · 当前未开放交易写入。'}
          </p>
        </div>
      </div>
      <div className="trace-dock" ref={setTraceDock} />
    </section>
  )
}
