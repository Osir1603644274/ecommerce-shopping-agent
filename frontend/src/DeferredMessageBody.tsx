import { lazy, Suspense } from 'react'

const MarkdownBody = lazy(() => import('./MessageBody').then(module => ({ default: module.MessageBody })))

export function MessageBody({ text }: { text: string }) {
  return <Suspense fallback={<div className="message-copy">{text}</div>}>
    <MarkdownBody text={text} />
  </Suspense>
}
