import { expect, test } from '@playwright/test'

function fixturePdf(eligibility = false, companyProof = false, syntheticAmendment = false) {
  const stream = (text: string) => {
    const content = `BT /F1 9 Tf 40 730 Td (${text.split('\n').join(') Tj 0 -14 Td (')}) Tj ET`
    return `<< /Length ${content.length} >>\nstream\n${content}\nendstream`
  }
  const objects = [
    '<< /Type /Catalog /Pages 2 0 R >>',
    '<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>',
    '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 790] /Resources << /Font << /F1 5 0 R >> >> /Contents 6 0 R >>',
    '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 790] /Resources << /Font << /F1 5 0 R >> >> /Contents 7 0 R >>',
    '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
    stream(syntheticAmendment ? 'SYNTHETIC CORRIGENDUM - ELIG-BROWSER' : companyProof ? 'Fictional Example Company' : eligibility ? 'Eligibility Criteria' : 'Fictional cloud tender corrigendum - Tender ID: DEMO-CLOUD-01'),
    stream(syntheticAmendment ? 'Annual turnover: Previous: at least INR 10 crore; Revised: at least INR 20 crore.' : companyProof ? 'Incorporation certificate - fictional browser fixture' :
      eligibility ? 'The bidder must have at least INR 10 crore turnover for the financial year ending 31 March 2017.\nThe bidder shall submit an incorporation certificate.' :
      'Bid submission deadline has been extended from 9 December 2026 at 15:30 to 22 December 2026 at 15:30.'),
  ]
  let pdf = '%PDF-1.4\n'
  const offsets: number[] = []
  objects.forEach((object, index) => {
    offsets.push(pdf.length)
    pdf += `${index + 1} 0 obj\n${object}\nendobj\n`
  })
  const crossReference = pdf.length
  pdf += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`
  pdf += offsets.map(offset => `${String(offset).padStart(10, '0')} 00000 n \n`).join('')
  pdf += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${crossReference}\n%%EOF\n`
  return Buffer.from(pdf, 'ascii')
}

test.describe.configure({mode: 'serial'})

test('register, upload, verify evidence, approve, and complete a checklist task', async ({page}, testInfo) => {
  await page.goto('/')
  await expect(page.getByRole('heading', {name: 'Dashboard', exact: true})).toBeVisible()
  await page.getByRole('link', {name: 'Register tender', exact: true}).click()
  await page.getByRole('button', {name: 'Register tender', exact: true}).click()
  const form = page.getByRole('dialog', {name: 'Register tender'})
  await form.getByLabel('Tender ID').fill('DEMO-CLOUD-01')
  await form.getByLabel('Tender title').fill('Managed Cloud Services')
  await form.getByLabel('Issuing organization').fill('Example Public Services Agency')
  await form.getByLabel('Submission date').fill('2026-12-09')
  await form.getByLabel('Submission time').fill('15:30')
  await form.getByRole('button', {name: 'Register tender'}).click()
  await expect(page.getByRole('heading', {name: 'Managed Cloud Services'})).toBeVisible()

  const nav = page.getByRole('navigation', {name: 'Main navigation'})
  await nav.getByRole('link', {name: 'Analyze Document'}).click()
  await page.getByLabel('Choose PDF').setInputFiles({name: 'fictional-cloud-corrigendum.pdf', mimeType: 'application/pdf', buffer: fixturePdf()})
  await expect(page.getByText('2 pages', {exact: true})).toBeVisible()
  await page.getByRole('button', {name: 'Analyze with AI'}).click()
  await expect(page.getByRole('heading', {name: 'Document overview'})).toBeVisible()
  await page.getByRole('button', {name: 'Changes', exact: true}).click()
  await page.getByRole('button', {name: 'View page 2'}).first().click()
  await expect(page.getByText('Page 2 of 2')).toBeVisible()
  await page.getByRole('button', {name: 'Extracted text', exact: true}).click()
  await expect(page.getByRole('region', {name: 'PDF page preview'})).toContainText('Bid submission deadline')
  await nav.getByRole('link', {name: 'Amendments', exact: true}).click()
  await expect(page.getByText('Extended by 13 days')).toBeVisible()
  for (const theme of ['light', 'dark']) {
    await page.getByRole('combobox', {name: 'Theme preference'}).selectOption(theme)
    await expect(page.locator('html')).toHaveAttribute('data-theme', theme)
    await page.screenshot({path: testInfo.outputPath(`${theme}-amendment-review.png`), fullPage: true})
  }
  await page.getByRole('button', {name: 'Apply amendment', exact: true}).click()
  await page.getByRole('dialog', {name: 'Apply amendment'}).getByRole('button', {name: 'Confirm application'}).click()
  await expect(page.getByText('Deadline applied. Alert and checklist created.')).toBeVisible()
  await nav.getByRole('link', {name: 'Alerts', exact: true}).click()
  await expect(page.getByRole('heading', {name: /Deadline extended/})).toHaveCount(1)
  await page.getByRole('button', {name: 'Mark as read', exact: true}).click()
  await expect(page.getByText('0 unread', {exact: false})).toBeVisible()
  await nav.getByRole('link', {name: 'Checklist', exact: true}).click()
  await expect(page.getByRole('button', {name: 'Mark complete'})).toHaveCount(3)
  await page.getByRole('button', {name: 'Mark complete'}).first().click()
  await page.getByRole('button', {name: 'Completed', exact: true}).click()
  await expect(page.getByRole('button', {name: 'Reopen task'})).toHaveCount(1)
  await nav.getByRole('link', {name: 'Analyze Document'}).click()
  await page.getByLabel('Choose PDF').setInputFiles({name: 'renamed.pdf', mimeType: 'application/pdf', buffer: fixturePdf()})
  await expect(page.getByText('Duplicate upload', {exact: true})).toBeVisible()
  await page.getByRole('button', {name: 'Reprocess saved PDF'}).click()
  await page.getByRole('button', {name: 'Accept corrected analysis'}).click()
  await page.getByRole('button', {name: 'Confirm acceptance'}).click()
  await expect(page.getByText('Corrected analysis accepted.')).toBeVisible()
  await nav.getByRole('link', {name: 'Document History'}).click()
  await expect(page.getByRole('row')).toHaveCount(2)
})

test('extracts eligibility explicitly, filters criteria, and links evidence to the PDF', async ({page}) => {
  await page.goto('/analyze')
  await page.getByLabel('Choose PDF').setInputFiles({name: 'original-tender.pdf', mimeType: 'application/pdf', buffer: fixturePdf(true)})
  await page.getByRole('button', {name: 'Analyze with AI'}).click()
  await page.getByText('Tender title evidence', {exact: true}).click()
  await page.getByRole('button', {name: 'Next PDF page'}).click()
  await expect(page.getByText('Page 2 of 2')).toBeVisible()
  await page.getByRole('button', {name: 'View page 1'}).click()
  await expect(page.getByText('Page 1 of 2')).toBeVisible()
  await page.getByRole('button', {name: 'Review and register tender'}).click()
  await page.getByRole('dialog').getByLabel('Tender title').fill('Corrected eligibility test tender')
  await page.getByRole('dialog').getByRole('button', {name: 'Register tender'}).click()
  await expect(page.getByText('Corrected eligibility test tender', {exact: true})).toBeVisible()
  await page.getByRole('button', {name: 'Eligibility', exact: true}).click()
  await expect(page.getByText('No eligibility runs yet')).toBeVisible()
  await page.getByRole('button', {name: 'Extract eligibility criteria'}).click()
  await expect(page.getByRole('button', {name: 'Minimum turnover'})).toBeVisible()
  await page.getByRole('combobox', {name: 'Verification status'}).selectOption('manual_review')
  await expect(page.getByText('No criteria match these filters')).toBeVisible()
  await page.getByRole('combobox', {name: 'Verification status'}).selectOption('verified')
  await page.getByRole('button', {name: 'Minimum turnover'}).click()
  const detail = page.getByRole('dialog', {name: 'Minimum turnover'})
  await expect(detail.getByText(/100000000 INR/)).toBeVisible()
  await detail.getByRole('link', {name: /Page 2/}).click()
  await expect(page.getByText('Page 2 of 2')).toBeVisible()
})

test('creates and edits a company profile, stores exact turnover, and links separate evidence', async ({page}) => {
  await page.goto('/company')
  await page.getByRole('button', {name: 'Create profile', exact: true}).click()
  let dialog = page.getByRole('dialog')
  await dialog.getByLabel('Legal company name').fill('Example Bid Services')
  await dialog.getByLabel('Incorporation date').fill('2013-06-10')
  await dialog.getByRole('button', {name: 'Save', exact: true}).click()
  await expect(page.getByRole('heading', {name: 'Example Bid Services'})).toBeVisible()
  await page.getByRole('button', {name: 'Edit company information'}).click()
  dialog = page.getByRole('dialog')
  await dialog.getByLabel('Trading name').fill('Example Bid Trading')
  await dialog.getByRole('button', {name: 'Save', exact: true}).click()
  await expect(page.getByText('Example Bid Trading', {exact: true})).toBeVisible()
  await page.getByRole('button', {name: 'Financials', exact: true}).click()
  await page.getByRole('button', {name: 'Add financial record'}).click()
  dialog = page.getByRole('dialog')
  await dialog.getByLabel('Financial year').fill('2016-17')
  await dialog.getByLabel('Period start').fill('2016-04-01')
  await dialog.getByLabel('Period end').fill('2017-03-31')
  await dialog.getByLabel('Total turnover').fill('30.0000001 lakh')
  await dialog.getByRole('button', {name: 'Save', exact: true}).click()
  await expect(page.getByText('₹30,00,000.01')).toBeVisible()
  await page.getByRole('button', {name: 'Documents', exact: true}).click()
  await page.getByRole('button', {name: 'Upload PDF', exact: true}).click()
  dialog = page.getByRole('dialog')
  await dialog.getByLabel('PDF file').setInputFiles({name: 'company-proof.pdf', mimeType: 'application/pdf', buffer: fixturePdf(true)})
  await dialog.getByLabel('Document category').fill('Financial statement')
  await dialog.getByRole('button', {name: 'Upload PDF', exact: true}).click()
  await page.getByRole('button', {name: 'company-proof.pdf'}).click()
  dialog = page.getByRole('dialog')
  await dialog.getByLabel('Related company fact').selectOption({label: 'Financials · 2016-2017'})
  await dialog.getByLabel('Source page (optional)').fill('2')
  await dialog.getByRole('button', {name: 'Attach evidence'}).click()
  await expect(dialog.getByRole('link', {name: 'Page 2'})).toHaveAttribute('href', /company\/documents\/\d+\/pdf#page=2$/)
  await expect(dialog.getByText('Unverified', {exact: true})).toBeVisible()
  await page.reload()
  await expect(page.getByRole('button', {name: 'company-proof.pdf'})).toBeVisible()
})

test('assesses recorded company facts and preserves a stale historical decision', async ({page}) => {
  await page.goto('/assessment')
  await page.getByLabel('Tender', {exact: true}).selectOption({label: 'ELIG-BROWSER · Corrected eligibility test tender'})
  await page.getByRole('button', {name: 'Run Assessment', exact: true}).click()
  await expect(page.getByText('Mandatory requirements not met', {exact: true})).toBeVisible()
  await page.getByRole('button', {name: 'Explain Minimum turnover'}).click()
  let detail = page.getByRole('dialog', {name: 'Minimum turnover'})
  await expect(detail.getByText(/2016-2017 \(INR 3000000.01\) fail/)).toBeVisible()
  await expect(detail.getByRole('link', {name: /company-proof.pdf/})).toHaveAttribute('href', /pdf#page=2$/)
  await detail.getByRole('button', {name: 'Close dialog'}).click()
  const rows = await (await page.request.get('/api/company/records/financials')).json() as {id: number}[]
  const edited = await page.request.patch(`/api/company/records/financials/${rows[0].id}`, {data: {total_turnover: '15 crore'}})
  expect(edited.ok()).toBe(true)
  await page.reload()
  await page.getByLabel('Tender', {exact: true}).selectOption({label: 'ELIG-BROWSER · Corrected eligibility test tender'})
  await expect(page.getByText('Potentially outdated', {exact: true})).toBeVisible()
  await page.getByRole('button', {name: 'Run Assessment', exact: true}).click()
  await expect(page.getByText('Mandatory requirements met', {exact: true})).toBeVisible()
  await page.getByRole('button', {name: 'Explain Minimum turnover'}).click()
  detail = page.getByRole('dialog', {name: 'Minimum turnover'})
  await expect(detail.getByText('Unverified', {exact: true}).first()).toBeVisible()
  await detail.getByRole('button', {name: 'Close dialog'}).click()
  await page.setViewportSize({width: 390, height: 844})
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
})

test('extracts submission proofs, prepares tasks, and reassesses linked company evidence', async ({page}) => {
  await page.goto('/document-readiness')
  await page.getByLabel('Tender', {exact: true}).selectOption({label: 'ELIG-BROWSER · Corrected eligibility test tender'})
  await page.getByText('Use local AI for ambiguous wording').click()
  await page.getByRole('button', {name: 'Extract Requirements', exact: true}).click()
  await expect(page.getByRole('button', {name: 'Review Incorporation certificate', exact: true})).toBeVisible()
  await page.getByRole('button', {name: 'Check Readiness', exact: true}).click()
  await expect(page.getByRole('cell', {name: 'Missing', exact: true})).toBeVisible()
  await page.getByRole('button', {name: 'Generate Preparation Tasks', exact: true}).click()
  await expect(page.getByText('Added 1 preparation task(s).')).toBeVisible()
  await page.getByRole('button', {name: 'Upload Supporting PDF', exact: true}).click()
  let detail = page.getByRole('dialog')
  await detail.getByLabel('PDF file').setInputFiles({name: 'incorporation-proof.pdf', mimeType: 'application/pdf', buffer: fixturePdf(false, true)})
  await detail.getByLabel('Document category').fill('Incorporation certificate')
  await detail.getByRole('button', {name: 'Upload PDF', exact: true}).click()
  await expect(detail).toHaveCount(0)
  await page.getByRole('button', {name: 'Review Incorporation certificate', exact: true}).click()
  detail = page.getByRole('dialog', {name: 'Incorporation certificate'})
  await detail.getByLabel('Company PDF').selectOption({label: 'incorporation-proof.pdf'})
  await detail.getByRole('button', {name: 'Link company PDF'}).click()
  await expect(detail.getByText('Evidence and review history')).toBeVisible()
  await detail.getByText('Evidence and review history').click()
  await expect(detail.getByText(/Linked ·/)).toBeVisible()
  await detail.getByRole('button', {name: 'Close dialog'}).click()
  await expect(page.getByText(/Inputs changed/)).toBeVisible()
  await page.getByRole('button', {name: 'Check Readiness', exact: true}).click()
  await expect(page.getByRole('cell', {name: 'Available unverified', exact: true})).toBeVisible()
  const records = await (await page.request.get('/api/company/documents')).json() as {id: number; original_filename: string}[]
  const evidence = records.find(row => row.original_filename === 'incorporation-proof.pdf')
  expect(evidence).toBeDefined()
  const verified = await page.request.patch(`/api/company/documents/${evidence?.id}`, {data: {verification_status: 'verified'}})
  expect(verified.ok()).toBe(true)
  await page.getByRole('button', {name: 'Check Readiness', exact: true}).click()
  await expect(page.getByRole('cell', {name: 'Ready', exact: true})).toBeVisible()
  await page.getByRole('button', {name: 'Review Incorporation certificate', exact: true}).click()
  await expect(page.getByRole('dialog').getByText(/Can be completed/)).toBeVisible()
  await page.getByRole('dialog').getByRole('button', {name: 'Close dialog'}).click()
  await page.setViewportSize({width: 390, height: 844})
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
})

test('approves a synthetic threshold amendment and keeps the historical assessment', async ({page}) => {
  await page.goto('/analyze')
  await page.getByLabel('Choose PDF').setInputFiles({name: 'synthetic-threshold-amendment.pdf', mimeType: 'application/pdf', buffer: fixturePdf(false, false, true)})
  await page.getByRole('button', {name: 'Analyze with AI'}).click()
  await expect.poll(async () => {
    const response = await page.request.get('/api/amendments')
    const rows = await response.json() as {id: number; field_name: string}[]
    return rows.find(row => row.field_name === 'Annual turnover')?.id
  }).toBeTruthy()
  const rows = await (await page.request.get('/api/amendments')).json() as {id: number; field_name: string}[]
  await page.goto(`/amendments/${rows.find(row => row.field_name === 'Annual turnover')?.id}`)
  await page.getByText('Impact analysis', {exact: true}).click()
  await expect(page.getByText('The company would lose a mandatory qualification.')).toBeVisible()
  try {
    for (const theme of ['light', 'dark']) {
      await page.getByRole('combobox', {name: 'Theme preference'}).selectOption(theme)
      await page.screenshot({path: `visual-review/${theme}-impact-analysis.png`, fullPage: true, animations: 'disabled'})
    }
  } finally {
    await page.getByRole('combobox', {name: 'Theme preference'}).selectOption('system')
  }
  await page.getByRole('button', {name: 'Apply amendment', exact: true}).click()
  await page.getByRole('button', {name: 'Confirm application', exact: true}).click()
  await expect(page.getByText('Requirement amendment approved.')).toBeVisible()
  await expect(page.getByText('Changes since the prior assessment')).toBeVisible()
  await page.getByRole('link', {name: 'Eligibility assessment', exact: true}).click()
  await expect(page.getByText('Mandatory requirements not met', {exact: true})).toBeVisible()
  await expect(page.getByText(/Saved requirement revision/)).toBeVisible()
  const history = page.getByLabel('Assessment history', {exact: true})
  const earlier = history.locator('option').filter({hasText: 'Mandatory requirements met'}).first()
  await history.selectOption(await earlier.getAttribute('value') ?? '')
  await expect(page.getByText('Potentially outdated', {exact: true})).toBeVisible()
})

test('theme persists and all workspace views fit desktop, tablet, and mobile', async ({page}) => {
  await page.goto('/')
  await page.getByRole('combobox', {name: 'Theme preference'}).selectOption('dark')
  await page.reload()
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
  const paths = ['/', '/watchlist', '/analyze', '/analyze/1', '/tenders', '/tenders/1', '/amendments', '/checklist', '/alerts', '/history', '/documents', '/company', '/eligibility', '/assessment', '/document-readiness']
  for (const size of [{width: 1920, height: 1080}, {width: 1440, height: 900}, {width: 1366, height: 768}, {width: 1024, height: 768}, {width: 768, height: 1024}, {width: 390, height: 844}, {width: 360, height: 800}]) {
    await page.setViewportSize(size)
    for (const path of paths) {
      await page.goto(path)
      await expect(page.locator('h1')).toBeVisible()
      if (['/eligibility', '/assessment', '/document-readiness'].includes(path)) {
        await page.getByLabel('Tender', {exact: true}).selectOption({label: 'ELIG-BROWSER · Corrected eligibility test tender'})
      }
      await expect(page.getByRole('status', {name: 'Loading'})).toHaveCount(0)
      const layout = await page.evaluate(() => ({
        width: document.documentElement.scrollWidth,
        overflow: document.documentElement.scrollWidth <= innerWidth ? [] :
          Array.from(document.querySelectorAll('main *')).filter(node => node.getBoundingClientRect().right > innerWidth)
            .slice(0, 8).map(node => node.tagName + '.' + node.getAttribute('class')),
      }))
      expect(layout.width, `Horizontal overflow at ${path} (${size.width}px): ${layout.overflow.join(', ')}`).toBeLessThanOrEqual(size.width)
      if (size.width === 390 && ['/', '/watchlist', '/analyze/1'].includes(path)) {
        await expect(page.getByRole('status', {name: 'Loading'})).toHaveCount(0)
        await page.screenshot({path: `visual-review/mobile-dark-${path.slice(1).replaceAll('/', '-') || 'dashboard'}.png`, fullPage: true, animations: 'disabled'})
      }
    }
  }
  await page.getByRole('button', {name: 'Open navigation'}).click()
  await page.getByRole('navigation', {name: 'Main navigation'}).getByRole('link', {name: 'Dashboard'}).click()
  await expect(page.getByRole('heading', {name: 'Dashboard', exact: true})).toBeVisible()
  await page.setViewportSize({width: 1440, height: 900})
  for (const theme of ['light', 'dark']) {
    await page.getByRole('combobox', {name: 'Theme preference'}).selectOption(theme)
    for (const path of paths) {
      await page.goto(path)
      await expect(page.locator('h1')).toBeVisible()
      if (['/eligibility', '/assessment', '/document-readiness'].includes(path)) {
        await page.getByLabel('Tender', {exact: true}).selectOption({label: 'ELIG-BROWSER · Corrected eligibility test tender'})
      }
      await expect(page.getByRole('status', {name: 'Loading'})).toHaveCount(0)
      await page.screenshot({path: `visual-review/${theme}-${path.slice(1).replaceAll('/', '-') || 'dashboard'}.png`, fullPage: true, animations: 'disabled'})
    }
  }
})
test('first-time visitors can complete and restart the six-step tour', async ({page}) => {
  await page.goto('/')
  await expect(page.getByRole('heading', {name: 'Welcome to TenderLens'})).toBeVisible()
  await page.getByRole('button', {name: 'Start tour'}).click()
  const tour = page.getByRole('complementary', {name: 'Product tour'})
  await expect(tour).toContainText('Step 1 of 6')
  await tour.getByRole('button', {name: 'Next'}).click()
  await expect(page).toHaveURL(/\/analyze$/)
  await tour.getByRole('button', {name: 'Back'}).click()
  for (let step = 1; step < 6; step++) {
    await tour.getByRole('button', {name: 'Next'}).click()
  }
  await expect(tour).toContainText('Step 6 of 6')
  await tour.getByRole('button', {name: 'Finish'}).click()
  await page.goto('/')
  await expect(page.getByRole('heading', {name: 'Welcome to TenderLens'})).toHaveCount(0)
  await page.getByRole('link', {name: 'Help Center', exact: true}).click()
  await page.getByRole('button', {name: 'Restart tour'}).click()
  await expect(tour).toContainText('Step 1 of 6')
  await tour.getByRole('button', {name: 'Skip tour'}).click()
  await expect(tour).toHaveCount(0)
})
