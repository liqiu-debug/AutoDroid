import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'

const read = path => readFile(new URL(`../src/${path}`, import.meta.url), 'utf8')

const A_CLASS_PAGES = [
  { file: 'views/dashboard/DashboardView.vue', title: '运行大盘' },
  { file: 'views/devices/DeviceCenter.vue', title: '设备管理中心' },
  { file: 'views/packages/PackageManagement.vue', title: 'App 包管理' },
  { file: 'views/tasks/TaskList.vue', title: '定时任务' },
  { file: 'views/reports/ReportList.vue', title: '报告中心' },
  { file: 'views/admin/UserManagement.vue', title: '用户管理' },
  { file: 'views/settings/NotificationSettings.vue', title: '系统设置' },
  { file: 'views/settings/ApiTokens.vue', title: 'API Token' },
  { file: 'views/fastbot/FastbotDashboard.vue', title: '智能稳定性' },
  { file: 'views/special/Fluency.vue', title: '流畅度分析' },
  { file: 'views/special/Startup.vue', title: '冷热启动' },
  { file: 'views/special/Compatibility.vue', title: '兼容性测试' },
]

const [
  pageHeaderSource,
  mainCssSource,
  assetListSource,
  variableLibrarySource,
  changePasswordSource,
  ...aClassSources
] = await Promise.all([
  read('components/PageHeader.vue'),
  read('assets/main.css'),
  read('views/api-testing/AssetList.vue'),
  read('views/variables/VariableLibrary.vue'),
  read('views/account/ChangePassword.vue'),
  ...A_CLASS_PAGES.map(item => read(item.file)),
])

test('PageHeader renders title-only header without subtitle or description', () => {
  assert.match(pageHeaderSource, /<header class="ad-page-header">/)
  assert.match(pageHeaderSource, /<h1>\{\{\s*title\s*\}\}<\/h1>/)
  assert.doesNotMatch(pageHeaderSource, /description|page-desc|subtitle/)
  assert.match(mainCssSource, /\.ad-page-header\s*\{/)
  assert.match(mainCssSource, /\.ad-page-title-row\s*\{/)
  assert.match(mainCssSource, /\.ad-page-actions\s*\{/)
})

test('all A-class pages use shared PageHeader with exact title and no subtitle drift', () => {
  A_CLASS_PAGES.forEach((entry, index) => {
    const source = aClassSources[index]
    assert.match(
      source,
      new RegExp(`<PageHeader\\s+title="${entry.title}"`),
      `${entry.file} should mount <PageHeader title="${entry.title}">`,
    )
    assert.doesNotMatch(source, /page-desc|dashboard-subtitle|report-page-heading|hero-panel/, entry.file)
  })
})

test('NotificationSettings aligns left without centering shell and keeps clean webhook cards', () => {
  const settings = aClassSources[A_CLASS_PAGES.findIndex(item => item.file.includes('NotificationSettings'))]
  assert.doesNotMatch(settings, /max-width:\s*1100px/)
  assert.doesNotMatch(settings, /margin:\s*0 auto/)
  assert.equal((settings.match(/form\.system_base_url/g) || []).length, 1, 'system_base_url renders once')
  assert.match(settings, /grid-template-columns:\s*repeat\(3,\s*minmax\(0,\s*1fr\)\)/)
  assert.doesNotMatch(settings, /🧪/)
})

test('DeviceCenter, PackageManagement, ReportList, and TaskList avoid legacy spacing and toolbar quirks', () => {
  const devices = aClassSources[A_CLASS_PAGES.findIndex(item => item.file.includes('DeviceCenter'))]
  const packages = aClassSources[A_CLASS_PAGES.findIndex(item => item.file.includes('PackageManagement'))]
  const reports = aClassSources[A_CLASS_PAGES.findIndex(item => item.file.includes('ReportList'))]
  const tasks = aClassSources[A_CLASS_PAGES.findIndex(item => item.file.includes('TaskList'))]
  const tokens = aClassSources[A_CLASS_PAGES.findIndex(item => item.file.includes('ApiTokens'))]
  const users = aClassSources[A_CLASS_PAGES.findIndex(item => item.file.includes('UserManagement'))]

  assert.doesNotMatch(devices, /\.toolbar\s*\{[^}]*background:\s*var\(--ad-surface\)/)
  assert.doesNotMatch(packages, /<Box\s*\/>/)
  assert.match(packages, /@click="openUploadDialog">上传安装包</)
  assert.doesNotMatch(reports, /\.content-wrapper\s*\{[^}]*margin:\s*16px/)
  assert.doesNotMatch(tasks, /\.content-wrapper\s*\{[^}]*margin:\s*16px/)
  assert.match(tokens, /<el-table[^>]*height="100%"/)

  for (const [name, src] of [['UserManagement', users], ['ApiTokens', tokens]]) {
    assert.doesNotMatch(src, /\.setting-value|\.password-panel|\.tokens-page,\.admin-page/, `${name} must not retain cross-page leftover CSS`)
  }
  assert.doesNotMatch(changePasswordSource, /\.setting-value|\.tokens-page,\.admin-page|\.token-prefix|\.user-cell/, 'ChangePassword must not retain cross-page leftover CSS')
  assert.doesNotMatch(users, /\.token-prefix/)
})

test('B-class workspace views keep compact toolbars without page-level H1 headers', () => {
  assert.doesNotMatch(assetListSource, /<h1>/)
  assert.doesNotMatch(assetListSource, /\.toolbar h1/)
  assert.match(variableLibrarySource, /\.page-title\s*\{[^}]*font-size:\s*15px;/)
})
