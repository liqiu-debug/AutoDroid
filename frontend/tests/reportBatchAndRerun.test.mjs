import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'

const apiSource = await readFile(new URL('../src/api/index.js', import.meta.url), 'utf8')
const reportListSource = await readFile(
  new URL('../src/views/reports/ReportList.vue', import.meta.url),
  'utf8',
)
const reportDetailSource = await readFile(
  new URL('../src/views/reports/ReportDetail.vue', import.meta.url),
  'utf8',
)
const runListSource = await readFile(
  new URL('../src/views/api-testing/RunList.vue', import.meta.url),
  'utf8',
)
const runDetailSource = await readFile(
  new URL('../src/views/api-testing/RunDetail.vue', import.meta.url),
  'utf8',
)

test('report center exposes batch delete endpoint, selection column, and failed-device rerun', () => {
  assert.match(apiSource, /batchDeleteReports\(payload\)\s*\{\s*return api\.post\('\/reports\/batch-delete', payload\)/)
  assert.match(reportListSource, /type="selection"[^/]*:selectable="row => !isExecutionRunning\(row\.status\)"/)
  assert.match(reportListSource, /批量删除 \(\{\{ selectedBatchRows\.length \}\}\)/)
  assert.match(reportListSource, /api\.batchDeleteReports\(payload\)/)
  assert.match(reportListSource, /重跑失败设备 \(\{\{ selectedBatchFailedExecutions\.length \}\}\)/)
  assert.match(reportListSource, /submitExecution\(api,\s*\{\s*kind:\s*'scenario'/)
})

test('report detail exposes one-click rerun for scenario executions and reacts to route id changes', () => {
  assert.match(reportDetailSource, /canRerunExecution\s*=\s*computed\(\(\)\s*=>\s*Number\(execution\.value\?\.scenario_id\)\s*>\s*0\s*&&\s*Boolean\(execution\.value\?\.device_serial\)/)
  assert.match(reportDetailSource, /@click="handleRerunExecution"[\s\S]*?重新执行/)
  assert.match(reportDetailSource, /watch\(\s*\(\) => route\.params\.id/)
  assert.match(reportDetailSource, /router\.push\('\/execution\/reports'\)/)
})

test('all report types expose batch delete endpoints, controls, stop/cancel, and api rerun', () => {
  assert.match(apiSource, /batchDeleteFastbotTasks\(taskIds\)/)
  assert.match(apiSource, /stopFastbotTask\(taskId\)/)
  assert.match(apiSource, /batchDeleteCompatibilityRuns\(runIds\)/)
  assert.match(apiSource, /batchDeleteRuns:\s*runIds\s*=>/)
  assert.match(apiSource, /rerunRun:\s*\(id,\s*data\s*=\s*\{\}\)\s*=>/)

  assert.match(reportListSource, /api\.batchDeleteFastbotTasks\(ids\)/)
  assert.match(reportListSource, /api\.stopFastbotTask\(row\.id\)/)
  assert.match(reportListSource, /api\.batchDeleteCompatibilityRuns\(ids\)/)
  assert.match(reportListSource, /api\.cancelCompatibilityRun\(row\.id\)/)
  assert.match(reportListSource, /批量删除 \(\{\{ selectedFbRows\.length \}\}\)/)
  assert.match(reportListSource, /批量删除 \(\{\{ selectedStartupRows\.length \}\}\)/)
  assert.match(reportListSource, /批量删除 \(\{\{ selectedCompatibilityRows\.length \}\}\)/)

  assert.match(runListSource, /api\.apiTesting\.batchDeleteRuns\(ids\)/)
  assert.match(runListSource, /api\.apiTesting\.rerunRun\(row\.id\)/)
  assert.match(runListSource, /批量删除 \(\{\{ selectedRows\.length \}\}\)/)

  assert.match(runDetailSource, /api\.apiTesting\.rerunRun\(run\.value\.id\)/)
  assert.match(runDetailSource, /watch\(\(\) => route\.params\.id/)
})
