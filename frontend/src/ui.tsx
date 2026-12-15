import * as Dialog from '@radix-ui/react-dialog'
import { ArrowRight, CircleAlert, FolderOpen, X } from 'lucide-react'
import { createContext, useContext, useEffect, useState } from 'react'
import type { ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { format, parseISO } from 'date-fns'

export function human(value?: string | null, utc = false) {
  if (!value) return '—'
  const day = /^(\d{4}-\d{2}-\d{2})(?=$|[T ])/.exec(value)
  if (!day) return value
  const date = parseISO(day[1])
  if (Number.isNaN(date.getTime())) return value
  const clock = /[T ](\d\d):(\d\d)(?::(\d\d)(\.\d+)?)?(Z|[+-]\d\d:?\d\d)?/.exec(value)
  const prefix = format(date, 'dd MMM yyyy')
  if (!clock) return prefix
  const hour = Number(clock[1])
  const precision = clock[3] && (clock[3] !== '00' || clock[4]) ? ':' + clock[3] + (clock[4] || '') : ''
  return `${prefix}, ${hour % 12 || 12}:${clock[2]}${precision} ${hour < 12 ? 'AM' : 'PM'}${clock[5] || utc ? ' ' + (clock[5] === 'Z' || utc ? 'UTC' : clock[5]) : ''}`
}

export const label = (value?: string | null) => value ? value.replaceAll('_', ' ').replace(/^./, c => c.toUpperCase()) : '—'
export const errorText = (error: unknown) => error instanceof Error ? error.message : 'An unexpected local error occurred.'
export const statusTone = (status?: string | null) =>
  ['ready_to_apply', 'verified', 'applied', 'completed', 'tender'].includes(status || '') ? 'green' :
  ['conflict', 'high', 'rejected'].includes(status || '') ? 'red' :
  ['manual_review', 'pending', 'unmatched_tender', 'insufficient_evidence'].includes(status || '') ? 'amber' : 'blue'

export function Badge({children, tone = 'neutral'}: {children: ReactNode; tone?: string}) {
  return <span className={`badge badge-${tone}`}>{children}</span>
}

export function PageHeading({title, subtitle, action}: {title: string; subtitle?: string; action?: ReactNode}) {
  return <div className="page-heading"><div><h1>{title}</h1>{subtitle && <p>{subtitle}</p>}</div>{action}</div>
}

export function Section({title, action, children, className = ''}: {title: string; action?: ReactNode; children: ReactNode; className?: string}) {
  return <section className={`panel ${className}`}><div className="panel-head"><h2>{title}</h2>{action}</div>{children}</section>
}

export function Empty({title, description, actions}: {title: string; description?: string; actions?: ReactNode}) {
  return <div className="empty"><FolderOpen size={22} aria-hidden /><h3>{title}</h3>{description && <p>{description}</p>}{actions && <div className="actions">{actions}</div>}</div>
}

export function Problem({error}: {error: unknown}) {
  return <div role="alert" className="problem"><CircleAlert size={17} /> <span>{errorText(error)}</span></div>
}

export function Skeleton() {
  return <div className="skeleton" role="status" aria-label="Loading"><i /><i /><i /></div>
}

export function Modal({title, description, open, onOpenChange, children, drawer = false}: {
  title: string; description: string; open: boolean; onOpenChange: (open: boolean) => void; children: ReactNode; drawer?: boolean
}) {
  return <Dialog.Root open={open} onOpenChange={onOpenChange}>
    <Dialog.Portal><Dialog.Overlay className="overlay" /><Dialog.Content className={drawer ? 'dialog drawer' : 'dialog'}>
      <div className="dialog-heading"><Dialog.Title>{title}</Dialog.Title>
        <Dialog.Close aria-label="Close dialog" className="icon-button"><X size={18} /></Dialog.Close></div>
      <Dialog.Description>{description}</Dialog.Description>
      {children}
    </Dialog.Content></Dialog.Portal>
  </Dialog.Root>
}

const ToastContext = createContext<(value: string) => void>(() => undefined)
export function ToastProvider({children}: {children: ReactNode}) {
  const [message, setMessage] = useState('')
  useEffect(() => {
    if (!message) return
    const timer = window.setTimeout(() => setMessage(''), 4200)
    return () => window.clearTimeout(timer)
  }, [message])
  return <ToastContext.Provider value={setMessage}>{children}<div className="toast-region" role="status">{message && <div className="toast">{message}<button className="icon-button" aria-label="Dismiss notification" onClick={() => setMessage('')}><X size={16} /></button></div>}</div></ToastContext.Provider>
}
export const useToast = () => useContext(ToastContext)

export function TextLink({to, children}: {to: string; children: ReactNode}) {
  return <Link className="text-link" to={to}>{children}<ArrowRight size={14} aria-hidden /></Link>
}

export function useFilter(defaultValue: string, key = 'filter') {
  const [params, setParams] = useSearchParams()
  return [params.get(key) || defaultValue, (filter: string) => {
    const updated = new URLSearchParams(params)
    if (key === 'tab') updated.delete('filter')
    updated.set(key, filter)
    setParams(updated)
  }] as const
}

export function FilterTabs({options, value, onChange}: {options: Record<string, string>; value: string; onChange: (value: string) => void}) {
  return <div className="filter-tabs" role="group" aria-label="View filter">
    {Object.entries(options).map(([key, text]) => <button key={key} aria-pressed={key === value} onClick={() => onChange(key)}>{text}</button>)}
  </div>
}

export function Citation({documentId, page, filename}: {documentId?: number | null; page?: number | null; filename?: string | null}) {
  const text = [filename || 'Source document', page ? `Page ${page}` : null].filter(Boolean).join(' · ')
  return documentId ? <TextLink to={`/analyze/${documentId}?page=${page || 1}`}>{text}</TextLink> : <span className="muted">{text}</span>
}
