import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'

const reportSource = await readFile(
  new URL('../src/views/reports/ReportList.vue', import.meta.url),
  'utf8',
)
const runListSource = await readFile(
  new URL('../src/views/api-testing/RunList.vue', import.meta.url),
  'utf8',
)
const sharedCssSource = await readFile(
  new URL('../src/views/reports/reportCenter.css', import.meta.url),
  'utf8',
)
const userStoreSource = await readFile(
  new URL('../src/stores/useUserStore.js', import.meta.url),
  'utf8',
)

test('report tabs stay synchronized with the route query', () => {
  assert.match(
    reportSource,
    /const syncReportTabQuery = tab => \{[\s\S]*?router\.replace\(\{ query: \{ \.\.\.route\.query, tab: queryTab \} \}\)[\s\S]*?\}/,
  )
  assert.match(reportSource, /<el-tabs v-model="activeTab"[^>]*@tab-change="handleReportTabChange">/)
  assert.match(
    reportSource,
    /const handleReportTabChange = tab => \{[\s\S]*?syncReportTabQuery\(next\)[\s\S]*?handleTabChange\(next\)/,
  )
  assert.match(
    reportSource,
    /watch\(\s*\(\) => route\.query\.tab,[\s\S]*?const next = resolveTab\(tab\)[\s\S]*?activeTab\.value = next/,
  )
})

test('feature flags fail closed to the defaults', () => {
  assert.match(userStoreSource, /const defaultFeatureFlags = \{[\s\S]*?content_addressed_assets:\s*false,/)
  assert.match(
    userStoreSource,
    /catch \{\s*featureFlags\.value = \{ \.\.\.defaultFeatureFlags \}\s*\}/,
  )
})

test('all five report center tabs share unified table header height and styling', () => {
  assert.match(sharedCssSource, /thead th\.el-table__cell\)\s*\{\s*height:\s*40px;/)
  assert.match(sharedCssSource, /white-space:\s*nowrap;/)
  assert.match(reportSource, /<style scoped src="\.\/reportCenter\.css"><\/style>/)
  assert.match(runListSource, /<style scoped src="\.\.\/reports\/reportCenter\.css"><\/style>/)
  assert.equal((reportSource.match(/class="report-table-unified"/g) || []).length >= 4, true)
  assert.match(runListSource, /class="ad-table report-table-unified"/)
  assert.doesNotMatch(runListSource, /<div class="api-run-list ad-page">/)
  assert.match(runListSource, /<el-radio-group v-model="status"/)
})

test('startup tab deletes via handleStartupDelete and refreshes startup tasks', () => {
  assert.match(reportSource, /const handleStartupDelete = async \(row\) => \{[\s\S]*?await fetchStartupTasks/)
  assert.match(reportSource, /if \(command === 'delete'\) handleStartupDelete\(row\)/)
})
