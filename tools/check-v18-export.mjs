import { chromium } from 'playwright'
import fs from 'node:fs/promises'
import path from 'node:path'
import assert from 'node:assert/strict'
import ExcelJS from 'exceljs'

const base = 'http://127.0.0.1:8797'
const qa = path.join(process.cwd(), 'qa')
const checks = []
let completed = false
const check = async (name, fn) => {
  try {
    await fn()
    checks.push({ name, ok: true })
    console.log('PASS', name)
  } catch (error) {
    checks.push({ name, ok: false, error: String(error).slice(0, 300) })
    console.log('FAIL', name, error.message)
  }
}
const browser = await chromium.launch({
  headless: true,
  executablePath: path.join(process.env.LOCALAPPDATA, 'ms-playwright/chromium-1234/chrome-win64/chrome.exe'),
})
const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, acceptDownloads: true })
const page = await context.newPage()
page.setDefaultTimeout(20000)
try {
  await page.goto(base + '/rfq')
  await page.getByTestId('rfq-app').waitFor()
  await page.getByTestId('nav-reports').click()
  await page.getByTestId('export-center').waitFor()

  await check('Export centre is reachable with filters', async () => {
    assert.equal(await page.getByTestId('export-platform').count(), 1)
    assert.equal(await page.getByTestId('export-status').count(), 1)
    assert.match(await page.getByTestId('export-count').innerText(), /\d+/)
  })

  await check('Master workbook keeps the exact 12 columns', async () => {
    const download = page.waitForEvent('download')
    await page.getByTestId('export-xlsx').click()
    const file = await download
    assert.equal(file.suggestedFilename(), 'RFQ_Master_Report.xlsx')
    const target = path.join(qa, 'v18-master.xlsx')
    await file.saveAs(target)
    const book = new ExcelJS.Workbook()
    await book.xlsx.readFile(target)
    const sheet = book.worksheets[0]
    const header = []
    sheet.getRow(1).eachCell((cell) => header.push(cell.value))
    assert.deepEqual(header, [
      'Name', 'Link', 'RFQ-number', 'RFQ last date', 'Country', 'Sector', 'Description',
      'Received Date', 'Email Status', 'Suppliers Count', 'Quotations Count', 'Attachments',
    ])
    assert.equal(sheet.views[0]?.state, 'frozen')
    assert.equal(sheet.views[0]?.ySplit, 1)
    assert(sheet.autoFilter)
    assert(sheet.rowCount > 1)
  })

  await check('Unverified links are written as Not provided, never invented', async () => {
    const book = new ExcelJS.Workbook()
    await book.xlsx.readFile(path.join(qa, 'v18-master.xlsx'))
    const sheet = book.worksheets[0]
    const links = []
    sheet.eachRow((row, index) => {
      if (index > 1) links.push(String(row.getCell(2).value ?? ''))
    })
    assert(links.length > 0)
    assert(links.every((value) => value === 'Not provided'), JSON.stringify(links.slice(0, 3)))
  })

  await check('CSV and ZIP exports download with a manifest', async () => {
    const csvWait = page.waitForEvent('download')
    await page.getByTestId('export-csv').click()
    const csv = await csvWait
    assert.equal(csv.suggestedFilename(), 'RFQ_Master_Report.csv')
    const zipWait = page.waitForEvent('download')
    await page.getByTestId('export-zip').click()
    const zip = await zipWait
    const target = path.join(qa, 'v18-backup.zip')
    await zip.saveAs(target)
    const raw = await fs.readFile(target)
    assert.equal(raw.subarray(0, 4).toString('hex'), '504b0304')
    assert(raw.includes(Buffer.from('manifest.json')))
    assert(raw.includes(Buffer.from('manifest.sha256')))
    const message = await page.getByTestId('export-message').innerText()
    assert.match(message, /ZIP|بيان/)
  })

  completed = checks.length === 4 && checks.every((row) => row.ok)
} finally {
  await context.close()
  await browser.close()
  await fs.writeFile(path.join(qa, 'v18-export-checks.json'), JSON.stringify({ ok: completed, checks }, null, 2))
}
if (!completed) process.exitCode = 1
