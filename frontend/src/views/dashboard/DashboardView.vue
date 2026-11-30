<script setup>
import { computed, onActivated, onDeactivated, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import dayjs from 'dayjs'
import api from '@/api'
import { runStatusTagType as statusTagType, runStatusLabel as statusLabel } from '@/utils/statusMeta'
import { useClientMode } from '@/composables/useClientMode'
import FlakyAnalysisDrawer from '@/views/reports/FlakyAnalysisDrawer.vue'
import PageHeader from '@/components/PageHeader.vue'
import VChart from 'vue-echarts'
import { chartTheme, chartColors } from '@/utils/chartTheme'
import { createPollingLoop } from '@/utils/polling'
import { use } from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { LineChart, PieChart } from 'echarts/charts'
import {
  GridComponent,
  LegendComponent,
  TooltipComponent,
  TitleComponent,
} from 'echarts/components'

use([
  CanvasRenderer,
  LineChart,
  PieChart,
  GridComponent,
  LegendComponent,
  TooltipComponent,
  TitleComponent,
])

const router = useRouter()
const { isMobileMode } = useClientMode()

const filters = reactive({
  range: '7d',
  platform: 'all',
})

const autoRefresh = ref(true)
const loading = ref(true)
const loaded = ref(false)
const errorMessage = ref('')
const recentFilter = ref('all')
const riskTab = ref('failed')
const showFlakyDrawer = ref(false)
const alertsSectionRef = ref(null)

const emptyOverview = () => ({
  range: '7d',
  platform: 'all',
  generated_at: null,
  kpis: {
    total_executions: 0,
    pass_rate: 0,
    failed_scenarios: 0,
    avg_duration: 0,
    running_executions: 0,
    idle_devices: 0,
    active_tasks: 0,
    pass_rate_delta: null,
    total_running: 0,
    running_breakdown: {},
    alert_count: 0,
    issue_count: 0,
    issue_breakdown: {},
  },
  trend: [],
  status_distribution: [],
  top_failed_scenarios: [],
  flaky_scenarios: [],
  alerts: [],
  recent_executions: [],
  upcoming_tasks: [],
  api_automation: null,
  special_tests: {
    fastbot: {
      total_tasks: 0,
      running_tasks: 0,
      completed_tasks: 0,
      failed_tasks: 0,
      total_crashes: 0,
      total_anrs: 0,
      issue_tasks: 0,
      recent_tasks: [],
    },
    startup: {
      total_tasks: 0,
      running_tasks: 0,
      completed_tasks: 0,
      failed_tasks: 0,
      slow_count: 0,
      slow_tasks: 0,
      issue_tasks: 0,
      recent_tasks: [],
    },
    compatibility: {
      total_runs: 0,
      running_runs: 0,
      pass_runs: 0,
      warning_runs: 0,
      fail_runs: 0,
      issue_runs: 0,
      recent_runs: [],
    },
  },
  asset_summary: {
    ui_cases: 0,
    ui_scenarios: 0,
    api_definitions: 0,
    api_scenarios: 0,
    packages: 0,
    active_tasks: 0,
    total_tasks: 0,
  },
})

const overview = ref(emptyOverview())
// fetch 级在途门闩（手动刷新与轮询共用，照抄本文件原有模式）
let inflight = false
let liveBindingsActive = false

const rangeLabel = computed(() => {
  if (filters.range === '24h') return '近24小时'
  if (filters.range === '30d') return '近30天'
  return '近7天'
})

// Interface automation is a separate record family with its own block; its
// runs never carry a WARNING status, so that series is omitted.
const apiBlock = computed(() => overview.value.api_automation || null)
const hasApiRuns = computed(() => loaded.value && (apiBlock.value?.total_runs || 0) > 0)

const specialTests = computed(() => overview.value.special_tests || emptyOverview().special_tests)
const fastbotSummary = computed(() => specialTests.value?.fastbot || emptyOverview().special_tests.fastbot)
const startupSummary = computed(() => specialTests.value?.startup || emptyOverview().special_tests.startup)
const compatSummary = computed(() => specialTests.value?.compatibility || emptyOverview().special_tests.compatibility)
const assetSummary = computed(() => overview.value.asset_summary || emptyOverview().asset_summary)

const formatDelta = (delta) => {
  if (delta === null || delta === undefined || Number.isNaN(Number(delta))) return null
  const val = Number(delta)
  if (val > 0) return { text: `较上期 +${val.toFixed(1)}%`, tone: 'up' }
  if (val < 0) return { text: `较上期 ${val.toFixed(1)}%`, tone: 'down' }
  return { text: '较上期 0.0%', tone: 'flat' }
}

const runningRoute = computed(() => {
  const rb = overview.value.kpis?.running_breakdown || {}
  if (rb.ui > 0) return '/execution/reports'
  if (rb.api > 0) return '/execution/reports?tab=api'
  if (rb.fastbot > 0) return '/execution/reports?tab=fastbot'
  if (rb.startup > 0) return '/execution/reports?tab=startup'
  if (rb.compatibility > 0) return '/execution/reports?tab=compatibility'
  return '/execution/reports'
})

const kpiCards = computed(() => {
  const k = overview.value.kpis || {}
  const api = apiBlock.value || {}
  const metric = (value) => (loaded.value ? value : '—')
  const rb = k.running_breakdown || {}
  const runningParts = [
    rb.ui > 0 ? `UI ${rb.ui}` : null,
    rb.api > 0 ? `接口 ${rb.api}` : null,
    rb.fastbot > 0 ? `探索 ${rb.fastbot}` : null,
    rb.startup > 0 ? `启动 ${rb.startup}` : null,
    rb.compatibility > 0 ? `兼容 ${rb.compatibility}` : null,
  ].filter(Boolean)
  const totalRunning = k.total_running ?? k.running_executions ?? 0
  const ib = k.issue_breakdown || {}
  const issueCount = k.issue_count ?? k.failed_scenarios ?? 0

  return [
    {
      key: 'running',
      title: '正在运行（全平台）',
      value: metric(totalRunning),
      sub: loaded.value ? (runningParts.length ? runningParts.join(' · ') : '当前无运行中任务') : '统计汇总中…',
      pulse: loaded.value && totalRunning > 0,
      route: runningRoute.value,
    },
    {
      key: 'ui_pass',
      title: `${rangeLabel.value} UI 通过率`,
      value: loaded.value && k.total_executions > 0 ? `${Number(k.pass_rate || 0).toFixed(1)}%` : '—',
      delta: loaded.value ? formatDelta(k.pass_rate_delta) : null,
      sub: loaded.value ? `执行 ${k.total_executions || 0} 次 · 均耗 ${formatDuration(k.avg_duration)}` : '等待数据…',
      route: '/execution/reports',
    },
    {
      key: 'api_pass',
      title: `${rangeLabel.value}接口通过率`,
      value: loaded.value && api.completed_runs > 0 ? `${Number(api.pass_rate || 0).toFixed(1)}%` : '—',
      delta: loaded.value ? formatDelta(api.pass_rate_delta) : null,
      sub: loaded.value ? `执行 ${api.total_runs || 0} 次 · 均耗 ${formatDuration(api.avg_duration)}` : '等待数据…',
      route: '/execution/reports?tab=api',
    },
    {
      key: 'issues',
      title: `${rangeLabel.value}待处理异常`,
      value: metric(issueCount),
      badge: loaded.value && (k.alert_count || 0) > 0 ? `告警 ${k.alert_count}` : '',
      tone: loaded.value && issueCount > 0 ? 'danger' : '',
      sub: loaded.value
        ? `UI失败 ${ib.ui ?? k.failed_scenarios ?? 0} · 接口 ${ib.api ?? api.failed_runs ?? 0} · 专项 ${ib.special ?? 0}`
        : '统计汇总中…',
      scrollToAlerts: true,
      route: '/execution/reports',
    },
  ]
})
const mobileKpiCards = kpiCards

const assetItems = computed(() => {
  const a = assetSummary.value || {}
  const val = (v) => (loaded.value ? v : '—')
  return [
    { key: 'ui_cases', label: 'UI 用例', value: val(a.ui_cases || 0), route: '/ui/cases' },
    { key: 'ui_scenarios', label: 'UI 场景', value: val(a.ui_scenarios || 0), route: '/ui/scenarios' },
    { key: 'api_defs', label: '接口定义', value: val(a.api_definitions || 0), route: '/api-testing/interfaces' },
    { key: 'api_scenarios', label: '接口场景', value: val(a.api_scenarios || 0), route: '/api-testing/scenarios' },
    { key: 'packages', label: '安装包', value: val(a.packages || 0), route: '/assets/packages' },
    {
      key: 'tasks',
      label: '启用任务',
      value: loaded.value ? `${a.active_tasks ?? overview.value.kpis?.active_tasks ?? 0}/${a.total_tasks ?? a.active_tasks ?? 0}` : '—',
      route: '/execution/tasks',
    },
  ]
})

const hasExecutions = computed(() => loaded.value && overview.value.kpis.total_executions > 0)
const runningExecutions = computed(() => (overview.value.recent_executions || []).filter(item => ['RUNNING', 'PENDING', 'QUEUED'].includes(item.status)))

const recentProblemExecutions = computed(() => {
  const problemStatuses = new Set(['FAIL', 'ERROR', 'WARNING'])
  return (overview.value.recent_executions || [])
    .filter(item => problemStatuses.has(String(item.status || '').toUpperCase()))
    .slice(0, 5)
})

const filteredRecentExecutions = computed(() => {
  const list = overview.value.recent_executions || []
  if (recentFilter.value === 'issue') {
    const issueSet = new Set(['FAIL', 'ERROR', 'WARNING'])
    return list.filter(item => issueSet.has(String(item.status || '').toUpperCase()))
  }
  if (recentFilter.value === 'running') {
    const runningSet = new Set(['RUNNING', 'PENDING', 'QUEUED'])
    return list.filter(item => runningSet.has(String(item.status || '').toUpperCase()))
  }
  return list
})

const trendLine = (name, data, color) => ({ name, type: 'line', smooth: true, data, itemStyle: { color }, lineStyle: { width: 2, color } })
const buildTrendOption = (trend, { includeWarning = true } = {}) => ({
  tooltip: { trigger: 'axis' },
  legend: { top: 4 },
  grid: { left: 36, right: 20, top: 34, bottom: 22, containLabel: true },
  xAxis: { type: 'category', boundaryGap: false, data: trend.map(item => item.date) },
  yAxis: { type: 'value' },
  series: [
    trendLine('总执行', trend.map(item => item.total), chartColors.primary),
    trendLine('通过', trend.map(item => item.pass_count), chartColors.success),
    trendLine('失败', trend.map(item => item.fail_count), chartColors.danger),
    ...(includeWarning ? [trendLine('告警', trend.map(item => item.warning_count), chartColors.warning)] : []),
  ],
})
const trendOption = computed(() => buildTrendOption(overview.value.trend || []))
const apiTrendOption = computed(() => buildTrendOption(apiBlock.value?.trend || [], { includeWarning: false }))

const apiStats = computed(() => {
  const block = apiBlock.value || {}
  const metric = (value) => loaded.value ? value : '—'
  return [
    { key: 'runs', title: `${rangeLabel.value}执行`, value: metric(block.total_runs || 0) },
    { key: 'pass', title: '通过率', value: loaded.value && block.completed_runs > 0 ? `${Number(block.pass_rate || 0).toFixed(1)}%` : '—' },
    { key: 'failed', title: '失败', value: metric(block.failed_runs || 0) },
    { key: 'running', title: '运行中', value: metric(block.running_runs || 0) },
    { key: 'duration', title: '平均耗时', value: loaded.value ? formatDuration(block.avg_duration) : '—' },
  ]
})

const handleOpenApiRun = (row) => {
  if (row?.id) router.push(`/execution/reports/api/${row.id}`)
}

const statusPieOption = computed(() => {
  const labelMap = {
    PASS: '通过',
    WARNING: '告警',
    FAIL: '失败',
    ERROR: '错误',
    ABORTED: '已终止',
    RUNNING: '运行中',
  }
  const colorMap = {
    PASS: chartColors.success,
    WARNING: chartColors.warning,
    FAIL: chartColors.danger,
    ERROR: chartColors.danger,
    ABORTED: chartColors.muted,
    RUNNING: chartColors.primary,
  }
  const rows = (overview.value.status_distribution || [])
    .filter(item => item.count > 0)
    .map(item => ({
      name: labelMap[item.status] || item.status,
      value: item.count,
      itemStyle: { color: colorMap[item.status] || chartColors.muted },
    }))

  return {
    tooltip: { trigger: 'item' },
    legend: { bottom: 0 },
    series: [
      {
        type: 'pie',
        radius: ['42%', '70%'],
        center: ['50%', '42%'],
        data: rows,
        label: { formatter: '{b}: {c}' },
      },
    ],
  }
})

// 大盘 15s 轮询：在途不重叠 + 页面隐藏即暂停（utils/polling.js 统一门闩）
const DASHBOARD_POLL_INTERVAL_MS = 15000
const dashboardPollLoop = createPollingLoop({
  intervalMs: DASHBOARD_POLL_INTERVAL_MS,
  isEnabled: () => autoRefresh.value,
  tick: () => fetchOverview({ silent: true }),
})

const stopPolling = () => {
  dashboardPollLoop.stop()
}

const startPolling = () => {
  // 「自动刷新」取消勾选后不得复活循环（可见性恢复/筛选变更同守卫）
  if (!autoRefresh.value) return
  dashboardPollLoop.start()
}

const fetchOverview = async ({ silent = false } = {}) => {
  if (inflight) return
  inflight = true
  if (!silent) loading.value = true
  try {
    const { data } = await api.getDashboardOverview({
      range: filters.range,
      platform: filters.platform,
      limit_recent: 10,
      limit_tasks: 8,
    })
    overview.value = { ...emptyOverview(), ...data }
    loaded.value = true
    errorMessage.value = ''
  } catch (err) {
    const msg = err?.response?.data?.detail || err?.message || '加载运行大盘失败'
    errorMessage.value = msg
    if (!silent) ElMessage.error(msg)
  } finally {
    inflight = false
    loading.value = false
  }
}

const handleVisibilityChange = () => {
  if (document.hidden) stopPolling()
  else startPolling()
}

const activateLiveBindings = () => {
  if (liveBindingsActive) return
  liveBindingsActive = true
  startPolling()
  document.addEventListener('visibilitychange', handleVisibilityChange)
}

const deactivateLiveBindings = () => {
  if (!liveBindingsActive) return
  liveBindingsActive = false
  stopPolling()
  document.removeEventListener('visibilitychange', handleVisibilityChange)
}

const handleKpiClick = (item) => {
  if (item?.scrollToAlerts && alertsSectionRef.value?.scrollIntoView) {
    alertsSectionRef.value.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
    return
  }
  if (item?.route) router.push(item.route)
}

const handleOpenRecent = (row) => {
  if (!row?.id) return
  router.push(`/execution/reports/${row.id}`)
}

const handleOpenSpecialItem = (item) => {
  if (item?.route) router.push(item.route)
}

const handleAlertClick = (item) => {
  if (item?.route) router.push(item.route)
}

const handleOpenRiskScenario = (row, mode) => {
  if (mode === 'failed') {
    if (row?.latest_failed_execution_id) {
      router.push(`/execution/reports/${row.latest_failed_execution_id}`)
    } else {
      router.push('/execution/reports')
    }
    return
  }
  if (row?.latest_execution_id) {
    router.push(`/execution/reports/${row.latest_execution_id}`)
  } else {
    showFlakyDrawer.value = true
  }
}

const formatDateTime = (value) => {
  if (!value) return '-'
  return dayjs(value).format('MM-DD HH:mm:ss')
}

const formatTimeOnly = (value) => {
  if (!value) return ''
  return dayjs(value).format('HH:mm:ss')
}

const formatDuration = (seconds) => {
  const duration = Number(seconds || 0)
  if (!duration) return '-'
  if (duration < 60) return `${Math.round(duration)}s`
  const m = Math.floor(duration / 60)
  const s = Math.round(duration % 60)
  return `${m}m ${s}s`
}

const formatPlatformLabel = (platform) => {
  const p = String(platform || '').trim().toLowerCase()
  if (p === 'ios') return 'iOS'
  if (p === 'android') return 'Android'
  return '-'
}

const alertCategoryLabel = (category) => ({
  ui: 'UI',
  api: '接口',
  fastbot: '探索',
  startup: '启动',
  compatibility: '兼容',
  schedule: '调度',
})[category] || '告警'

const taskTypeLabel = (taskType) => ({
  ui: 'UI',
  api: '接口',
  fastbot: '探索',
})[taskType] || 'UI'

const taskTypeTagType = (taskType) => ({
  ui: 'primary',
  api: 'success',
  fastbot: 'warning',
})[taskType] || 'info'

const isSpecialIssueText = (item) => {
  const s = String(item?.status || '').toUpperCase()
  if (['FAILED', 'FAIL', 'ERROR'].includes(s)) return true
  const metric = String(item?.metric_text || '')
  return metric.includes('Crash') || metric.includes('ANR') || metric.includes('慢启动') || /失败 [1-9]/.test(metric)
}

watch(
  () => [filters.range, filters.platform],
  async () => {
    await fetchOverview()
    startPolling()
  }
)

watch(
  () => autoRefresh.value,
  (enabled) => {
    // 按勾选状态 start/stop：取消勾选即停表，不得只 start 不 stop 留循环空转
    if (enabled) startPolling()
    else stopPolling()
  }
)

onMounted(async () => {
  await fetchOverview()
  activateLiveBindings()
})

onActivated(() => {
  activateLiveBindings()
})

onDeactivated(() => {
  deactivateLiveBindings()
})

onUnmounted(() => {
  deactivateLiveBindings()
})
</script>

<template>
  <div class="dashboard-page">
    <div v-if="isMobileMode" class="mobile-dashboard" v-loading="loading">
      <el-alert
        v-if="errorMessage"
        type="error"
        title="运行大盘加载失败"
        show-icon
        :closable="false"
        class="error-alert"
      >
        <template #default>
          <div class="mobile-error-content">
            <span>{{ errorMessage }}</span>
            <el-button link type="primary" :loading="loading" @click="fetchOverview()">重试</el-button>
          </div>
        </template>
      </el-alert>

      <div class="mobile-kpi-grid">
        <button
          v-for="item in mobileKpiCards"
          :key="item.key"
          class="mobile-kpi-card"
          type="button"
          @click="handleKpiClick(item)"
        >
          <span>{{ item.title }}</span>
          <strong>{{ item.value }}</strong>
          <small v-if="item.sub" class="mobile-kpi-sub">{{ item.sub }}</small>
        </button>
      </div>

      <section class="mobile-panel">
        <div class="mobile-panel-header">
          <h3>最近异常</h3>
          <el-button link type="primary" @click="router.push('/execution/reports')">全部报告</el-button>
        </div>
        <div v-if="recentProblemExecutions.length > 0" class="mobile-execution-list">
          <button
            type="button"
            v-for="item in recentProblemExecutions"
            :key="item.id"
            class="mobile-execution-item"
            @click="handleOpenRecent(item)"
          >
            <div class="mobile-execution-main">
              <strong>{{ item.scenario_name || '未命名场景' }}</strong>
              <span>{{ formatDateTime(item.start_time) }} · {{ item.executor_name || 'System' }}</span>
            </div>
            <el-tag size="small" :type="statusTagType(item.status)">{{ statusLabel(item.status) }}</el-tag>
          </button>
        </div>
        <div v-else class="ad-empty-state mobile-inline-empty">
          <h3>{{ loaded ? '暂无异常执行' : '正在获取运行状态…' }}</h3>
          <p>{{ loaded ? '当前时间范围内没有失败、告警或排队记录。' : '数据加载完成后会显示需要优先处理的执行。' }}</p>
          <el-button v-if="errorMessage" link type="primary" @click="fetchOverview()">重新加载</el-button>
        </div>
      </section>

      <section class="mobile-panel">
        <div class="mobile-panel-header">
          <h3>最近执行</h3>
          <el-button link type="primary" @click="router.push('/execution/reports')">查看</el-button>
        </div>
        <div v-if="overview.recent_executions?.length" class="mobile-execution-list">
          <button
            type="button"
            v-for="item in (overview.recent_executions || []).slice(0, 5)"
            :key="item.id"
            class="mobile-execution-item"
            @click="handleOpenRecent(item)"
          >
            <div class="mobile-execution-main">
              <strong>{{ item.scenario_name || '未命名场景' }}</strong>
              <span>{{ formatDateTime(item.start_time) }} · {{ formatDuration(item.duration) }}</span>
            </div>
            <el-tag size="small" :type="statusTagType(item.status)">{{ statusLabel(item.status) }}</el-tag>
          </button>
        </div>
        <div v-else class="ad-empty-state mobile-inline-empty">
          <h3>{{ loaded ? '暂无执行记录' : '正在获取执行记录…' }}</h3>
          <p>{{ loaded ? '前往用例或场景列表开始一次执行。' : '请稍候。' }}</p>
          <el-button v-if="loaded" link type="primary" @click="router.push('/ui/cases')">前往用例库</el-button>
          <el-button v-else-if="errorMessage" link type="primary" @click="fetchOverview()">重新加载</el-button>
        </div>
      </section>
    </div>

    <div v-else class="dashboard-scroll" v-loading="loading">
      <PageHeader title="运行大盘" class="dashboard-header">
        <template #meta>
          <span v-if="overview.generated_at" class="refresh-stamp">更新于 {{ formatTimeOnly(overview.generated_at) }}</span>
        </template>
        <template #actions>
          <div class="dashboard-filters">
            <el-select v-model="filters.range" aria-label="统计时间范围" style="width: 116px">
              <el-option label="近24小时" value="24h" /><el-option label="近7天" value="7d" /><el-option label="近30天" value="30d" />
            </el-select>
            <el-select v-model="filters.platform" aria-label="平台筛选" style="width: 116px">
              <el-option label="全部平台" value="all" /><el-option label="Android" value="android" /><el-option label="iOS" value="ios" />
            </el-select>
            <el-checkbox v-model="autoRefresh">自动刷新</el-checkbox>
            <el-button :loading="loading" @click="fetchOverview()">刷新</el-button>
          </div>
        </template>
      </PageHeader>

      <el-alert v-if="errorMessage" type="error" :title="errorMessage" :description="loaded ? '当前显示上次成功加载的数据，可点击刷新重试。' : '数据暂时无法加载，请点击刷新重试。'" show-icon :closable="false" />

      <div class="kpi-grid">
        <button v-for="item in kpiCards" :key="item.key" class="kpi-card" type="button" @click="handleKpiClick(item)">
          <div class="kpi-top">
            <span class="kpi-title">
              <span v-if="item.pulse" class="pulse-dot" />
              {{ item.title }}
            </span>
            <span v-if="item.delta" class="kpi-delta" :class="`kpi-delta--${item.delta.tone}`">{{ item.delta.text }}</span>
            <el-tag v-else-if="item.badge" size="small" type="warning" effect="light">{{ item.badge }}</el-tag>
          </div>
          <strong class="kpi-value" :class="{ 'kpi-value--danger': item.tone === 'danger' }">{{ item.value }}</strong>
          <span class="kpi-sub">{{ item.sub }}</span>
        </button>
      </div>

      <div class="asset-strip">
        <button v-for="item in assetItems" :key="item.key" type="button" class="asset-pill" @click="router.push(item.route)">
          <span class="asset-pill-label">{{ item.label }}</span>
          <strong class="asset-pill-value">{{ item.value }}</strong>
        </button>
      </div>

      <section class="block-grid three-col">
        <el-card shadow="never" class="panel-card special-card">
          <template #header>
            <div class="panel-header">
              <span>智能探索 / 流畅度</span>
              <el-button link type="primary" @click="router.push('/execution/reports?tab=fastbot')">全部报告</el-button>
            </div>
          </template>
          <div class="special-mini-stats">
            <div class="mini-stat">
              <span class="kpi-title">{{ rangeLabel }}执行</span>
              <strong>{{ loaded ? fastbotSummary.total_tasks : '—' }}</strong>
            </div>
            <div class="mini-stat">
              <span class="kpi-title">运行中</span>
              <strong>{{ loaded ? fastbotSummary.running_tasks : '—' }}</strong>
            </div>
            <div class="mini-stat">
              <span class="kpi-title">Crash / ANR</span>
              <strong :class="{ 'text-danger': (fastbotSummary.total_crashes + fastbotSummary.total_anrs) > 0 }">
                {{ loaded ? `${fastbotSummary.total_crashes}/${fastbotSummary.total_anrs}` : '—' }}
              </strong>
            </div>
          </div>
          <div v-if="fastbotSummary.recent_tasks?.length" class="special-recent-list">
            <button v-for="item in fastbotSummary.recent_tasks" :key="`fb-${item.id}`" type="button" class="special-recent-row" @click="handleOpenSpecialItem(item)">
              <div class="special-row-left">
                <span class="special-row-title" :title="item.name">{{ item.name }}</span>
                <el-tag v-if="item.session_type === 'fluency'" size="small" effect="plain">流畅度</el-tag>
              </div>
              <div class="special-row-right">
                <span class="special-metric" :class="{ 'text-danger': isSpecialIssueText(item) }">{{ item.metric_text }}</span>
                <el-tag size="small" :type="statusTagType(item.status)">{{ statusLabel(item.status) }}</el-tag>
              </div>
            </button>
          </div>
          <div v-else class="special-empty">
            <span>{{ loaded ? `${rangeLabel}暂无智能探索或流畅度记录` : '正在获取专项数据…' }}</span>
            <el-button link type="primary" @click="router.push('/special/fastbot')">前往发起</el-button>
          </div>
        </el-card>

        <el-card shadow="never" class="panel-card special-card">
          <template #header>
            <div class="panel-header">
              <span>冷热启动</span>
              <el-button link type="primary" @click="router.push('/execution/reports?tab=startup')">全部报告</el-button>
            </div>
          </template>
          <div class="special-mini-stats">
            <div class="mini-stat">
              <span class="kpi-title">{{ rangeLabel }}执行</span>
              <strong>{{ loaded ? startupSummary.total_tasks : '—' }}</strong>
            </div>
            <div class="mini-stat">
              <span class="kpi-title">运行中</span>
              <strong>{{ loaded ? startupSummary.running_tasks : '—' }}</strong>
            </div>
            <div class="mini-stat">
              <span class="kpi-title">慢启动次数</span>
              <strong :class="{ 'text-warning': startupSummary.slow_count > 0 }">
                {{ loaded ? startupSummary.slow_count : '—' }}
              </strong>
            </div>
          </div>
          <div v-if="startupSummary.recent_tasks?.length" class="special-recent-list">
            <button v-for="item in startupSummary.recent_tasks" :key="`st-${item.id}`" type="button" class="special-recent-row" @click="handleOpenSpecialItem(item)">
              <div class="special-row-left">
                <span class="special-row-title" :title="item.name">{{ item.name }}</span>
              </div>
              <div class="special-row-right">
                <span class="special-metric" :class="{ 'text-warning': isSpecialIssueText(item) }">{{ item.metric_text }}</span>
                <el-tag size="small" :type="statusTagType(item.status)">{{ statusLabel(item.status) }}</el-tag>
              </div>
            </button>
          </div>
          <div v-else class="special-empty">
            <span>{{ loaded ? `${rangeLabel}暂无冷热启动测试记录` : '正在获取专项数据…' }}</span>
            <el-button link type="primary" @click="router.push('/special/startup')">前往发起</el-button>
          </div>
        </el-card>

        <el-card shadow="never" class="panel-card special-card">
          <template #header>
            <div class="panel-header">
              <span>视觉兼容性</span>
              <el-button link type="primary" @click="router.push('/execution/reports?tab=compatibility')">全部报告</el-button>
            </div>
          </template>
          <div class="special-mini-stats">
            <div class="mini-stat">
              <span class="kpi-title">{{ rangeLabel }}执行</span>
              <strong>{{ loaded ? compatSummary.total_runs : '—' }}</strong>
            </div>
            <div class="mini-stat">
              <span class="kpi-title">运行中</span>
              <strong>{{ loaded ? compatSummary.running_runs : '—' }}</strong>
            </div>
            <div class="mini-stat">
              <span class="kpi-title">异常任务</span>
              <strong :class="{ 'text-danger': compatSummary.fail_runs > 0, 'text-warning': compatSummary.fail_runs === 0 && compatSummary.issue_runs > 0 }">
                {{ loaded ? compatSummary.issue_runs : '—' }}
              </strong>
            </div>
          </div>
          <div v-if="compatSummary.recent_runs?.length" class="special-recent-list">
            <button v-for="item in compatSummary.recent_runs" :key="`cm-${item.id}`" type="button" class="special-recent-row" @click="handleOpenSpecialItem(item)">
              <div class="special-row-left">
                <span class="special-row-title" :title="item.name">{{ item.name }}</span>
              </div>
              <div class="special-row-right">
                <span class="special-metric" :class="{ 'text-danger': isSpecialIssueText(item) }">{{ item.metric_text }}</span>
                <el-tag size="small" :type="statusTagType(item.status)">{{ statusLabel(item.status) }}</el-tag>
              </div>
            </button>
          </div>
          <div v-else class="special-empty">
            <span>{{ filters.platform === 'ios' ? '视觉兼容性当前仅支持 Android 平台' : (loaded ? `${rangeLabel}暂无视觉兼容性测试记录` : '正在获取专项数据…') }}</span>
            <el-button v-if="filters.platform !== 'ios'" link type="primary" @click="router.push('/special/compatibility/run')">前往发起</el-button>
          </div>
        </el-card>
      </section>

      <section ref="alertsSectionRef" class="block-grid activity-grid">
        <el-card shadow="never" class="panel-card">
          <template #header>
            <div class="panel-header">
              <span>最近执行（UI 场景）</span>
              <div class="panel-header-actions">
                <el-radio-group v-model="recentFilter" size="small">
                  <el-radio-button value="all">全部</el-radio-button>
                  <el-radio-button value="issue">仅异常</el-radio-button>
                  <el-radio-button value="running">运行中</el-radio-button>
                </el-radio-group>
                <el-button link type="primary" @click="router.push('/execution/reports')">全部报告</el-button>
              </div>
            </div>
          </template>
          <el-table v-if="filteredRecentExecutions.length" :data="filteredRecentExecutions" size="small">
            <el-table-column label="名称" min-width="160" show-overflow-tooltip>
              <template #default="{ row }">
                <button class="ad-name-button" @click="handleOpenRecent(row)">{{ row.scenario_name || '未命名场景' }}</button>
              </template>
            </el-table-column>
            <el-table-column label="平台" width="84">
              <template #default="{ row }">
                <el-tag size="small" effect="plain" type="info">{{ formatPlatformLabel(row.platform) }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="状态" width="88">
              <template #default="{ row }">
                <el-tag size="small" :type="statusTagType(row.status)">{{ statusLabel(row.status) }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="执行人" width="96" show-overflow-tooltip>
              <template #default="{ row }">{{ row.executor_name || 'System' }}</template>
            </el-table-column>
            <el-table-column label="开始时间" width="116">
              <template #default="{ row }">{{ formatDateTime(row.start_time) }}</template>
            </el-table-column>
            <el-table-column label="耗时" width="74">
              <template #default="{ row }">{{ formatDuration(row.duration) }}</template>
            </el-table-column>
          </el-table>
          <div v-else class="ad-empty-state">
            <h3>{{ recentFilter !== 'all' ? '该筛选下暂无记录' : (loaded ? '开始第一次执行' : '等待执行数据') }}</h3>
            <p>{{ recentFilter !== 'all' ? '切换查看全部 UI 执行记录。' : '选择用例或场景运行后，在这里查看执行结果。' }}</p>
            <el-button v-if="recentFilter !== 'all'" @click="recentFilter = 'all'">查看全部</el-button>
            <el-button v-else @click="router.push('/ui/cases')">前往用例库</el-button>
          </div>
        </el-card>

        <el-card shadow="never" class="panel-card">
          <template #header>
            <div class="panel-header">
              <span>需要关注</span>
              <span v-if="overview.alerts?.length" class="alert-count-hint">{{ overview.alerts.length }} 条告警</span>
            </div>
          </template>
          <div class="alerts-list">
            <button
              v-for="(item, idx) in overview.alerts"
              :key="`alert-${idx}-${item.type}`"
              type="button"
              class="alert-card"
              :class="`alert-card--${item.level}`"
              @click="handleAlertClick(item)"
            >
              <div class="alert-card-head">
                <el-tag size="small" :type="item.level === 'danger' ? 'danger' : (item.level === 'warning' ? 'warning' : 'info')" effect="light">
                  {{ alertCategoryLabel(item.category) }}
                </el-tag>
                <strong class="alert-card-title">{{ item.title }}</strong>
                <span v-if="item.route" class="alert-arrow">查看</span>
              </div>
              <p class="alert-card-desc">{{ item.message }}</p>
            </button>

            <div v-if="runningExecutions.length || recentProblemExecutions.length" class="quick-activity-group">
              <div class="quick-activity-title">UI 快速定位</div>
              <button v-for="item in runningExecutions.slice(0, 3)" :key="`run-${item.id}`" class="activity-link" @click="handleOpenRecent(item)">
                <span>{{ item.scenario_name || '未命名场景' }}</span>
                <el-tag :type="statusTagType(item.status)" size="small">{{ statusLabel(item.status) }}</el-tag>
              </button>
              <button v-for="item in recentProblemExecutions.slice(0, 4)" :key="`prob-${item.id}`" class="activity-link" @click="handleOpenRecent(item)">
                <span>{{ item.scenario_name || '未命名场景' }}</span>
                <el-tag :type="statusTagType(item.status)" size="small">{{ statusLabel(item.status) }}</el-tag>
              </button>
            </div>

            <p v-if="!overview.alerts.length && !recentProblemExecutions.length && !runningExecutions.length" class="quiet-state">
              {{ loaded ? '当前全平台运行健康，没有待处理告警或异常。' : '正在获取运行状态…' }}
            </p>
          </div>
        </el-card>
      </section>

      <section class="block-grid two-col">
        <el-card shadow="never" class="panel-card" :class="{ 'span-all': !hasApiRuns }">
          <template #header><div class="panel-header"><span>接口自动化</span><el-button link type="primary" @click="router.push('/execution/reports?tab=api')">全部接口报告</el-button></div></template>
          <div class="api-stats"><div v-for="item in apiStats" :key="item.key" class="api-stat"><span class="kpi-title">{{ item.title }}</span><strong class="api-stat-value">{{ item.value }}</strong></div></div>
          <el-table v-if="apiBlock?.recent_runs?.length" :data="apiBlock.recent_runs" size="small">
            <el-table-column label="场景" min-width="150" show-overflow-tooltip><template #default="{ row }"><button class="ad-name-button" @click="handleOpenApiRun(row)">{{ row.scenario_name || '未命名场景' }}</button></template></el-table-column>
            <el-table-column prop="env_name" label="环境" min-width="90" show-overflow-tooltip />
            <el-table-column label="状态" width="88"><template #default="{ row }"><el-tag size="small" :type="statusTagType(row.status)">{{ statusLabel(row.status) }}</el-tag></template></el-table-column>
            <el-table-column label="开始时间" width="116"><template #default="{ row }">{{ formatDateTime(row.start_time) }}</template></el-table-column>
            <el-table-column label="耗时" width="72"><template #default="{ row }">{{ formatDuration(row.duration) }}</template></el-table-column>
          </el-table>
          <div v-else class="ad-empty-state"><h3>{{ loaded ? '还没有接口运行' : '等待接口数据' }}</h3><p>编排接口场景并运行后，结果会汇总到这里。</p><el-button @click="router.push('/api-testing/scenarios')">前往自动化场景</el-button></div>
        </el-card>
        <el-card v-if="hasApiRuns" shadow="never" class="panel-card"><template #header><div class="panel-header">接口执行趋势</div></template><v-chart class="chart-box" :theme="chartTheme" :option="apiTrendOption" autoresize /></el-card>
      </section>

      <section v-if="hasExecutions" class="block-grid two-col">
        <el-card shadow="never" class="panel-card"><template #header><div class="panel-header">UI 执行趋势</div></template><v-chart class="chart-box" :theme="chartTheme" :option="trendOption" autoresize /></el-card>
        <el-card shadow="never" class="panel-card"><template #header><div class="panel-header">UI 状态分布</div></template><v-chart class="chart-box" :theme="chartTheme" :option="statusPieOption" autoresize /></el-card>
      </section>

      <section class="block-grid two-col">
        <el-card shadow="never" class="panel-card">
          <template #header>
            <div class="panel-header">
              <span>风险场景排行</span>
              <div class="panel-header-actions">
                <el-radio-group v-model="riskTab" size="small">
                  <el-radio-button value="failed">高失败 Top</el-radio-button>
                  <el-radio-button value="flaky">波动 Flaky</el-radio-button>
                </el-radio-group>
                <el-button link type="primary" @click="showFlakyDrawer = true">完整分析</el-button>
              </div>
            </div>
          </template>
          <el-table
            v-if="riskTab === 'failed'"
            :data="overview.top_failed_scenarios"
            size="small"
            :empty-text="loaded ? '所选时间范围内暂无失败场景' : '等待数据'"
          >
            <el-table-column label="场景" min-width="150" show-overflow-tooltip>
              <template #default="{ row }">
                <button class="ad-name-button" @click="handleOpenRiskScenario(row, 'failed')">{{ row.name }}</button>
              </template>
            </el-table-column>
            <el-table-column label="失败 / 总计" width="94">
              <template #default="{ row }">{{ row.fail_count }} / {{ row.total_count || row.fail_count }}</template>
            </el-table-column>
            <el-table-column label="失败率" width="136">
              <template #default="{ row }">
                <div class="rate-cell">
                  <el-progress :percentage="Math.min(100, Number(row.fail_rate || 0))" :show-text="false" :stroke-width="6" status="exception" class="rate-progress" />
                  <span>{{ Number(row.fail_rate || 0).toFixed(1) }}%</span>
                </div>
              </template>
            </el-table-column>
          </el-table>
          <el-table
            v-else
            :data="overview.flaky_scenarios"
            size="small"
            :empty-text="loaded ? '暂无满足采样门槛的波动场景' : '等待数据'"
          >
            <el-table-column label="场景" min-width="150" show-overflow-tooltip>
              <template #default="{ row }">
                <button class="ad-name-button" @click="handleOpenRiskScenario(row, 'flaky')">{{ row.scenario_name }}</button>
              </template>
            </el-table-column>
            <el-table-column label="Flaky 评分" width="88">
              <template #default="{ row }">
                <el-tag size="small" :type="row.score >= 60 ? 'danger' : (row.score >= 30 ? 'warning' : 'info')">{{ Number(row.score || 0).toFixed(1) }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="通过率" width="76">
              <template #default="{ row }">{{ Number(row.pass_rate || 0).toFixed(1) }}%</template>
            </el-table-column>
            <el-table-column label="翻转" width="64">
              <template #default="{ row }">{{ row.flip_count }}次</template>
            </el-table-column>
          </el-table>
        </el-card>

        <el-card shadow="never" class="panel-card">
          <template #header>
            <div class="panel-header">
              <span>即将执行任务</span>
              <el-button link @click="router.push('/execution/tasks')">管理任务</el-button>
            </div>
          </template>
          <el-table :data="overview.upcoming_tasks" size="small" :empty-text="loaded ? '暂无计划中的任务' : '等待数据'">
            <el-table-column label="任务" min-width="130" show-overflow-tooltip>
              <template #default="{ row }">
                <div class="task-name-cell">
                  <el-tag size="small" :type="taskTypeTagType(row.task_type)" effect="plain">{{ taskTypeLabel(row.task_type) }}</el-tag>
                  <span class="task-name-text">{{ row.name }}</span>
                </div>
              </template>
            </el-table-column>
            <el-table-column prop="scenario_name" label="执行内容" min-width="110" show-overflow-tooltip />
            <el-table-column prop="formatted_schedule" label="触发规则" min-width="110" show-overflow-tooltip />
            <el-table-column label="下次执行" width="116">
              <template #default="{ row }">{{ formatDateTime(row.next_run_time) }}</template>
            </el-table-column>
          </el-table>
        </el-card>
      </section>
    </div>

    <FlakyAnalysisDrawer v-model="showFlakyDrawer" />
  </div>
</template>

<style scoped>
.dashboard-page { height: 100%; min-height: 0; display: flex; flex-direction: column; background: var(--ad-bg); }
.dashboard-scroll { flex: 1; min-height: 0; overflow-y: auto; overflow-x: hidden; padding: 16px; display: flex; flex-direction: column; gap: 16px; }
.dashboard-header { margin-bottom: 0; }
.refresh-stamp { font-size: 12px; color: var(--ad-muted); background: var(--ad-sidebar); border: 1px solid var(--ad-border); border-radius: 999px; padding: 1px 8px; }
.dashboard-filters { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.kpi-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }
.kpi-card { border: 1px solid var(--ad-border); background: var(--ad-surface); border-radius: 8px; padding: 14px 16px; text-align: left; display: flex; flex-direction: column; gap: 6px; transition: border-color 0.15s ease; }
.kpi-card:hover { border-color: var(--ad-primary); }
.kpi-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; min-height: 20px; }
.kpi-title { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; color: var(--ad-muted); }
.pulse-dot { width: 8px; height: 8px; border-radius: 999px; background: var(--ad-success); box-shadow: 0 0 0 3px var(--ad-success-soft); flex-shrink: 0; }
.kpi-value { display: block; font-size: 26px; line-height: 1.2; color: var(--ad-text); font-weight: 600; font-variant-numeric: tabular-nums; }
.kpi-value--danger { color: var(--ad-danger); }
.kpi-sub { font-size: 12px; color: var(--ad-muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.kpi-delta { font-size: 11px; font-weight: 500; padding: 1px 6px; border-radius: 4px; font-variant-numeric: tabular-nums; white-space: nowrap; }
.kpi-delta--up { color: var(--ad-success); background: var(--ad-success-soft); }
.kpi-delta--down { color: var(--ad-danger); background: var(--ad-danger-soft); }
.kpi-delta--flat { color: var(--ad-muted); background: var(--ad-sidebar); }
.asset-strip { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); gap: 10px; }
.asset-pill { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 8px 12px; border: 1px solid var(--ad-border); border-radius: 6px; background: var(--ad-surface); text-align: left; transition: border-color 0.15s ease; }
.asset-pill:hover { border-color: var(--ad-primary); }
.asset-pill-label { font-size: 12px; color: var(--ad-muted); }
.asset-pill-value { font-size: 14px; font-weight: 600; color: var(--ad-text); font-variant-numeric: tabular-nums; }
.block-grid { display: grid; gap: 16px; }
.two-col { grid-template-columns: repeat(2, minmax(0, 1fr)); }
.three-col { grid-template-columns: repeat(3, minmax(0, 1fr)); }
.span-all { grid-column: 1 / -1; }
.special-card { display: flex; flex-direction: column; }
.special-mini-stats { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; margin-bottom: 12px; }
.mini-stat { padding: 8px 10px; border: 1px solid var(--ad-border); border-radius: 6px; background: var(--ad-bg); min-width: 0; }
.mini-stat strong { display: block; margin-top: 4px; font-size: 18px; line-height: 1.2; color: var(--ad-text); font-variant-numeric: tabular-nums; }
.text-danger { color: var(--ad-danger) !important; }
.text-warning { color: var(--ad-warning) !important; }
.special-recent-list { display: flex; flex-direction: column; gap: 6px; }
.special-recent-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; width: 100%; padding: 7px 10px; border: 1px solid var(--ad-border); border-radius: 6px; background: var(--ad-surface); text-align: left; transition: border-color 0.15s ease, background-color 0.15s ease; }
.special-recent-row:hover { border-color: var(--ad-primary); background: var(--ad-bg); }
.special-row-left { display: flex; align-items: center; gap: 6px; min-width: 0; flex: 1; }
.special-row-title { font-size: 12px; font-weight: 500; color: var(--ad-text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.special-row-right { display: flex; align-items: center; gap: 6px; flex-shrink: 0; }
.special-metric { font-size: 12px; color: var(--ad-muted); white-space: nowrap; }
.special-empty { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 14px 12px; border: 1px dashed var(--ad-border); border-radius: 6px; color: var(--ad-muted); font-size: 12px; }
.api-stats { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 10px; margin-bottom: 12px; }
.api-stat { padding: 10px 12px; border: 1px solid var(--ad-border); border-radius: 8px; background: var(--ad-bg); min-width: 0; }
.api-stat-value { display: block; margin-top: 6px; font-size: 20px; line-height: 1.2; font-weight: 600; color: var(--ad-text); font-variant-numeric: tabular-nums; }
.activity-grid { grid-template-columns: minmax(0, 1.65fr) minmax(280px, 1fr); }
.panel-card { min-width: 0; border-radius: var(--ad-panel-radius); }
.panel-header { display: flex; align-items: center; justify-content: space-between; gap: 8px; font-size: 13px; font-weight: 600; color: var(--ad-text); min-height: 24px; flex-wrap: wrap; }
.panel-header-actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.chart-box { height: 240px; width: 100%; }
.alerts-list { display: flex; flex-direction: column; gap: 8px; }
.alert-count-hint { font-size: 12px; font-weight: 500; color: var(--ad-danger); }
.alert-card { width: 100%; text-align: left; border: 1px solid var(--ad-border); border-left-width: 3px; border-radius: 6px; padding: 10px 12px; background: var(--ad-surface); display: flex; flex-direction: column; gap: 4px; transition: border-color 0.15s ease, background-color 0.15s ease; }
.alert-card:hover { background: var(--ad-bg); border-color: var(--ad-primary); }
.alert-card--danger { border-left-color: var(--ad-danger); }
.alert-card--warning { border-left-color: var(--ad-warning); }
.alert-card--info { border-left-color: var(--ad-primary); }
.alert-card-head { display: flex; align-items: center; gap: 6px; min-width: 0; }
.alert-card-title { font-size: 12px; font-weight: 600; color: var(--ad-text); flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.alert-arrow { font-size: 11px; color: var(--ad-primary); flex-shrink: 0; }
.alert-card-desc { margin: 0; font-size: 12px; color: var(--ad-muted); line-height: 1.4; }
.quick-activity-group { margin-top: 4px; padding-top: 8px; border-top: 1px solid var(--ad-border); }
.quick-activity-title { font-size: 11px; color: var(--ad-muted); margin-bottom: 4px; font-weight: 500; }
.activity-link { display: flex; align-items: center; justify-content: space-between; gap: 8px; width: 100%; border: 0; border-bottom: 1px solid var(--ad-border); padding: 7px 0; background: transparent; font: inherit; text-align: left; color: var(--ad-text); }
.activity-link:last-child { border-bottom: 0; }
.activity-link:hover > span { color: var(--ad-primary); }
.activity-link > span { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.quiet-state { margin: 8px 0; color: var(--ad-muted); }
.rate-cell { display: flex; align-items: center; gap: 8px; }
.rate-progress { flex: 1; min-width: 52px; }
.rate-cell span { font-variant-numeric: tabular-nums; font-size: 12px; width: 42px; text-align: right; }
.task-name-cell { display: flex; align-items: center; gap: 6px; min-width: 0; }
.task-name-text { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.mobile-dashboard { flex: 1; min-height: 0; overflow-y: auto; padding: 12px; display: flex; flex-direction: column; gap: 12px; }
.mobile-error-content { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.mobile-inline-empty { padding: 20px 8px; }
.mobile-kpi-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
.mobile-kpi-card { border: 1px solid var(--ad-border); border-radius: 8px; background: var(--ad-surface); padding: 14px; text-align: left; display: flex; flex-direction: column; gap: 6px; }
.mobile-kpi-card span { font-size: 14px; color: var(--ad-muted); }
.mobile-kpi-card strong { font-size: 24px; color: var(--ad-text); line-height: 1.2; }
.mobile-kpi-sub { font-size: 12px; color: var(--ad-muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.mobile-panel { border: 1px solid var(--ad-border); border-radius: 8px; background: var(--ad-surface); padding: 12px; }
.mobile-panel-header { display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px; }
.mobile-panel-header h3 { margin: 0; font-size: 16px; }
.mobile-execution-list { display: flex; flex-direction: column; gap: 8px; }
.mobile-execution-item { width: 100%; background: transparent; text-align: left; border: 1px solid var(--ad-border); border-radius: 6px; padding: 10px; display: flex; align-items: center; justify-content: space-between; gap: 8px; cursor: pointer; }
.mobile-execution-main { min-width: 0; display: flex; flex-direction: column; gap: 4px; }
.mobile-execution-main strong { font-size: 14px; color: var(--ad-text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.mobile-execution-main span { font-size: 14px; color: var(--ad-muted); }
@media (max-width: 1200px) { .three-col { grid-template-columns: repeat(2, minmax(0, 1fr)); } .asset-strip { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
@media (max-width: 1100px) { .activity-grid, .two-col, .three-col { grid-template-columns: 1fr; } .api-stats { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
@media (max-width: 720px) { .kpi-grid, .asset-strip { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
</style>
