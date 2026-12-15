import { useForm } from 'react-hook-form'
import { zodResolver } from '@hookform/resolvers/zod'
import { useNavigate } from 'react-router-dom'
import { z } from 'zod'
import { useWrite } from './api'
import type { Metadata } from './api'
import { Modal, Problem, useToast } from './ui'

const registration = z.object({
  tender_id: z.string().trim().min(1, 'Enter a tender ID.').max(200).regex(/[\p{L}\p{N}]/u, 'Include a letter or number.'),
  title: z.string().max(1000), issuing_organization: z.string().max(1000),
  date: z.string(), time: z.string(), zone: z.string(),
}).superRefine((values, context) => {
  if (values.time && !values.date) context.addIssue({code: 'custom', path: ['date'], message: 'Select a date before entering a time.'})
  if (values.zone && !values.time) context.addIssue({code: 'custom', path: ['time'], message: 'Select a time before adding an offset.'})
  if (values.zone && !/^(?:Z|[+-](?:0\d|1[0-3]):[0-5]\d|[+-]14:00)$/.test(values.zone))
    context.addIssue({code: 'custom', path: ['zone'], message: 'Use Z or an offset such as +05:30.'})
})
type Registration = z.infer<typeof registration>

export function RegisterDialog({open, onOpenChange, metadata, analysisId, deadlineReview}: {
  open: boolean; onOpenChange: (open: boolean) => void; metadata?: Metadata; analysisId?: number; deadlineReview?: string
}) {
  const raw = metadata?.bid_submission_deadline || ''
  const parsed = /^(\d{4}-\d{2}-\d{2})(?:[T ](\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)(Z|[+-]\d\d:\d\d)?)?$/.exec(raw)
  const form = useForm<Registration>({resolver: zodResolver(registration), defaultValues: {
    tender_id: metadata?.tender_id || '', title: metadata?.tender_title || '', issuing_organization: metadata?.issuing_organization || '',
    date: parsed?.[1] || '', time: parsed?.[2] || '', zone: parsed?.[3] || '',
  }})
  const mutation = useWrite<{id: number}, object>('/tenders')
  const toast = useToast()
  const navigate = useNavigate()
  const field = (key: keyof Registration, name: string, type = 'text', placeholder?: string) =>
    <label>{name}<input type={type} step={type === 'time' ? 'any' : undefined} placeholder={placeholder}
      aria-invalid={!!form.formState.errors[key]} {...form.register(key)} />
      {form.formState.errors[key] && <span className="form-error" role="alert">{form.formState.errors[key]?.message}</span>}
    </label>
  return <Modal title="Register tender" description={metadata ? 'Review the AI-extracted metadata before saving.' : 'Enter the registered bid details manually.'} open={open} onOpenChange={onOpenChange}>
    <form className="form" onSubmit={form.handleSubmit(values => {
      const deadline = values.date ? values.date + (values.time ? 'T' + values.time + values.zone : '') : null
      mutation.mutate({tender_id: values.tender_id, title: values.title || null, issuing_organization: values.issuing_organization || null,
        submission_deadline: deadline, analysis_id: analysisId ?? null}, {onSuccess: row => {
        toast('Tender registered.'); onOpenChange(false); navigate(`/tenders/${row.id}`)
      }})
    })}>
      {field('tender_id', 'Tender ID')}{field('title', 'Tender title')}{field('issuing_organization', 'Issuing organization')}
      {deadlineReview && <p className="review-note">{deadlineReview} Enter a deadline after checking the source.</p>}
      <div className="form-grid">{field('date', 'Submission date', 'date')}{field('time', 'Submission time', 'time')}</div>
      {field('zone', 'Time zone (optional UTC offset)', 'text', '+05:30')}
      {raw && !parsed && <p className="muted">Extracted deadline: {raw}. Enter a date and time to register it.</p>}
      {mutation.error && <Problem error={mutation.error} />}
      <div className="actions"><button className="button primary" disabled={mutation.isPending}>Register tender</button></div>
    </form>
  </Modal>
}

