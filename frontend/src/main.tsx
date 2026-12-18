import { lazy, StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter, Link, Navigate, Route, Routes } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import '@fontsource-variable/inter'
import '@fontsource/ibm-plex-mono/400.css'
import './styles.css'
import { Shell } from './shell'
import { HelpCenter } from './onboarding'
import { Empty, ToastProvider } from './ui'

const Dashboard = lazy(() => import('./tenders').then(module => ({default: module.Dashboard})))
const Watchlist = lazy(() => import('./tenders').then(module => ({default: module.Watchlist})))
const TenderDetails = lazy(() => import('./tender-detail').then(module => ({default: module.TenderDetails})))
const Analyze = lazy(() => import('./analysis').then(module => ({default: module.Analyze})))
const Documents = lazy(() => import('./analysis').then(module => ({default: module.Documents})))
const Eligibility = lazy(() => import('./eligibility').then(module => ({default: module.Eligibility})))
const CompanyProfile = lazy(() => import('./company').then(module => ({default: module.CompanyProfile})))
const Assessment = lazy(() => import('./assessment').then(module => ({default: module.Assessment})))
const DocumentReadiness = lazy(() => import('./readiness').then(module => ({default: module.DocumentReadiness})))
const Workflows = () => import('./workflows')
const Amendments = lazy(() => Workflows().then(module => ({default: module.Amendments})))
const AmendmentDetail = lazy(() => Workflows().then(module => ({default: module.AmendmentDetail})))
const Checklist = lazy(() => Workflows().then(module => ({default: module.Checklist})))
const Alerts = lazy(() => Workflows().then(module => ({default: module.Alerts})))
const History = lazy(() => Workflows().then(module => ({default: module.History})))

const client = new QueryClient({defaultOptions: {queries: {staleTime: 15_000, retry: 1}}})

createRoot(document.getElementById('root')!).render(
  <StrictMode><QueryClientProvider client={client}><BrowserRouter><ToastProvider><Routes>
    <Route element={<Shell />}>
      <Route index element={<Dashboard />} />
      <Route path="watchlist" element={<Watchlist />} />
      <Route path="tenders" element={<Watchlist registered />} />
      <Route path="tenders/:id" element={<TenderDetails />} />
      <Route path="analyze/:id?" element={<Analyze />} />
      <Route path="eligibility" element={<Eligibility />} />
      <Route path="company" element={<CompanyProfile />} />
      <Route path="assessment" element={<Assessment />} />
      <Route path="document-readiness" element={<DocumentReadiness />} />
      <Route path="amendments" element={<Amendments />} />
      <Route path="amendments/:id" element={<AmendmentDetail />} />
      <Route path="checklist" element={<Checklist />} />
      <Route path="alerts" element={<Alerts />} />
      <Route path="history" element={<History />} />
      <Route path="documents" element={<Documents />} />
      <Route path="help" element={<HelpCenter />} />
      <Route path="dashboard" element={<Navigate to="/" replace />} />
      <Route path="*" element={<Empty title="Page not found" actions={<Link className="button" to="/">Return to dashboard</Link>} />} />
    </Route>
  </Routes></ToastProvider></BrowserRouter></QueryClientProvider></StrictMode>,
)
