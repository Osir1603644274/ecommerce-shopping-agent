import { Card } from './ShopProductCard'
import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import {
  ArrowRight,
  Bookmark,
  Check,
  ArrowDown,
  ArrowUp,
  PanelLeft,
  FolderClosed,
  TicketPercent,
  CircleUserRound,
  Layers,
  Square,
  SquarePen,
  Copy,
  LogOut,
  MessageCircle,
  ReceiptText,
  ShoppingBag,
  Sparkles,
} from 'lucide-react'
import { AuthDialog, restoreSession } from './Auth'
import { api, ApiError, errorMessage, isSessionError } from './lib/api'
import { money } from './lib/orders'
import type { Session } from './lib/orders'
import { isTabOrder, previewTabOrder, submitTabOrder } from './lib/tabOrder'
import { loadWorkspace, parseWorkspace, saveTabOrder } from './lib/workspace'
import { watchWorkspace } from './lib/workspaceStream'
import type { ProductCard, Workspace } from './lib/workspace'
import './Shop.css'
import { SearchAgentV2, V2History } from './SearchAgentV2'
import type { V2Action } from './SearchAgentV2'
import './ChatShell.css'
import './DesktopShell.css'
import { ShopDrawer } from './ShopDrawer'
import { ChatHistoryRail, type ArchivedChat } from './ChatHistoryRail'
import { MessageBody } from './DeferredMessageBody'
import { Flow, RunPanel, isActive } from './RunPanel'
import { configureObserver } from './lib/backendObserver'
import { RecommendationMode } from './RecommendationMode'
import { useOrderRecovery } from './lib/useOrderRecovery'
import type { Checkout } from './lib/workspace'

const Orders = lazy(() => import('./ShopOrders').then(module => ({ default: module.Orders })))
const Benefits = lazy(() => import('./Benefits').then(module => ({ default: module.Benefits })))
const ConversationHistory = lazy(() => import('./ConversationHistory').then(module => ({ default: module.ConversationHistory })))
const TransactionBackendObserver = lazy(() => import('./BackendObserver').then(module => ({ default: module.TransactionBackendObserver })))

type Tab = 'guide' | 'favorites' | 'orders' | 'benefits'
const transactionLabels: Record<string, string | undefined> = {
  '/search-agent-v2/selection': '选择商品',
  '/selection': '选择商品',
  '/preview': '预览订单',
  '/confirm': '确认交易',
  '/reconcile': '回查原交易',
  '/payment-preview': '预览支付',
  '/cancel-preview': '预览取消',
  '/refund-preview': '预览退款',
}

const transactionKey = (workspace: Workspace) =>
  JSON.stringify([workspace.conversationId, workspace.selection?.product.id, workspace.checkout?.proposal.confirmationId])
const names = { guide: 'AI 导购', favorites: '我的收藏', orders: '我的订单', benefits: '优惠与抢购' }

const destinations = { guide: MessageCircle, favorites: Bookmark, orders: ReceiptText, benefits: TicketPercent }

export default function Shop() {
  const [tab, setTab] = useState<Tab>(() =>
    ['guide', 'favorites', 'orders', 'benefits'].includes(location.hash.slice(1))
      ? (location.hash.slice(1) as Tab)
      : 'guide',
  )
  const [searchV2, setSearchV2] = useState(()=>import.meta.env.VITE_LEGACY_UI !== 'true' || new URLSearchParams(location.search).get('legacy')!=='1')
  const [searchV2Busy, setSearchV2Busy] = useState(false)
  const [threadTitle, setThreadTitle] = useState('')
  const [v2Command,setV2Command]=useState<V2Action|undefined>(),[v2Revision,setV2Revision]=useState('')
  const acknowledgeV2Command=useCallback((nonce:number)=>setV2Command(current=>current?.nonce===nonce?undefined:current),[])
  const [session, setSession] = useState<Session | null>(null)
  const [restoring, setRestoring] = useState(true),
    [login, setLogin] = useState(false)
  const [workspace, setWorkspace] = useState<Workspace | null>(null),
    [guestCsrf, setGuestCsrf] = useState('')
  const [favorites, setFavorites] = useState<ProductCard[]>([])
  const [message, setMessage] = useState(''),
    [error, setError] = useState('')
  const [busy, setBusy] = useState(false),
    [simulation, setSimulation] = useState<boolean | null>(null)
  const [simulationRetry, setSimulationRetry] = useState(0)
  const [sidebarOpen,setSidebarOpen]=useState(false),[transactionOpen,setTransactionOpen]=useState(false)
  const [recordJava, setRecordJava] = useState(true)
  const [transactionTrace, setTransactionTrace] = useState<{ id: number; owner: Session; key: string } | null>(null)
  const transactionSequence = useRef(0)
  const [desktopViewport,setDesktopViewport]=useState(()=>window.matchMedia('(min-width:851px)').matches)
  useEffect(()=>{
    const media=window.matchMedia('(min-width:851px)')
    const change=(event:MediaQueryListEvent)=>{setDesktopViewport(event.matches);setSidebarOpen(false)}
    media.addEventListener('change',change);return()=>media.removeEventListener('change',change)
  },[])
  const [archive,setArchive]=useState<ArchivedChat|null>(null),[copied,setCopied]=useState(''),[away,setAway]=useState(false)
  const [sending,setSending]=useState<{text:string;id:string}|null>(null)
  const followBottom=useRef(true)
  const composer=useRef<HTMLTextAreaElement>(null)
  const submitting=useRef(false)
  const [stepMode, setStepMode] = useState(false)
  const [recommendationCase, setRecommendationCase] = useState('')
  const [showHistory, setShowHistory] = useState(false)
  const [workspaceRetry, setWorkspaceRetry] = useState(0)
  const [streamNotice, setStreamNotice] = useState('')
  const [newConversationPending, setNewConversationPending] = useState(false)
  const activeRun = isActive(workspace?.run)
  const receivingRun = !!workspace?.run && ['running', 'pausing'].includes(workspace.run.status)
  // A paused, interrupted, failed, or step-mode task can be ended before a
  // new request starts. Only an output that is still running must block send.
  const canChat = !receivingRun && !newConversationPending
  const partial=workspace?.answerStream
  const draft=partial?.runId===workspace?.run?.id && !workspace?.messages.some(m=>m.role==='assistant'&&m.requestId===partial?.requestId) ? partial?.text || '' : ''
  const streaming=receivingRun || !!draft
  const [quantity, setQuantity] = useState(1),
    [paid, setPaid] = useState(false)
  const generation = useRef(0),
    busyRef = useRef(false),
    stream = useRef<AbortController | null>(null)
  const end = useRef<HTMLDivElement>(null)
  const csrf = session?.csrfToken ?? guestCsrf
  const activeTransactionScope = workspace && transactionTrace && transactionTrace.owner === session
    && transactionTrace.key === transactionKey(workspace)
    ? transactionTrace.id
    : null
  useLayoutEffect(() => {
    configureObserver(recordJava && !!session)
    return () => configureObserver(false)
  }, [recordJava, session])
  const expired = useCallback(() => {
    setShowHistory(false)
    setArchive(null)
    setSending(null)
    generation.current++
    stream.current?.abort()
    setSession(null)
    setWorkspace(null)
    setFavorites([])
    setGuestCsrf('')
    setNewConversationPending(false)
    setError('会话已更新，请重新登录。')
    setLogin(true)
  }, [])
  const acceptOrderStatus = useCallback((value: Checkout) => {
    if (value.outcome?.result) setError('')
    if (isTabOrder(value)) saveTabOrder(csrf, value)
    setWorkspace(current => !current || current.checkout?.proposal.confirmationId !== value.proposal.confirmationId
      || current.checkout.outcome?.result ? current : { ...current, checkout: value })
  }, [csrf])
  const orderRecovery = useOrderRecovery(workspace?.checkout, session?.csrfToken ?? '', busy, acceptOrderStatus, expired)
  const navigate = (next: Tab) => {
    setTab(next)
    setSidebarOpen(false)
    setTransactionOpen(false)
    setArchive(null)
    history.replaceState(null, '', '#' + next)
  }
  useEffect(() => {
    let live = true
    restoreSession()
      .then((value) => {
        if (live) setSession(value)
      })
      .catch((caught) => {
        if (live && !(caught instanceof ApiError && caught.status === 401))
          setError(errorMessage(caught))
      })
      .finally(() => {
        if (live) setRestoring(false)
      })
    return () => {
      live = false
      stream.current?.abort()
    }
  }, [])
  useEffect(() => {
    let live = true, pending = false
    let retry: ReturnType<typeof setTimeout> | undefined
    const controller = new AbortController()
    const refresh = async () => {
      if (pending || !live) return
      clearTimeout(retry)
      pending = true
      try {
        const value = await api('/capability', { signal: controller.signal, timeoutMs: 5000 }) as {
          enabled: boolean; paymentSimulationEnabled: boolean
        }
        if (typeof value.enabled !== 'boolean' || typeof value.paymentSimulationEnabled !== 'boolean') {
          throw new Error('Invalid payment capability')
        }
        if (live) setSimulation(value.enabled && value.paymentSimulationEnabled)
      } catch {
        if (live) {
          setSimulation(null)
          retry = setTimeout(() => { void refresh() }, 5000)
        }
      } finally { pending = false }
    }
    const recover = () => { void refresh() }
    recover()
    window.addEventListener('focus', recover)
    window.addEventListener('online', recover)
    return () => {
      live = false
      clearTimeout(retry)
      controller.abort()
      window.removeEventListener('focus', recover)
      window.removeEventListener('online', recover)
    }
  }, [simulationRetry, workspace?.checkout?.proposal.confirmationId])
  useEffect(() => {
    if (restoring) return
    setShowHistory(false)
    const gen = ++generation.current
    setWorkspace(null)
    setFavorites([])
    setArchive(null)
    setPaid(false)
    loadWorkspace(session?.csrfToken ?? '')
      .then(async (value) => {
        if (gen !== generation.current) return
        setWorkspace(value)
        if (isTabOrder(value.checkout)) setTransactionOpen(true)
        setGuestCsrf(value.csrfToken ?? '')
        setQuantity(value.selection?.quantity ?? 1)
        if (session) {
          const saved = await api('/workspace/favorites', { headers: { 'X-CSRF-Token': session.csrfToken } })
          if (gen === generation.current) setFavorites((saved as { products: ProductCard[] }).products)
        }
      })
      .catch((caught) => {
        if (gen !== generation.current) return
        if (isSessionError(caught)) expired()
        else setError(errorMessage(caught))
      })
    return () => {
      generation.current++
      stream.current?.abort()
    }
  }, [session, restoring, workspaceRetry, expired])
  useLayoutEffect(() => {
    const history = end.current?.parentElement
    if (!history) return
    if(followBottom.current) history.scrollTop = history.scrollHeight
  }, [workspace?.messages.length, draft])
  useEffect(() => {
    const node=end.current?.parentElement
    if(!node)return
    const observer=new ResizeObserver(()=>{if(followBottom.current)node.scrollTop=node.scrollHeight})
    observer.observe(node)
    return()=>observer.disconnect()
  },[tab,archive,!!workspace])
  useEffect(()=>{const node=composer.current;if(node){node.style.height='auto';node.style.height=Math.min(node.scrollHeight,180)+'px'}},[message])
  useEffect(() => {
    if (!workspace?.run || !receivingRun || !csrf) { setStreamNotice(''); return }
    const gen = generation.current
    const controller = new AbortController()
    stream.current = controller
    void watchWorkspace(workspace.run.id, csrf, controller.signal, value => {
      if (controller.signal.aborted || gen !== generation.current) return
      setWorkspace(old => old?.run && value.run && old.run.id === value.run.id && old.run.revision > value.run.revision ? old : value)
    }, text => { if (!controller.signal.aborted && gen === generation.current) setStreamNotice(text) })
      .catch(caught => {
        if (controller.signal.aborted || gen !== generation.current) return
        if (isSessionError(caught)) expired()
        else setStreamNotice(errorMessage(caught))
      })
    return () => { controller.abort(); if (stream.current === controller) stream.current = null }
  }, [workspace?.run?.id, receivingRun, csrf, expired])

  useEffect(() => {
    if (!newConversationPending) return
    if (!workspace || workspace.checkout?.pending) {
      setNewConversationPending(false)
      return
    }
    // A click on “新对话” while output is active first requests the existing
    // safe pause. Once the server confirms a non-running state, retire that
    // run and create the fresh conversation automatically.
    if (receivingRun || busyRef.current || submitting.current) return
    setNewConversationPending(false)
    void newConversation()
  }, [newConversationPending, workspace?.conversationId, workspace?.run?.id, workspace?.run?.status, workspace?.checkout?.pending, receivingRun])

  function beginTransactionTrace(continueCurrent: boolean) {
    if (!session) return undefined
    if (continueCurrent && activeTransactionScope !== null) return activeTransactionScope
    const id = ++transactionSequence.current
    if (continueCurrent && workspace) {
      setTransactionTrace({ id, owner: session, key: transactionKey(workspace) })
    }
    return id
  }

  async function action(path: string, body?: unknown, method = 'POST', continueTrace = false): Promise<Workspace | null> {
    if (busyRef.current) return null
    busyRef.current = true
    setBusy(true)
    setError('')
    const gen = generation.current
    const orderConfirm = path === '/confirm' && workspace?.checkout?.proposal.action === 'create_order'
    const submittedCheckout = orderConfirm ? workspace.checkout : null
    if (submittedCheckout) setWorkspace(current => current?.checkout === submittedCheckout
      ? { ...current, checkout: { ...submittedCheckout, pending: true } } : current)
    const transactionLabel = transactionLabels[path]
    const scope = transactionLabel
      ? beginTransactionTrace(continueTrace || ['/preview', '/confirm', '/reconcile'].includes(path))
      : undefined
    try {
      const transactionAction = ['/preview', '/payment-preview', '/cancel-preview', '/refund-preview', '/confirm', '/reconcile'].includes(path)
      const selecting = path === '/selection' || path === '/search-agent-v2/selection'
      if (selecting && session && workspace?.checkout && !isTabOrder(workspace.checkout)) {
        await api('/transactions/dismiss', { method: 'POST', headers: { 'X-CSRF-Token': csrf } })
      }
      const options: NonNullable<Parameters<typeof api>[1]> = {
          observation: { label: transactionLabel ?? ({ '/run': '发送导购需求', '/conversations': '新建对话',
            '/control/pause': '请求安全暂停', '/control/continue': '继续原任务', '/control/end': '结束本轮',
            '/control/step': '执行下一步' } as Record<string,string>)[path] ?? '购物空间操作',
            trigger: 'user', code: 'frontend/src/Shop.tsx → action', transactionScope: scope },
          method,
          headers: { 'X-CSRF-Token': csrf },
          ...(body ? { body: JSON.stringify(body) } : {}),
        }
      let response: unknown
      if (path === '/preview') response = await previewTabOrder(body, options)
      else if (isTabOrder(submittedCheckout)) {
        saveTabOrder(csrf, { ...submittedCheckout, pending: true })
        response = await submitTabOrder(submittedCheckout, options)
      } else {
        const url = transactionAction ? '/transactions' + path : path.startsWith('/search-agent-v2/') ? path : '/workspace' + path
        response = await api(url, options)
      }
      const value = parseWorkspace(transactionAction ? { ...workspace, checkout: response }
        : { ...(response as Workspace), checkout: selecting ? null : workspace?.checkout ?? null })
      if (gen !== generation.current) return null
      if (transactionAction || selecting) saveTabOrder(csrf, isTabOrder(value.checkout) ? value.checkout : null)
      setWorkspace(value)
      if (transactionLabel) {
        if (scope !== undefined && session) {
          setTransactionTrace({ id: scope, owner: session, key: transactionKey(value) })
        }
        setTransactionOpen(true)
      }
      setPaid(false)
      return value
    } catch (caught) {
      if (gen === generation.current) {
        if (isSessionError(caught)) {
          // Restore only this failed submission, before invalidating its owner.
          // A late response from a different generation must never restore text.
          if (path === '/run' && body && typeof (body as {message?: unknown}).message === 'string') {
            setMessage(current => current || (body as {message:string}).message)
          }
          expired()
        }
        else {
          setError(orderConfirm && (!(caught instanceof ApiError) || caught.status === 0 || caught.status >= 500)
            ? '订单状态尚未确认，正在自动查询。' : errorMessage(caught))
          if (isTabOrder(submittedCheckout)) {
            const uncertain = !(caught instanceof ApiError) || caught.status === 0 || caught.status >= 500
            const failed = { ...submittedCheckout, pending: uncertain,
              outcome: { status: uncertain ? 'unknown' : 'rejected', message: errorMessage(caught) } }
            saveTabOrder(csrf, failed)
            setWorkspace(w => w && ({ ...w, checkout: failed }))
          } else if (path === '/confirm' || path === '/reconcile') {
            try {
              const current = await loadWorkspace(csrf)
              if (gen === generation.current) {
                if (submittedCheckout && !current.checkout?.outcome?.result && !current.checkout?.pending) {
                  const uncertain = !(caught instanceof ApiError) || caught.status === 0 || caught.status >= 500
                  setWorkspace({ ...current, checkout: { ...submittedCheckout, pending: uncertain,
                    outcome: { status: uncertain ? 'unknown' : 'rejected', message: errorMessage(caught) } } })
                } else setWorkspace(current)
              }
            } catch { /* Keep the same confirmation card for a later read-only retry. */ }
          }
        }
      }
      return null
    } finally {
      busyRef.current = false
      setBusy(false)
    }
  }
  async function newConversation() {
    if (submitting.current || busyRef.current || !workspace?.conversationId || receivingRun || workspace.checkout?.pending) return
    submitting.current = true
    const gen = generation.current
    try {
      const current = workspace.run
      // End only the stalled conversational run. This never cancels a trade.
      const ended = activeRun && current
        ? await action('/control/end', { runId: current.id, revision: current.revision }) : workspace
      if (!ended || gen !== generation.current) return
      const fresh = await action('/conversations', { expectedConversationId: ended.conversationId })
      if (fresh && gen === generation.current) {
        stream.current?.abort()
        setMessage(''); setSending(null); setQuantity(1)
        navigate('guide'); composer.current?.focus()
      }
    } finally { submitting.current = false }
  }
  async function requestNewConversation() {
    if (newConversationPending || busyRef.current || !workspace?.conversationId || workspace.checkout?.pending) return
    if (!receivingRun) {
      await newConversation()
      return
    }
    const current = workspace.run
    if (!current) return
    setNewConversationPending(true)
    const paused = await action('/control/pause', { runId: current.id, revision: current.revision })
    if (!paused) setNewConversationPending(false)
  }
  async function openConversation(chat: ArchivedChat) {
    setTab('guide'); setSidebarOpen(false)
    if (chat.id === workspace?.conversationId) { setArchive(null); return }
    if (busyRef.current || submitting.current || !workspace) return
    // A running task or uncertain transaction can still be inspected, but must
    // not silently disappear when selecting another conversation.
    if (receivingRun || workspace.checkout?.pending) { setArchive(chat); return }
    submitting.current = true
    const gen = generation.current
    try {
      const current = workspace.run
      const ended = activeRun && current ? await action('/control/end', { runId: current.id, revision: current.revision }) : workspace
      if (!ended || gen !== generation.current) return
      const restored = await action(`/conversations/${encodeURIComponent(chat.id)}/activate`, { expectedConversationId: ended.conversationId })
      if (restored && gen === generation.current) {
        setArchive(null); setMessage(''); setSending(null); setQuantity(1)
        setTransactionOpen(false); followBottom.current = true
      }
    } finally { submitting.current = false }
  }
  async function ask(text = message) {
    if (!text.trim() || submitting.current || busyRef.current || !workspace || !csrf || workspace.checkout?.pending || !canChat) return
    submitting.current = true
    setMessage('')
    followBottom.current=true;setAway(false)
    const requestId=crypto.randomUUID()
    setSending({text,id:requestId})
    const gen=generation.current
    stream.current?.abort()
    let result: Workspace | null = null
    try {
      const currentRun = workspace.run
      if (recommendationCase) {
        result = await action('/recommendation/run', {message:text,requestId,caseId:recommendationCase,
          expectedRevision:workspace.recommendationDemo?.revision ?? 0,expectedConversationId:workspace.conversationId})
      } else if (currentRun?.status === 'clarification') {
        result = await action('/control/continue', { runId: currentRun.id, revision: currentRun.revision, answer: text, requestId })
      } else {
        const ended = activeRun && currentRun ? await action('/control/end', { runId: currentRun.id, revision: currentRun.revision }) : workspace
        if (ended && gen === generation.current) result = await action('/run', { message: text, requestId, mode: stepMode ? 'step' : 'continuous' })
      }
    } finally { submitting.current = false }
    if(gen!==generation.current)return
    setSending(null)
    if (!result) setMessage(current => current || text)
  }
  async function favorite(product: ProductCard) {
    if (!session) {
      setLogin(true)
      return
    }
    if (busyRef.current) return
    const exists = favorites.some((p) => p.id === product.id),
      gen = generation.current
    busyRef.current = true
    setBusy(true)
    setError('')
    try {
      await api(`/workspace/favorites/${product.id}`, {
        observation: { label: exists ? '取消收藏' : '收藏商品', trigger: 'user', code: 'frontend/src/Shop.tsx → favorite' },
        method: exists ? 'DELETE' : 'PUT',
        headers: { 'X-CSRF-Token': csrf },
      })
      if (gen === generation.current)
        setFavorites((old) => (exists ? old.filter((p) => p.id !== product.id) : [product, ...old]))
    } catch (caught) {
      if (gen === generation.current) {
        if (isSessionError(caught)) expired()
        else setError(errorMessage(caught))
      }
    } finally {
      busyRef.current = false
      setBusy(false)
    }
  }
  async function logout() {
    if (!session || busyRef.current) return
    const token = session.csrfToken
    generation.current++
    stream.current?.abort()
    setWorkspace(null)
    setFavorites([])
    setGuestCsrf('')
    busyRef.current = true
    setBusy(true)
    try {
      await api('/logout', { method: 'POST', headers: { 'X-CSRF-Token': token } })
      saveTabOrder(token, null)
      setSession(null)
      setError('')
    } catch {
      setError('退出未确认，已隐藏私人内容。请重试退出。')
    } finally {
      busyRef.current = false
      setBusy(false)
    }
  }
  async function pay(id: string, continueTrace = false) {
    navigate('guide')
    await action('/payment-preview', { orderId: id }, 'POST', continueTrace)
  }
  async function simulate(id: string) {
    if (busyRef.current) return
    busyRef.current = true
    setBusy(true)
    setError('')
    const gen = generation.current
    try {
      const refund = workspace?.checkout?.proposal.action === 'create_refund'
      const path = refund
        ? `/workspace/refunds/${encodeURIComponent(id)}/simulate-success`
        : `/payments/${encodeURIComponent(id)}/simulate-success`
      await api(path, {
        observation: {
          label: refund ? '模拟退款' : '模拟支付',
          trigger: 'user',
          transactionScope: beginTransactionTrace(true),
        },
        method: 'POST',
        headers: { 'X-CSRF-Token': csrf },
      })
      if (gen === generation.current) {
        setPaid(true)
        navigate('orders')
      }
    } catch (caught) {
      if (gen === generation.current) setError(errorMessage(caught))
    } finally {
      busyRef.current = false
      setBusy(false)
    }
  }
  const checkout = workspace?.checkout,
    result = checkout?.outcome?.result
  const selection = workspace?.selection
  const proposal = checkout?.proposal,
    preview = proposal?.preview
  const renderCard = (product: ProductCard, tabular = false) => (
    <Card
      key={product.id}
      tabular={tabular}
      product={product}
      saved={favorites.some((p) => p.id === product.id)}
      selected={selection?.product.id === product.id}
      busy={busy || activeRun}
      onSave={() => void favorite(product)}
      onSelect={() => {
        navigate('guide')
        setQuantity(1)
        void action('/selection', { productId: product.id, quantity: 1 })
      }}
    />
  )
  const navigation = <nav aria-label="主导航">
    {(Object.keys(destinations) as Tab[]).map(item => {
      const Icon = destinations[item]
      return <button key={item} type="button" className={'nav-item' + (tab === item ? ' active' : '')}
        aria-label={names[item]} title={names[item]} aria-current={tab === item ? 'page' : undefined}
        onClick={() => navigate(item)}><Icon size={18} /><span>{desktopViewport && item === 'benefits' ? '优惠抢购' : names[item]}</span></button>
    })}
  </nav>
  return (
    <div className={`app-shell unified-shop chat-shell ${sidebarOpen?'sidebar-open':''} ${tab==='guide'?'chat-route':''} ${searchV2?'search-v2-mode':''}`}>
      <a className="skip-link" href="#shop-main">
        跳到主要内容
      </a>
      {desktopViewport && <aside className="workspace-rail" aria-label="工作区导航">
        <a className="rail-home" href="#guide" title="拾物工作区" aria-label="拾物工作区" onClick={() => navigate('guide')}><Layers size={19} /></a>
        {navigation}
        {!session && <button type="button" className="rail-account" aria-label="登录 / 注册" title="登录 / 注册"
          disabled={restoring || busy || activeRun || searchV2Busy} onClick={() => setLogin(true)}><CircleUserRound size={19} /></button>}
      </aside>}
      <aside className="sidebar" inert={!desktopViewport&&!sidebarOpen}>
        <button className="icon-button sidebar-close" aria-label="关闭侧栏" onClick={()=>setSidebarOpen(false)}><PanelLeft size={20}/></button>
        <a className="brand" href="#guide" onClick={() => navigate('guide')}>
          <span className="brand-mark"><ShoppingBag size={17} /></span>
          <span>
            拾物<span className="brand-subtitle">FIND YOUR EVERYDAY</span>
          </span>
        </a>
        <button className="nav-item new-chat" disabled={searchV2Busy || busy || !workspace?.conversationId || !!checkout?.pending || newConversationPending}
          onClick={()=>{if(searchV2){navigate('guide');setV2Command({kind:'reset',nonce:Date.now(),owner:csrf})}else void requestNewConversation()}}><SquarePen size={19}/>{newConversationPending ? '正在新建…' : '新对话'}</button>
        {!desktopViewport && navigation}

        {searchV2?<V2History key={csrf} csrf={csrf} ready={!!workspace?.conversationId} revision={v2Revision} onTitle={setThreadTitle} disabled={busy||searchV2Busy||!!checkout?.pending} onActivate={taskId=>{navigate('guide');setV2Command({kind:'activate',taskId,nonce:Date.now(),owner:csrf})}}/>:<ChatHistoryRail key={csrf} csrf={csrf} revision={`${workspace?.conversationId}:${workspace?.messages.length}`} current={archive?.id||workspace?.conversationId}
          onOpen={chat=>{void openConversation(chat)}}/>}
        <div className="sidebar-bottom"><small><FolderClosed size={15} /> 本地工作区</small>{!searchV2&&<button className="text-button" onClick={()=>setShowHistory(true)}>浏览全部记录</button>}</div>
      </aside>
      <div className="workspace">
        <header className="topbar">
          <div className="breadcrumb">
            <button className="icon-button" aria-label="切换侧栏" aria-expanded={searchV2&&desktopViewport?!sidebarOpen:sidebarOpen} onClick={()=>setSidebarOpen(v=>!v)}><PanelLeft size={20}/></button>
            <FolderClosed size={15} aria-hidden="true" /><span>{tab === 'guide' ? (archive?.title || (searchV2 && threadTitle) || '拾物 · AI 导购') : names[tab]}</span>
          </div>
          <div className="account-actions">
            {import.meta.env.VITE_LEGACY_UI === 'true' && <button className="button secondary small" disabled={activeRun||busy||searchV2Busy||!!checkout?.pending} aria-pressed={searchV2} onClick={()=>setSearchV2(v=>!v)}>{searchV2?'旧版入口':'体验新链路'}</button>}
            {(selection||checkout)&&<button className="icon-button" aria-label="打开商品与交易" onClick={()=>setTransactionOpen(true)}><ShoppingBag size={20}/></button>}
            {session ? (
              <>
                <span className="account-name">
                  <span className="avatar">{session.username[0]?.toUpperCase()}</span>
                  {session.username}
                </span>
                <button
                  className="icon-button"
                  disabled={busy || activeRun || searchV2Busy}
                  aria-label="退出登录"
                  onClick={() => void logout()}
                >
                  <LogOut size={18} />
                </button>
              </>
            ) : !desktopViewport && (
              <button
                className="button secondary small"
                disabled={restoring || busy || activeRun || searchV2Busy}
                onClick={() => setLogin(true)}
              >
                {restoring ? '检查会话…' : '登录 / 注册'}
              </button>
            )}
          </div>
        </header>
        <main id="shop-main">
          {searchV2&&<div className="v2-route" hidden={tab!=='guide'}><SearchAgentV2 key={csrf} csrf={csrf} onBusy={setSearchV2Busy} onExpired={expired} conversationId={workspace?.conversationId} blocked={busy||!!checkout?.pending||!workspace} command={v2Command} onCommandHandled={acknowledgeV2Command} onSnapshot={setV2Revision} onSelect={async value=>{setQuantity(value.quantity);return action('/search-agent-v2/selection',value)}} onInvalidate={()=>{setWorkspace(w=>w?{...w,selection:null,checkout:null}:w);setTransactionOpen(false)}}/></div>}
          {error && (
            <div role="alert" className="shop-error">
              {error}
              {!workspace && <button className="text-button" onClick={() => { setError(''); setWorkspaceRetry(value => value + 1) }}>重试连接</button>}
              <button className="text-button" onClick={() => setError('')}>
                收起
              </button>
            </div>
          )}
          {tab === 'guide' && !searchV2 && archive && <section className="archive-chat"><button className="button secondary" onClick={()=>setArchive(null)}>返回当前对话</button><p className="archive-notice">当前任务仍在执行或交易结果待确认，暂时只查看历史。处理完成后可继续这段对话。</p><button disabled={busy || receivingRun || !!checkout?.pending} onClick={()=>void openConversation(archive)}>继续这段对话</button>{!archive.messages.length && <p role="status">这段对话没有已保存的消息。</p>}{archive.messages.map(m=><article className={`chat-message ${m.role}`} key={m.requestId+m.role}><MessageBody text={m.content}/></article>)}</section>}
          {tab === 'guide' && !searchV2 && !archive && (
            <>
              <div className={`guide-grid ${selection || checkout ? 'has-checkout' : ''}`}>
                <section className="chat-panel" aria-label="导购对话">
                  <header>
                    <MessageCircle size={18} />
                    <strong>拾物 AI</strong>
                    <span>为你认真挑选</span>
                    <button className="conversation-button" disabled={busy || !workspace?.conversationId || !!checkout?.pending || newConversationPending}
                      onClick={() => void requestNewConversation()}>{newConversationPending ? '正在新建…' : '新建对话'}</button>
                    <button className="conversation-button" disabled={!workspace || busy} onClick={() => setShowHistory(true)}>历史对话</button>
                  </header>
                  <RecommendationMode value={recommendationCase} onChange={value=>{setRecommendationCase(value);setStepMode(false)}} csrf={csrf||''} disabled={busy||activeRun||!!checkout?.pending}/>
                  <div className="chat-history" onScroll={e=>{const node=e.currentTarget;followBottom.current=node.scrollHeight-node.scrollTop-node.clientHeight<80;setAway(!followBottom.current)}}>
                    {!workspace?.messages.length && !sending && (
                      <div className="chat-welcome">
                        <span className="welcome-star">
                          <Sparkles size={30} />
                        </span>
                        <h2>今天想找什么？</h2>
                        <p>
                          预算、品牌、使用场景，
                          <br />
                          告诉我你最在意的那一点。
                        </p>
                        <div className="prompt-chips">
                          {['找一台 3000 元以内的苹果手机', '想买一个适合宿舍的小型收纳盒'].map(
                            (text) => (
                              <button
                                disabled={busy || !workspace || receivingRun || newConversationPending}
                                key={text}
                                onClick={() => void ask(text)}
                              >
                                {text}
                                <ArrowRight size={14} />
                              </button>
                            ),
                          )}
                        </div>
                      </div>
                    )}
                    {workspace?.messages.map((m, i) => (
                      <div key={m.requestId + m.role + i} className={`chat-message ${m.role} ${m.source==='public_recommendation_demo'?'recommendation-demo':''}`}>
                        <small>{m.role === 'user' ? '你' : '拾物 AI'}</small>
                        {m.role === 'assistant' && !!m.cards?.length ? <>
                          <MessageBody text={m.content}/>
                          <div className="recommendation-table-wrap">
                            <table className="recommendation-table" aria-label="本轮商品推荐">
                              <thead><tr><th scope="col">商品与资料</th><th scope="col">价格</th><th scope="col">操作</th></tr></thead>
                              <tbody>{m.cards.map(product => renderCard(product, true))}</tbody>
                            </table>
                          </div>
                          <p className="recommendation-note">按本轮推荐顺序展示；价格、规格或库存缺失时，仍需进一步核验。</p>
                        </> : m.role === 'assistant' ? <MessageBody text={m.content} /> : <div className="message-copy">{m.content}</div>}
                        {!!m.flow?.length && <details className="message-flow"><summary>查看本轮执行记录</summary><Flow nodes={m.flow} /></details>}
                        {m.role==='assistant'&&<button className="message-copy-button icon-button" aria-label="复制回答" onClick={()=>{void navigator.clipboard.writeText(m.content).then(()=>setCopied(m.requestId)).catch(()=>setError('复制失败，请选择文字复制'))}}>{copied===m.requestId?<Check size={16}/>:<Copy size={16}/>}</button>}
                      </div>
                    ))}
                    {sending && !workspace?.messages.some(m=>m.requestId===sending.id) && <div className="chat-message user"><div className="message-copy">{sending.text}</div></div>}
                    {(streaming || sending) && (
                      <div className={`chat-message assistant ${receivingRun&&draft?'answer-generating':''}`}>
                        <small>拾物 AI</small>
                        <div className="message-copy">
                          {draft ? <MessageBody text={draft}/> : (
                            <span role="status">
                              <span className="thinking-dot"/> {partial?.status==='generating'?'正在组织回答…':workspace?.run?.nextStage || '正在思考…'}
                            </span>
                          )}
                        </div>
                      </div>
                    )}
                    {streamNotice && <p role="status" className="flow-empty">{streamNotice}</p>}
                    {workspace?.run?.status === 'clarification' && !workspace.messages.some(m => m.role === 'assistant' && m.content === workspace.run?.notice) && <article className="chat-message assistant"><MessageBody text={workspace.run.notice || '请补充你的需求。'} /></article>}
                    {workspace?.run && (activeRun || stepMode) && <RunPanel run={workspace.run} busy={busy} composerControls onCommand={(op, answer) => {
                      void action('/control/' + op, { runId: workspace.run!.id, revision: workspace.run!.revision, ...(answer ? { answer } : {}) })
                    }} />}
                    <div ref={end} />
                  </div>
                  {away&&<button className="jump-bottom icon-button" aria-label="回到最新消息" onClick={()=>{followBottom.current=true;end.current?.parentElement?.scrollTo({top:end.current.parentElement.scrollHeight,behavior:'smooth'});setAway(false)}}><ArrowDown size={18}/></button>}
                  <form
                    className="chat-composer"
                    onSubmit={(e) => {
                      e.preventDefault()
                      void ask()
                    }}
                  >
                    {!workspace && (
                      <div role="status" className="workspace-recovery">
                        <span>{restoring ? '正在恢复登录状态…' : error || '正在连接购物空间…'}</span>
                        {!restoring && error && <button type="button" className="text-button" onClick={() => { setError(''); setWorkspaceRetry(value => value + 1) }}>重新连接</button>}
                        {!restoring && !session && <button type="button" className="text-button" onClick={() => setLogin(true)}>登录恢复对话</button>}
                      </div>
                    )}
                    <label className="sr-only" htmlFor="shopping-message">
                      告诉我你想找什么
                    </label>
                    <textarea
                      ref={composer}
                      id="shopping-message"
                      placeholder={workspace?.run?.status === 'clarification' ? '在这里回答，也可以补充或修改需求…' : '想找什么？也可以继续问我…'}
                      maxLength={2000}
                      value={message}
                      onChange={(e) => setMessage(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key !== 'Enter' || e.shiftKey || e.nativeEvent.isComposing || e.nativeEvent.keyCode === 229) return
                        e.preventDefault()
                        if (!e.repeat && !busy && canChat && workspace && !checkout?.pending && message.trim()) {
                          e.currentTarget.form?.requestSubmit()
                        }
                      }}
                      rows={1}
                    />
                    <div>
                      <label className="debug-toggle"><input type="checkbox" checked={stepMode} disabled={busy || activeRun || !!recommendationCase}
                        onChange={e => setStepMode(e.target.checked)} />单步调试</label>
                      <small>{receivingRun ? '可以先写下一条，停止后发送' : 'Enter 发送 · Shift+Enter 换行'}</small>
                      {receivingRun ? <button type="button" className="send-button stop-button" aria-label="停止输出" disabled={busy||workspace?.run?.status==='pausing'} onClick={()=>void action('/control/pause',{runId:workspace!.run!.id,revision:workspace!.run!.revision})}><Square size={16} fill="currentColor"/></button> : <button
                        className="send-button"
                        aria-label="发送消息"
                        disabled={busy || !canChat || !workspace || !!checkout?.pending || !message.trim()}
                      >
                        <ArrowUp size={20} />
                      </button>}
                    </div>
                  </form>
                </section>

              </div>
            </>
          )}
                {transactionOpen && (selection || checkout) && <ShopDrawer title="商品与交易" onClose={()=>setTransactionOpen(false)}><aside className="shopping-panel" aria-label="商品与交易">
                  {selection && !checkout && (
                    <section className="checkout-card">
                      <div className="eyebrow">YOUR SELECTION</div>
                      <h3>{selection.product.title}</h3>
                      <p className="checkout-price">
                        {selection.product.priceMinor == null
                          ? '价格待确认'
                          : money(selection.product.priceMinor)}
                      </p>
                      {selection.product.priceKind === 'local_simulated' && <p className="local-payment-note">本地演示报价，非真实商家价格。</p>}
                      <label className="quantity-label">
                        数量
                        <input
                          type="number"
                          min={1}
                          max={20}
                          value={quantity}
                          onChange={(e) =>
                            setQuantity(Math.max(1, Math.min(20, Math.trunc(Number(e.target.value)) || 1)))
                          }
                        />
                      </label>
                      <button
                        className="button primary"
                        disabled={busy || !selection.product.purchasable}
                        onClick={() => {
                          if (!session) setLogin(true)
                          else
                            void action('/preview', { productId: selection.product.id, quantity })
                        }}
                      >
                        预览订单 <ArrowRight size={16} />
                      </button>
                      {!selection.product.purchasable && <p>暂不可下单，可以先收藏或继续挑选。</p>}
                    </section>
                  )}
                  {checkout && proposal && preview && (
                    <section className="checkout-card" aria-label="交易确认卡">
                      <div className="eyebrow">
                        {proposal.action === 'create_order' ? 'CONFIRM YOUR ORDER' : 'PAYMENT'}
                      </div>
                      <h2>{{ create_order: '确认这次选择', create_payment: '确认支付', cancel_order: '确认取消订单', create_refund: '确认退款明细与金额' }[proposal.action]}</h2>
                      <h3>
                        {preview.title ||
                          preview.order?.items?.map((i) => i.titleSnapshot).join('、') ||
                          '订单支付'}
                      </h3>
                      {preview.quantity && <p>数量 × {preview.quantity}</p>}
                      {preview.refundItems?.map(item => <p key={item.itemId}>{item.title} × {item.quantity} · {money(item.amountMinor)}</p>)}
                      {preview.reason && <p>原因：{preview.reason}</p>}
                      <p className="checkout-price">
                        {money(preview.payableMinor ?? preview.order?.payableMinor ?? 0)}
                      </p>
                      {proposal.action === 'create_order' && selection?.product.priceKind === 'local_simulated' && <p className="local-payment-note">本地演示报价，非真实商家价格。</p>}
                      {!result && (
                        <>
                          <p className="muted">
                            {checkout.pending
                              ? proposal.action === 'create_order' ? '正在确认订单状态，请稍候。' : '结果尚未确认，请先回查，勿重复下单。'
                              : checkout.outcome?.message || '请核对商品与金额，确认后才会提交。'}
                          </p>
                          {checkout.pending && proposal.action !== 'create_order' && checkout.outcome?.message && <p>{checkout.outcome.message}</p>}
                          {!(proposal.action === 'create_order' && checkout.pending) && <button
                            className="button primary"
                            disabled={busy || checkout.pending || checkout.outcome?.status === 'rejected'}
                            onClick={() =>
                              void action('/confirm', { confirmationId: proposal.confirmationId })
                            }
                          >
                            {{ create_order: '确认下单', create_payment: '确认发起支付', cancel_order: '确认取消订单', create_refund: '确认申请退款' }[proposal.action]}
                          </button>}
                          {proposal.action === 'create_order' && orderRecovery.slow && <p role="status">确认时间较长，可刷新订单状态。</p>}
                          {(proposal.action !== 'create_order' || orderRecovery.slow) && <button
                            className="button secondary"
                            disabled={busy || (proposal.action === 'create_order' && orderRecovery.reading)}
                            onClick={() =>
                              proposal.action === 'create_order' ? void orderRecovery.refresh()
                                : void action('/reconcile', { confirmationId: proposal.confirmationId })
                            }
                          >
                            {proposal.action === 'create_order' ? '刷新订单状态' : '回查结果'}
                          </button>}
                          {isTabOrder(checkout) && checkout.pending && orderRecovery.slow && (
                            <button className="button secondary" disabled={busy || orderRecovery.reading}
                              onClick={() => void action('/confirm', { confirmationId: proposal.confirmationId })}>
                              按原确认号重试
                            </button>
                          )}
                          {checkout.outcome?.status === 'rejected' && selection && (
                            <button className="button secondary" disabled={busy}
                              onClick={() => void action('/preview', { productId: selection.product.id, quantity })}>
                              重新预览订单
                            </button>
                          )}
                        </>
                      )}
                      {result && (
                        <>
                          <p className="receipt-success">
                            <Check size={17} />
                            {{ create_order: '订单已创建', create_payment: '支付单已创建', cancel_order: '订单已取消', create_refund: '退款申请已创建' }[proposal.action]}
                          </p>
                          <p>订单号：{result.orderNo || result.orderId || result.id}</p>
                          {proposal.action === 'create_order' && result.id && (
                            <button
                              className="button primary"
                              disabled={busy}
                              onClick={() => void pay(result.id!, true)}
                            >
                              去支付 <ArrowRight size={16} />
                            </button>
                          )}
                          {['create_payment', 'create_refund'].includes(proposal.action) && result.id && (
                            <>
                            <button
                              className="button primary"
                              disabled={busy || !simulation || paid}
                              onClick={() => void simulate(result.id!)}
                            >
                              {paid ? '结果已更新' : proposal.action === 'create_refund' ? '本地模拟退款成功' : '本地模拟支付成功'}
                            </button>
                            {!paid && simulation !== true && (
                              <p className="local-payment-note" role="status">
                                {simulation === null ? '暂未取得模拟支付状态，正在重试。' : '当前服务未开启本地支付模拟。'}
                                <button className="button secondary" disabled={busy}
                                  onClick={() => setSimulationRetry(value => value + 1)}>
                                  重新检查支付状态
                                </button>
                              </p>
                            )}
                            </>
                          )}
                          <button className="button secondary" onClick={() => navigate('orders')}>
                            查看我的订单
                          </button>
                        </>
                      )}
                      {proposal.action === 'create_payment' && (
                        <p className="local-payment-note">仅本地模拟，不扣款、不接真实支付。</p>
                      )}
                    </section>
                  )}
                  <Suspense fallback={<p role="status">加载中…</p>}><TransactionBackendObserver
                    key={csrf}
                    csrf={csrf}
                    loggedIn={!!session}
                    recording={recordJava}
                    onRecordingChange={setRecordJava}
                    scope={activeTransactionScope}
                  /></Suspense>
                </aside></ShopDrawer>}
          {tab === 'favorites' && (
            <section>
              <div className="shop-section-heading">
                <div>
                  <div className="eyebrow">SAVED FOR LATER</div>
                  <h1>先收藏，再心动</h1>
                  <p>喜欢的好物，留着慢慢挑。</p>
                </div>
              </div>
              {!session ? (
                <div className="shop-empty">
                  <Bookmark size={36} />
                  <h2>把喜欢的商品留下来</h2>
                  <button className="button primary" onClick={() => setLogin(true)}>
                    登录查看收藏
                  </button>
                </div>
              ) : favorites.length ? (
                <div className="favorites-grid">{favorites.map((p) => renderCard(p))}</div>
              ) : (
                <div className="shop-empty">
                  <Bookmark size={36} />
                  <h2>还没有收藏</h2>
                  <p>商品卡片上的书签，可以替你记住心动。</p>
                  <button className="button secondary" onClick={() => navigate('guide')}>
                    去发现好物
                  </button>
                </div>
              )}
            </section>
          )}
          {tab === 'orders' && (
            <Suspense fallback={<p role="status">加载中…</p>}><Orders
              key={session?.csrfToken ?? 'guest'}
              session={session}
              onLogin={() => setLogin(true)}
              onExpired={expired}
              onPay={(id) => void pay(id)}
              onAfterSale={(path, body) => { navigate('guide'); void action(path, body) }}
            /></Suspense>
          )}
          {tab === 'benefits' && <Suspense fallback={<p role="status">加载中…</p>}><Benefits key={session?.csrfToken ?? 'guest'} csrf={csrf} loggedIn={!!session} onLogin={() => setLogin(true)} /></Suspense>}
          <footer className="page-footer">
            <span>拾物 · 好选择，从聊聊开始</span>
            <span>本地交易体验 · 不提供真实支付</span>
          </footer>
        </main>
      </div>
      {showHistory && <Suspense fallback={<p role="status">加载中…</p>}><ConversationHistory key={session?.username ?? 'guest'} csrf={csrf} onClose={() => setShowHistory(false)} onContinue={chat => { setShowHistory(false); void openConversation(chat) }} /></Suspense>}
      {login && (
        <AuthDialog
          onClose={() => setLogin(false)}
          onSession={(value) => {
            // Retire the guest workspace in the same render as the new identity.
            // Its conversation ID must not start authenticated reads before bootstrap.
            setWorkspace(null)
            setGuestCsrf('')
            setSession(value)
            setRestoring(false)
            setLogin(false)
            setError('')
          }}
        />
      )}
    </div>
  )
}
