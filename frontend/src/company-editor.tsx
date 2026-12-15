import { useState } from 'react'
import type { FormEvent } from 'react'
import { useWrite } from './api'
import { formValues } from './company-fields'
import type { Field, Values } from './company-fields'
import { Modal, Problem } from './ui'

export function CompanyEditor({title, fields, initial, path, close, projects}: {
  title: string; fields: Field[]; initial?: Values; path: string; close: () => void
  projects?: {id: number; name: string}[]
}) {
  const [values, setValues] = useState<Record<string, string>>(() => Object.fromEntries([
    ...fields.map(field => [field.key, String(initial?.[field.key] ?? field.defaultValue ?? '')]),
    ['project_id', String(initial?.project_id ?? '')],
  ]))
  const [error, setError] = useState<Error>()
  const save = useWrite<unknown, Values>(path, initial ? 'PATCH' : 'POST')
  const update = (key: string, value: string) => setValues(previous => ({...previous, [key]: value}))
  function submit(event: FormEvent) {
    event.preventDefault()
    setError(undefined)
    try {
      const data = formValues(fields, values, !!initial)
      if (projects) {
        if (data.basis === 'project_experience' && !values.project_id) throw new Error('Choose a supporting project.')
        data.project_id = data.basis === 'project_experience' ? Number(values.project_id) : null
      }
      save.mutate(data, {onSuccess: close})
    } catch (problem) {
      if (problem instanceof Error) setError(problem)
    }
  }
  return <Modal open title={title} description="Enter the company record and its source reference where available." onOpenChange={open => {if (!open) close()}}>
    <form className="form" onSubmit={submit}>
      {(error || save.error) && <Problem error={error || save.error} />}
      {fields.map(field => {
        const retained = !!initial && field.key === 'registration_number'
        const value = values[field.key]
        return <label key={field.key}>{field.label}
          {field.type === 'select' ? <select value={value} onChange={event => update(field.key, event.target.value)}>
            {field.options?.map(option => <option key={option} value={option}>{option.replaceAll('_', ' ')}</option>)}
          </select> : field.type === 'notes' ? <textarea rows={3} value={value} onChange={event => update(field.key, event.target.value)} /> :
            <input type={field.type === 'date' || field.type === 'url' ? field.type : 'text'} value={value}
              inputMode={field.type === 'number' ? 'numeric' : undefined}
              required={field.required && !retained} onChange={event => update(field.key, event.target.value)} />}
          {retained ? <small>Current identifier {String(initial.masked_registration_number)}. Leave blank to retain it.</small> :
            (field.hint || field.type === 'money' || field.type === 'tags') && <small>
              {field.hint ?? (field.type === 'money' ? 'Enter a decimal amount. INR also accepts lakh and crore.' : 'Separate entries with commas.')}
            </small>}
        </label>
      })}
      {projects && values.basis === 'project_experience' && <label>Supporting project
        <select value={values.project_id} required onChange={event => update('project_id', event.target.value)}>
          <option value="">Select a project</option>{projects.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
        </select>
      </label>}
      <div className="actions"><button className="button primary" disabled={save.isPending} type="submit">{save.isPending ? 'Saving…' : 'Save'}</button></div>
    </form>
  </Modal>
}

export function CompanyConfirmation({title, description, path, close}: {title: string; description: string; path: string; close: () => void}) {
  const action = useWrite<unknown, undefined>(path)
  return <Modal open title={title} description={description} onOpenChange={open => {if (!open) close()}}>
    {action.error && <Problem error={action.error} />}
    <div className="actions"><button className="button" onClick={close}>Cancel</button>
      <button className="button primary" disabled={action.isPending} onClick={() => action.mutate(undefined, {onSuccess: close})}>{title}</button></div>
  </Modal>
}
