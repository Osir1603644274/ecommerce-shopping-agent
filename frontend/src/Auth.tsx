import { useEffect, useRef, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { ArrowRight, Eye, EyeOff, LoaderCircle, ShieldCheck, ShoppingBag, X } from 'lucide-react'
import { api, errorMessage } from './lib/api'
import { parseSession } from './lib/orders'
import type { Session } from './lib/orders'

let restoreInFlight: Promise<Session> | null = null
export function restoreSession() {
  // Share StrictMode's overlapping session bootstrap requests.
  if (!restoreInFlight)
    restoreInFlight = api('/me')
      .then(parseSession)
      .finally(() => {
        restoreInFlight = null
      })
  return restoreInFlight
}
export function Modal({
  children,
  onClose,
  className,
  label,
  busy = false,
}: {
  children: ReactNode
  onClose: () => void
  className: string
  label: string
  busy?: boolean
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const returnFocus = useRef<HTMLElement | null>(null)
  useEffect(() => {
    const dialog = ref.current
    if (!returnFocus.current && document.activeElement instanceof HTMLElement)
      returnFocus.current = document.activeElement
    dialog?.showModal()
    return () => {
      dialog?.close()
      if (returnFocus.current?.isConnected) returnFocus.current.focus()
    }
  }, [])
  return (
    <dialog
      ref={ref}
      className={className}
      aria-label={label}
      onCancel={(event) => {
        event.preventDefault()
        if (!busy) onClose()
      }}
    >
      <button
        className="icon-button dialog-close"
        aria-label="关闭窗口"
        onClick={onClose}
        disabled={busy}
      >
        <X size={20} />
      </button>
      {children}
    </dialog>
  )
}
export function AuthDialog({
  onClose,
  onSession,
}: {
  onClose: () => void
  onSession: (value: Session) => void
}) {
  const [register, setRegister] = useState(false)
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [visible, setVisible] = useState(false)
  const [error, setError] = useState('')
  const [pending, setPending] = useState(false)
  const busy = useRef(false)
  const controller = useRef<AbortController | null>(null)
  useEffect(() => () => controller.current?.abort(), [])
  async function submit(event: FormEvent) {
    event.preventDefault()
    if (busy.current) return
    if (register && password !== confirm) {
      setError('两次输入的密码不一致')
      return
    }
    busy.current = true
    setPending(true)
    setError('')
    const request = new AbortController()
    controller.current = request
    try {
      const result = parseSession(
        await api(register ? '/register' : '/login', {
          method: 'POST',
          body: JSON.stringify({ username: username.trim(), password }),
          signal: request.signal,
        }),
      )
      if (!request.signal.aborted) {
        setPassword('')
        setConfirm('')
        onSession(result)
      }
    } catch (caught) {
      if (!request.signal.aborted) setError(errorMessage(caught))
    } finally {
      busy.current = false
      if (!request.signal.aborted) setPending(false)
    }
  }
  return (
    <Modal
      label={register ? '注册账户' : '登录账户'}
      className="auth-dialog"
      onClose={onClose}
      busy={pending}
    >
      <div className="auth-symbol">
        <ShoppingBag size={27} />
      </div>
      <div className="eyebrow">YOUR SHOPPING, TOGETHER</div>
      <h2>{register ? '开始记录每一次好选择' : '欢迎回来'}</h2>
      <p className="muted">
        {register ? '创建账户，查看属于你的订单。' : '登录后，继续查看你的真实订单。'}
      </p>
      <form onSubmit={(event) => void submit(event)}>
        <label htmlFor="username">用户名</label>
        <input
          id="username"
          name="username"
          value={username}
          onChange={(event) => setUsername(event.target.value)}
          required
          minLength={3}
          maxLength={64}
          pattern="[A-Za-z0-9._\-]+"
          autoComplete="username"
          placeholder="请输入用户名"
          disabled={pending}
        />
        <small className="field-hint">3–64 位字母、数字、点、下划线或短横线</small>
        <label htmlFor="password">密码</label>
        <div className="password-field">
          <input
            id="password"
            name="password"
            type={visible ? 'text' : 'password'}
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            required
            minLength={8}
            maxLength={128}
            autoComplete={register ? 'new-password' : 'current-password'}
            placeholder="至少 8 位字符"
            disabled={pending}
          />
          <button
            type="button"
            className="icon-button"
            aria-label={visible ? '隐藏密码' : '显示密码'}
            onClick={() => setVisible((value) => !value)}
          >
            {visible ? <EyeOff size={18} /> : <Eye size={18} />}
          </button>
        </div>
        {register && (
          <>
            <label htmlFor="confirm">确认密码</label>
            <input
              id="confirm"
              type="password"
              value={confirm}
              onChange={(event) => setConfirm(event.target.value)}
              required
              autoComplete="new-password"
              disabled={pending}
            />
          </>
        )}
        {error && (
          <p className="form-error" role="alert">
            {error}
          </p>
        )}
        <button className="button primary auth-submit" type="submit" disabled={pending}>
          {pending ? <LoaderCircle className="spin" size={18} /> : <ArrowRight size={18} />}
          {pending ? '正在验证…' : register ? '注册并登录' : '登录账户'}
        </button>
      </form>
      <p className="auth-switch">
        {register ? '已经有账户？' : '还没有账户？'}
        <button
          className="text-button"
          disabled={pending}
          onClick={() => {
            setRegister((value) => !value)
            setError('')
            setPassword('')
            setConfirm('')
          }}
        >
          {register ? '去登录' : '创建账户'}
        </button>
      </p>
      <p className="security-note">
        <ShieldCheck size={15} />
        使用 HttpOnly 会话，JWT 不会存入浏览器。
      </p>
    </Modal>
  )
}

