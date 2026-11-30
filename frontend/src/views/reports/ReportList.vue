<script setup>
import { ref, nextTick, onActivated, onDeactivated, onMounted, onUnmounted, computed, watch } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { Search, Refresh, Delete, View, CircleClose, TrendCharts, MoreFilled, VideoPlay } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import api from '@/api'
import { deviceNameFromRecord } from '@/utils/deviceName'
import dayjs from 'dayjs'
import { useClientMode } from '@/composables/useClientMode'
import { runStatusTagType, runStatusLabel, runSourceLabel } from '@/utils/statusMeta'
import { submitExecution, UNKNOWN_LAUNCH_MESSAGE } from '@/utils/executionLaunch'
import FlakyAnalysisDrawer from './FlakyAnalysisDrawer.vue'
import ApiRunList from '../api-testing/RunList.vue'
import PageHeader from '@/components/PageHeader.vue'
import { createPollingLoop, pollRequestConfig } from '@/utils/polling'
import {
    startupModeLabel,
    startupPlatformLabel,
    startupExecutorLabel,
    startupCounts,
    startupProgressText,
    startupCanViewReport,
    startupPercentileText,
    startupThresholdMetric,
    startupMetricLabel,
    isStartupActive,
} from '@/utils/startup'

const router = useRouter()
const route = useRoute()
const { isMobileMode } = useClientMode()

// ========== 顶层 Tab ==========
const resolveTab = (tab) => (['api', 'fastbot', 'startup', 'compatibility'].includes(tab) ? tab : 'ui')
const activeTab = ref(resolveTab(route.query.tab))
const syncReportTabQuery = tab => {
    const queryTab = tab === 'ui' ? undefined : tab
    if (String(route.query.tab || '') === String(queryTab || '')) return
    router.replace({ query: { ...route.query, tab: queryTab } })
}

// ========== 通用格式化与交互辅助 ==========
const formatDate = (date) => (date ? dayjs(date).format('MM-DD HH:mm:ss') : '-')
const formatFullDate = (date) => (date ? dayjs(date).format('YYYY-MM-DD HH:mm:ss') : '-')
const formatSecondsDuration = (seconds) => {
    if (seconds === null || seconds === undefined || Number.isNaN(Number(seconds))) return '-'
    const val = Math.max(0, Number(seconds))
    if (val < 60) return `${Math.round(val)}s`
    const m = Math.floor(val / 60)
    const s = Math.round(val % 60)
    return `${m}m ${s}s`
}
const getDuration = (seconds) => (!seconds ? '0s' : formatSecondsDuration(seconds))
const formatSpanDuration = (startedAt, finishedAt, active) => {
    if (!startedAt) return '-'
    if (!finishedAt && !active) return '-'
    const end = finishedAt ? dayjs(finishedAt) : dayjs()
    const secs = Math.max(0, end.diff(dayjs(startedAt), 'second'))
    return formatSecondsDuration(secs)
}

const isUserCancelError = (err) => err === 'cancel' || err === 'close'

const restoreSelection = async (tableRef, selectedRowsRef, keyField, items, isSelectable, prevSelectedKeys = null) => {
    const selectedKeys = prevSelectedKeys || new Set((selectedRowsRef.value || []).map(item => item?.[keyField]))
    if (selectedKeys.size === 0) {
        selectedRowsRef.value = []
        return
    }
    await nextTick()
    const table = tableRef.value
    if (!table?.clearSelection || !table?.toggleRowSelection) return
    table.clearSelection()
    const nextSelected = []
    for (const item of items) {
        if (selectedKeys.has(item?.[keyField]) && isSelectable(item)) {
            table.toggleRowSelection(item, true)
            nextSelected.push(item)
        }
    }
    selectedRowsRef.value = nextSelected
}

const runBatchDelete = async ({ rows, deletingRef, confirmMessage, requestFn, refreshFn, label }) => {
    if (!rows.length || deletingRef.value) return
    try {
        await ElMessageBox.confirm(confirmMessage, '批量删除确认', {
            type: 'warning',
            confirmButtonText: '确认删除',
            cancelButtonText: '取消',
        })
    } catch {
        return
    }
    deletingRef.value = true
    try {
        const { data } = await requestFn()
        const deletedCount = Number(data?.deleted_count || 0)
        const skippedRunning = Number(data?.skipped_running_count || 0)
        const skippedForbidden = Number(data?.skipped_forbidden_count || 0)
        const skipNotes = []
        if (skippedRunning > 0) skipNotes.push(`跳过 ${skippedRunning} 条运行中`)
        if (skippedForbidden > 0) skipNotes.push(`跳过 ${skippedForbidden} 条无权限`)
        if (skipNotes.length > 0) {
            ElMessage.warning(`已删除 ${deletedCount} 条${label}，${skipNotes.join('、')}`)
        } else {
            ElMessage.success(`已删除 ${deletedCount} 条${label}`)
        }
        await refreshFn()
    } catch (err) {
        ElMessage.error('批量删除失败：' + (err.response?.data?.detail || err.message || '未知错误'))
    } finally {
        deletingRef.value = false
    }
}

// ========== UI 场景报告 ==========
const loading = ref(false)
const executions = ref([])
const searchQuery = ref('')
const filterStatus = ref('all')
const currentPage = ref(1)
const pageSize = ref(20)
const totalRecords = ref(0)
const devicesMap = ref({})
const devicesLoaded = ref(false)
const stoppingDeviceSerial = ref('')
const showFlakyDrawer = ref(false)
const selectedBatch = ref(null)
const batchDrawerVisible = ref(false)
const uiReportTableRef = ref(null)
const selectedBatchRows = ref([])
const batchDeleting = ref(false)
const rerunningFailed = ref(false)
const reportErrors = ref({})

const handleBatchView = row => {
    if (row.executions.length === 1) return handleView(row.executions[0].id)
    selectedBatch.value = row
    batchDrawerVisible.value = true
}
const handleExecutionCommand = (command, row) => {
    if (command === 'download') handleDownload(row)
    if (command === 'delete') handleDeleteExecution(row.id)
}
const handleBatchCommand = (command, row) => {
    if (command === 'download' && row.executions?.length === 1) handleDownload(row.executions[0])
    if (command === 'detail') {
        selectedBatch.value = row
        batchDrawerVisible.value = true
    }
    if (command === 'delete') handleDeleteBatch(row)
}

const fetchDevices = async () => {
    try {
        // 全量设备列表：/fastbot/devices 默认不返回 iOS 设备，iOS 报告行会退回显示设备编号
        const { data } = await api.getDeviceList({ timeout: 30000 })
        const map = {}
        data.forEach(d => {
            map[d.serial] = d
        })
        devicesMap.value = map
        devicesLoaded.value = true
    } catch (e) {
        console.error('Failed to fetch devices for map:', e)
    }
}

const formatDeviceName = (deviceSerial, fallbackInfo) => {
    return deviceNameFromRecord(deviceSerial, devicesMap.value[deviceSerial], fallbackInfo, '未知设备')
}

const isExecutionRunning = (status) => {
    const normalized = String(status || '').toUpperCase()
    return normalized === 'RUNNING' || normalized === 'PENDING'
}

const groupExecutionsByBatch = (data) => {
    const grouped = []
    const batchMap = {}

    data.forEach(item => {
        const bId = item.batch_id || `single_${item.id}`
        if (!batchMap[bId]) {
            batchMap[bId] = {
                batch_id: bId,
                batch_name: item.batch_name || item.scenario_name,
                scenario_id: Number(item.scenario_id || 0),
                scenario_name: item.scenario_name,
                env_id: item.env_id ?? null,
                start_time: item.start_time,
                executor_name: item.executor_name,
                status: 'RUNNING',
                duration: 0,
                executions: [],
            }
            grouped.push(batchMap[bId])
        } else {
            if (!batchMap[bId].scenario_id && Number(item.scenario_id || 0) > 0) {
                batchMap[bId].scenario_id = Number(item.scenario_id)
            }
            if (batchMap[bId].env_id == null && item.env_id != null) {
                batchMap[bId].env_id = item.env_id
            }
        }
        batchMap[bId].executions.push(item)
    })

    grouped.forEach(g => {
        let anyRunning = false
        let anyFail = false
        let anyWarning = false
        let anyAborted = false
        let maxDuration = 0

        g.executions.forEach(e => {
            if (e.status === 'RUNNING' || e.status === 'PENDING') anyRunning = true
            else if (e.status === 'FAIL' || e.status === 'ERROR') anyFail = true
            else if (e.status === 'WARNING') anyWarning = true
            else if (e.status === 'ABORTED') anyAborted = true

            if (e.duration > maxDuration) maxDuration = e.duration
        })

        if (anyRunning) g.status = 'RUNNING'
        else if (anyFail) g.status = 'FAIL'
        else if (anyWarning) g.status = 'WARNING'
        else if (anyAborted) g.status = 'ABORTED'
        else g.status = 'PASS'

        g.duration = maxDuration
    })

    return grouped
}

const fetchData = async ({ quiet = false, clampEmptyPage = false } = {}) => {
    if (!quiet) loading.value = true
    reportErrors.value.ui = ''
    try {
        const params = {
            skip: (currentPage.value - 1) * pageSize.value,
            limit: pageSize.value,
        }
        if (filterStatus.value !== 'all') {
            params.status = filterStatus.value.toUpperCase()
        }
        if (searchQuery.value) {
            params.keyword = searchQuery.value
        }
        const reportsRes = await api.getReports(params, quiet ? pollRequestConfig() : undefined)
        const data = reportsRes.data.items || []
        totalRecords.value = reportsRes.data.total || 0
        if (clampEmptyPage && data.length === 0 && currentPage.value > 1) {
            currentPage.value -= 1
            return fetchData({ quiet, clampEmptyPage: false })
        }
        const prevSelectedKeys = quiet ? new Set((selectedBatchRows.value || []).map(item => item.batch_id)) : null
        const grouped = groupExecutionsByBatch(data)
        executions.value = grouped
        if (quiet) {
            await restoreSelection(
                uiReportTableRef,
                selectedBatchRows,
                'batch_id',
                grouped,
                row => !isExecutionRunning(row.status),
                prevSelectedKeys,
            )
        } else {
            selectedBatchRows.value = []
            uiReportTableRef.value?.clearSelection?.()
        }
        if (selectedBatch.value) {
            const matched = grouped.find(group => group.batch_id === selectedBatch.value.batch_id)
            if (matched) selectedBatch.value = matched
        }
    } catch (err) {
        if (!quiet) {
            reportErrors.value.ui = '加载报告失败，请重试'
            ElMessage.error('获取报告数据失败')
        }
    } finally {
        loading.value = false
    }
}

const handleSearch = () => { currentPage.value = 1; fetchData() }
const resetUiFilters = () => { searchQuery.value = ''; filterStatus.value = 'all'; handleSearch() }
const handleSizeChange = (val) => { pageSize.value = val; currentPage.value = 1; fetchData() }
const handleCurrentChange = (val) => { currentPage.value = val; fetchData() }
const handleView = (id) => { router.push(`/execution/reports/${id}`) }
const handleDownload = (item) => { window.open(api.getReportDownloadUrl(item.id), '_blank') }

const handleStopExecutionFromReport = async (item) => {
    if (stoppingDeviceSerial.value) return
    if (!item?.device_serial) {
        ElMessage.warning('该执行记录缺少设备信息，无法停止')
        return
    }
    stoppingDeviceSerial.value = item.device_serial
    try {
        await ElMessageBox.confirm(
            `确定要停止 ${formatDeviceName(item.device_serial, item.device_info)} 当前执行吗？`,
            '停止当前设备执行',
            { type: 'warning', confirmButtonText: '停止执行', cancelButtonText: '取消' }
        )
        const { data } = await api.stopDeviceExecution(item.device_serial)
        const count = Number(data?.recovered_executions || 0)
        ElMessage.success(count > 0 ? `已停止 ${count} 条运行中执行` : '已发送停止指令')
        await Promise.all([fetchDevices(), fetchData()])
    } catch (err) {
        if (!isUserCancelError(err)) {
            ElMessage.error('停止失败：' + (err.response?.data?.detail || err.message))
        }
    } finally {
        stoppingDeviceSerial.value = ''
    }
}

const handleDeleteExecution = async (executionId) => {
    try {
        await ElMessageBox.confirm('确定删除该条执行记录？相关截图和报告文件也将被删除。', '警告', {
            type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消',
        })
        await api.deleteExecution(executionId)
        ElMessage.success('已删除')
        await fetchData({ clampEmptyPage: true })
        if (batchDrawerVisible.value && selectedBatch.value) {
            const remaining = (selectedBatch.value.executions || []).filter(item => item.id !== executionId)
            if (remaining.length === 0) batchDrawerVisible.value = false
            else selectedBatch.value = { ...selectedBatch.value, executions: remaining }
        }
    } catch (err) {
        if (!isUserCancelError(err)) {
            ElMessage.error(err.response?.data?.detail || err.message || '删除失败')
        }
    }
}

const handleDeleteBatch = async (row) => {
    if (row.batch_id.startsWith('single_')) {
        return handleDeleteExecution(row.executions[0].id)
    }
    try {
        await ElMessageBox.confirm(
            `确定删除批次「${row.batch_name}」的所有执行记录（${row.executions.length} 条）？相关截图和报告文件也将被删除。`,
            '警告',
            { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' }
        )
        await api.deleteBatch(row.batch_id)
        ElMessage.success('已删除')
        await fetchData({ clampEmptyPage: true })
    } catch (err) {
        if (!isUserCancelError(err)) {
            ElMessage.error(err.response?.data?.detail || err.message || '删除失败')
        }
    }
}

const isFailedExecutionStatus = (status) => ['FAIL', 'ERROR', 'ABORTED'].includes(String(status || '').toUpperCase())

const selectedBatchFailedExecutions = computed(() =>
    (selectedBatch.value?.executions || []).filter(item => isFailedExecutionStatus(item.status) && item.device_serial)
)

const buildBatchDeletePayload = (rows) => {
    const batchIds = []
    const executionIds = []
    for (const row of rows || []) {
        const bId = String(row?.batch_id || '')
        if (!bId) continue
        if (bId.startsWith('single_')) {
            const firstId = row.executions?.[0]?.id
            if (firstId) executionIds.push(firstId)
        } else {
            batchIds.push(bId)
        }
    }
    return { batch_ids: batchIds, execution_ids: executionIds }
}

const handleBatchDeleteSelected = async () => {
    const totalExecs = selectedBatchRows.value.reduce((acc, g) => acc + (g.executions?.length || 0), 0)
    const payload = buildBatchDeletePayload(selectedBatchRows.value)
    await runBatchDelete({
        rows: selectedBatchRows.value,
        deletingRef: batchDeleting,
        confirmMessage: `确定批量删除已选的 ${selectedBatchRows.value.length} 个批次（共 ${totalExecs} 条执行记录）？相关截图和报告文件也将被删除。`,
        requestFn: () => api.batchDeleteReports(payload),
        refreshFn: () => fetchData({ clampEmptyPage: true }),
        label: '执行记录',
    })
}

const handleRerunFailedDevices = async () => {
    const batch = selectedBatch.value
    const scenarioId = Number(batch?.scenario_id || 0)
    const devices = [...new Set(selectedBatchFailedExecutions.value.map(item => item.device_serial).filter(Boolean))]
    if (!scenarioId || !devices.length || rerunningFailed.value) return
    try {
        await ElMessageBox.confirm(
            `确定使用场景「${batch.scenario_name || batch.batch_name}」重跑以下 ${devices.length} 台失败设备？`,
            '重跑失败设备',
            { type: 'info', confirmButtonText: '立即重跑', cancelButtonText: '取消' }
        )
    } catch {
        return
    }
    rerunningFailed.value = true
    try {
        await submitExecution(api, {
            kind: 'scenario',
            targetId: scenarioId,
            envId: batch.env_id ?? null,
            devices,
        })
        ElMessage.success(`已重新提交 ${devices.length} 台失败设备的执行任务`)
        batchDrawerVisible.value = false
        await fetchData()
    } catch (err) {
        if (err?.launchPending) {
            ElMessage.warning(UNKNOWN_LAUNCH_MESSAGE)
        } else {
            ElMessage.error('重跑失败：' + (err.response?.data?.detail || err.message || '未知错误'))
        }
    } finally {
        rerunningFailed.value = false
    }
}

// ========== 智能探索报告 ==========
const fbLoading = ref(false)
const fbTasks = ref([])
const fbSearch = ref('')
const fbStatus = ref('all')
const fbPage = ref(1)
const fbPageSize = ref(20)
const fbTotal = ref(0)
const fbTableRef = ref(null)
const selectedFbRows = ref([])
const fbBatchDeleting = ref(false)
const fbStopping = ref([])

const isFastbotActive = (status) => ['RUNNING', 'PENDING', 'QUEUED', 'CLAIMED'].includes(String(status || '').toUpperCase())
const canViewFbReport = (row) => Boolean(row?.report_ready || ['COMPLETED', 'ABORTED'].includes(String(row?.status || '').toUpperCase()))

const fetchFbTasks = async ({ quiet = false, clampEmptyPage = false } = {}) => {
    if (!quiet) fbLoading.value = true
    reportErrors.value.fastbot = ''
    try {
        const params = {
            skip: (fbPage.value - 1) * fbPageSize.value,
            limit: fbPageSize.value,
        }
        if (fbSearch.value) params.keyword = fbSearch.value
        if (fbStatus.value !== 'all') params.status = fbStatus.value.toUpperCase()
        const res = await api.getFastbotTasks(params, quiet ? pollRequestConfig() : undefined)
        const items = res.data.items || []
        fbTotal.value = res.data.total || 0
        if (clampEmptyPage && items.length === 0 && fbPage.value > 1) {
            fbPage.value -= 1
            return fetchFbTasks({ quiet, clampEmptyPage: false })
        }
        const prevSelectedKeys = quiet ? new Set((selectedFbRows.value || []).map(item => item.id)) : null
        fbTasks.value = items
        if (quiet) {
            await restoreSelection(
                fbTableRef,
                selectedFbRows,
                'id',
                fbTasksWithDevice.value,
                row => !isFastbotActive(row.status),
                prevSelectedKeys,
            )
        } else {
            selectedFbRows.value = []
            fbTableRef.value?.clearSelection?.()
        }
    } catch (err) {
        if (!quiet) {
            reportErrors.value.fastbot = '加载报告失败，请重试'
            console.error('获取探索任务失败', err)
        }
    } finally {
        fbLoading.value = false
    }
}

const handleFbSearch = () => { fbPage.value = 1; fetchFbTasks() }
const resetFbFilters = () => { fbSearch.value = ''; fbStatus.value = 'all'; handleFbSearch() }
const handleFbPageChange = (val) => { fbPage.value = val; fetchFbTasks() }
const handleFbSizeChange = (val) => { fbPageSize.value = val; fbPage.value = 1; fetchFbTasks() }

const stopFbTask = async (row) => {
    if (!isFastbotActive(row.status) || row.cancel_requested || fbStopping.value.includes(row.id)) return
    try {
        await ElMessageBox.confirm(
            `确定中止「${row.package_name}」在 ${row._resolved_device} 上的智能探索任务？将尽量保留已采集的数据。`,
            '中止探索任务',
            { type: 'warning', confirmButtonText: '确认中止', cancelButtonText: '取消' }
        )
    } catch {
        return
    }
    fbStopping.value = [...fbStopping.value, row.id]
    try {
        const { data } = await api.stopFastbotTask(row.id)
        if (data?.status === 'ABORTED') {
            ElMessage.success('任务已中止并释放设备')
        } else {
            row.cancel_requested = true
            ElMessage.success('已发送中止指令，正在回收设备')
        }
        await fetchFbTasks({ quiet: true })
    } catch (err) {
        ElMessage.error(err.response?.data?.detail || err.message || '中止失败，请重试')
    } finally {
        fbStopping.value = fbStopping.value.filter(id => id !== row.id)
    }
}

const handleFbDelete = async (row) => {
    try {
        await ElMessageBox.confirm(`确定删除探索报告「${row.package_name}」(#${row.id})？相关回放与性能数据也将被删除。`, '警告', {
            type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消',
        })
        await api.deleteFastbotTask(row.id)
        ElMessage.success('已删除')
        await fetchFbTasks({ clampEmptyPage: true })
    } catch (err) {
        if (!isUserCancelError(err)) {
            ElMessage.error(err.response?.data?.detail || err.message || '删除失败')
        }
    }
}

const handleFbBatchDelete = async () => {
    const ids = selectedFbRows.value.map(item => item.id)
    await runBatchDelete({
        rows: selectedFbRows.value,
        deletingRef: fbBatchDeleting,
        confirmMessage: `确定批量删除已选的 ${ids.length} 条智能探索报告？相关回放与性能数据也将被删除。`,
        requestFn: () => api.batchDeleteFastbotTasks(ids),
        refreshFn: () => fetchFbTasks({ clampEmptyPage: true }),
        label: '探索报告',
    })
}

// ========== 冷热启动报告 ==========
const startupLoading = ref(false)
const startupTasks = ref([])
const startupSearch = ref('')
const startupStatus = ref('all')
const startupPage = ref(1)
const startupPageSize = ref(20)
const startupTotal = ref(0)
const startupTableRef = ref(null)
const selectedStartupRows = ref([])
const startupBatchDeleting = ref(false)
const startupStopping = ref([])

const fetchStartupTasks = async ({ quiet = false, clampEmptyPage = false } = {}) => {
    if (!quiet) startupLoading.value = true
    reportErrors.value.startup = ''
    try {
        const params = {
            skip: (startupPage.value - 1) * startupPageSize.value,
            limit: startupPageSize.value,
        }
        if (startupSearch.value) params.keyword = startupSearch.value
        if (startupStatus.value !== 'all') params.status = startupStatus.value.toUpperCase()
        const res = await api.getStartupTasks(params, quiet ? pollRequestConfig() : undefined)
        const items = res.data.items || []
        startupTotal.value = res.data.total || 0
        if (clampEmptyPage && items.length === 0 && startupPage.value > 1) {
            startupPage.value -= 1
            return fetchStartupTasks({ quiet, clampEmptyPage: false })
        }
        const prevSelectedKeys = quiet ? new Set((selectedStartupRows.value || []).map(item => item.id)) : null
        startupTasks.value = items
        if (quiet) {
            await restoreSelection(
                startupTableRef,
                selectedStartupRows,
                'id',
                startupTasksWithDevice.value,
                row => !isStartupActive(row),
                prevSelectedKeys,
            )
        } else {
            selectedStartupRows.value = []
            startupTableRef.value?.clearSelection?.()
        }
    } catch (err) {
        if (!quiet) {
            reportErrors.value.startup = '加载报告失败，请重试'
            console.error('获取冷热启动任务失败', err)
        }
    } finally {
        startupLoading.value = false
    }
}

const handleStartupSearch = () => { startupPage.value = 1; fetchStartupTasks() }
const resetStartupFilters = () => { startupSearch.value = ''; startupStatus.value = 'all'; handleStartupSearch() }
const handleStartupPageChange = (val) => { startupPage.value = val; fetchStartupTasks() }
const handleStartupSizeChange = (val) => { startupPageSize.value = val; startupPage.value = 1; fetchStartupTasks() }

const getStartupSlowCount = (task) => Number(task.summary?.slow_count || 0)
const getStartupModes = (task) => {
    const modes = task.summary?.startup_config?.startup_modes || []
    if (!Array.isArray(modes) || modes.length === 0) return '-'
    return modes.map(startupModeLabel).join(' / ')
}
const getStartupIterations = (task) => task.summary?.startup_config?.iterations || task.duration || '-'
const splitStartupPercentile = (task, mode) => {
    const text = startupPercentileText(task, mode, startupThresholdMetric(task))
    const [value, note] = text.split(' · ')
    return { value, note: note || '' }
}

const stopStartupTask = async task => {
    if (!isStartupActive(task) || task.cancel_requested || startupStopping.value.includes(task.id)) return
    startupStopping.value = [...startupStopping.value, task.id]
    try {
        const res = await api.stopStartupTask(task.id)
        Object.assign(task, res.data || {}, { cancel_requested: true })
        await fetchStartupTasks({ quiet: true })
    } catch (err) { ElMessage.error(err.response?.data?.detail || err.message || '取消失败，请重试') }
    finally { startupStopping.value = startupStopping.value.filter(id => id !== task.id) }
}

const handleStartupDelete = async (row) => {
    try {
        await ElMessageBox.confirm(`确定删除冷热启动报告「${row.package_name}」(#${row.id})？相关 Trace 与采样文件也将被删除。`, '警告', {
            type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消',
        })
        await api.deleteFastbotTask(row.id)
        ElMessage.success('已删除')
        await fetchStartupTasks({ clampEmptyPage: true })
    } catch (err) {
        if (!isUserCancelError(err)) {
            ElMessage.error(err.response?.data?.detail || err.message || '删除失败')
        }
    }
}

const handleStartupBatchDelete = async () => {
    const ids = selectedStartupRows.value.map(item => item.id)
    await runBatchDelete({
        rows: selectedStartupRows.value,
        deletingRef: startupBatchDeleting,
        confirmMessage: `确定批量删除已选的 ${ids.length} 条冷热启动报告？相关 Trace 与采样文件也将被删除。`,
        requestFn: () => api.batchDeleteFastbotTasks(ids),
        refreshFn: () => fetchStartupTasks({ clampEmptyPage: true }),
        label: '启动报告',
    })
}

// ========== 兼容性报告 ==========
const compatibilityLoading = ref(false)
const compatibilityRuns = ref([])
const compatibilitySearch = ref('')
const compatibilityStatus = ref('all')
const compatibilityPage = ref(1)
const compatibilityPageSize = ref(20)
const compatibilityTotal = ref(0)
const compatibilityTableRef = ref(null)
const selectedCompatibilityRows = ref([])
const compatibilityBatchDeleting = ref(false)
const compatibilityStopping = ref([])

const isCompatibilityRunning = (status) => ['PENDING', 'RUNNING'].includes(String(status || '').toUpperCase())

const fetchCompatibilityRuns = async ({ quiet = false, clampEmptyPage = false } = {}) => {
    if (!quiet) compatibilityLoading.value = true
    reportErrors.value.compatibility = ''
    try {
        const params = {
            skip: (compatibilityPage.value - 1) * compatibilityPageSize.value,
            limit: compatibilityPageSize.value,
        }
        if (compatibilitySearch.value) params.keyword = compatibilitySearch.value
        if (compatibilityStatus.value !== 'all') params.status = compatibilityStatus.value
        const { data } = await api.getCompatibilityRuns(params, quiet ? pollRequestConfig() : undefined)
        const items = data.items || []
        compatibilityTotal.value = data.total || 0
        if (clampEmptyPage && items.length === 0 && compatibilityPage.value > 1) {
            compatibilityPage.value -= 1
            return fetchCompatibilityRuns({ quiet, clampEmptyPage: false })
        }
        const prevSelectedKeys = quiet ? new Set((selectedCompatibilityRows.value || []).map(item => item.id)) : null
        compatibilityRuns.value = items
        if (quiet) {
            await restoreSelection(
                compatibilityTableRef,
                selectedCompatibilityRows,
                'id',
                items,
                row => !isCompatibilityRunning(row.status),
                prevSelectedKeys,
            )
        } else {
            selectedCompatibilityRows.value = []
            compatibilityTableRef.value?.clearSelection?.()
        }
    } catch (err) {
        if (!quiet) {
            reportErrors.value.compatibility = '加载报告失败，请重试'
            console.error('获取兼容性报告失败', err)
        }
    } finally {
        compatibilityLoading.value = false
    }
}

const handleCompatibilitySearch = () => { compatibilityPage.value = 1; fetchCompatibilityRuns() }
const resetCompatibilityFilters = () => { compatibilitySearch.value = ''; compatibilityStatus.value = 'all'; handleCompatibilitySearch() }
const handleCompatibilityPageChange = (val) => { compatibilityPage.value = val; fetchCompatibilityRuns() }
const handleCompatibilitySizeChange = (val) => { compatibilityPageSize.value = val; compatibilityPage.value = 1; fetchCompatibilityRuns() }

const stopCompatibilityRun = async (row) => {
    if (!isCompatibilityRunning(row.status) || compatibilityStopping.value.includes(row.id)) return
    try {
        await ElMessageBox.confirm(`确定取消兼容性任务「${row.name}」？`, '取消兼容性任务', {
            type: 'warning',
            confirmButtonText: '确认取消',
            cancelButtonText: '继续运行',
        })
    } catch {
        return
    }
    compatibilityStopping.value = [...compatibilityStopping.value, row.id]
    try {
        await api.cancelCompatibilityRun(row.id)
        ElMessage.success('已发送取消指令')
        await fetchCompatibilityRuns({ quiet: true })
    } catch (err) {
        ElMessage.error(err.response?.data?.detail || err.message || '取消失败')
    } finally {
        compatibilityStopping.value = compatibilityStopping.value.filter(id => id !== row.id)
    }
}

const handleCompatibilityDelete = async (row) => {
    try {
        await ElMessageBox.confirm(
            `确定删除兼容性报告「${row.name}」？相关截图、XML 和差异图文件也将被删除。`,
            '警告',
            { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' }
        )
        await api.deleteCompatibilityRun(row.id)
        ElMessage.success('已删除')
        await fetchCompatibilityRuns({ clampEmptyPage: true })
    } catch (err) {
        if (!isUserCancelError(err)) {
            ElMessage.error(err.response?.data?.detail || err.message || '删除失败')
        }
    }
}

const handleCompatibilityBatchDelete = async () => {
    const ids = selectedCompatibilityRows.value.map(item => item.id)
    await runBatchDelete({
        rows: selectedCompatibilityRows.value,
        deletingRef: compatibilityBatchDeleting,
        confirmMessage: `确定批量删除已选的 ${ids.length} 条兼容性报告？相关截图、XML 和差异图文件也将被删除。`,
        requestFn: () => api.batchDeleteCompatibilityRuns(ids),
        refreshFn: () => fetchCompatibilityRuns({ clampEmptyPage: true }),
        label: '兼容性报告',
    })
}

const resolveDeviceForRow = (item) => formatDeviceName(item.device_serial, item.device_info)
const fbTasksWithDevice = computed(() => (
    fbTasks.value.map(item => ({ ...item, _resolved_device: resolveDeviceForRow(item) }))
))
const startupTasksWithDevice = computed(() => (
    startupTasks.value.map(item => ({ ...item, _resolved_device: resolveDeviceForRow(item) }))
))

const handleFbView = (taskId) => { router.push(`/special/fastbot/report/${taskId}`) }
const handleCompatibilityView = (runId) => { router.push(`/execution/reports/compatibility/${runId}`) }

const getCompatibilityMode = run => (run?.mode === 'clean' ? '干净对比' : '升级兼容')
const getCompatibilitySource = run => run.page_set?.name || run.page_set_name || '-'
const getCompatibilityPackage = run => run.package_name || '-'
const getCompatibilityPageCount = run => run.page_set?.pages?.length || run.total_pages || 0
const getCompatibilityDuration = run => formatSpanDuration(run.started_at || run.created_at, run.finished_at, isCompatibilityRunning(run.status))
const getFbDuration = (task) => formatSpanDuration(task.started_at, task.finished_at, isFastbotActive(task.status))

const hasRunningUiExecutions = computed(() => executions.value.some(item => isExecutionRunning(item.status)))
const hasRunningFbTasks = computed(() => fbTasks.value.some(item => isFastbotActive(item.status)))
const hasRunningStartupTasks = computed(() => startupTasks.value.some(item => isStartupActive(item)))
const hasRunningCompatibilityRuns = computed(() => compatibilityRuns.value.some(item => isCompatibilityRunning(item.status)))

// ========== Tab 切换与按需轮询 ==========
let pageActive = false
let skipNextActivated = false

const handleTabChange = (tab) => {
    if (tab === 'api') return
    if (!devicesLoaded.value) fetchDevices()
    if (tab === 'fastbot') {
        fetchFbTasks()
        return
    }
    if (tab === 'startup') {
        fetchStartupTasks()
        return
    }
    if (tab === 'compatibility') {
        fetchCompatibilityRuns()
        return
    }
    fetchData()
}

const handleReportTabChange = tab => {
    const next = resolveTab(tab)
    if (activeTab.value !== next) activeTab.value = next
    syncReportTabQuery(next)
    handleTabChange(next)
}

const pollReportLists = async () => {
    if (activeTab.value === 'ui' && hasRunningUiExecutions.value) await fetchData({ quiet: true })
    if (activeTab.value === 'fastbot' && hasRunningFbTasks.value) await fetchFbTasks({ quiet: true })
    if (activeTab.value === 'startup' && hasRunningStartupTasks.value) await fetchStartupTasks({ quiet: true })
    if (activeTab.value === 'compatibility' && hasRunningCompatibilityRuns.value) await fetchCompatibilityRuns({ quiet: true })
}

// 报告中心 15s 轮询：在途不重叠 + 页面隐藏即暂停（utils/polling.js 统一门闩）
const REPORT_POLL_INTERVAL_MS = 15000
const reportPollLoop = createPollingLoop({
    intervalMs: REPORT_POLL_INTERVAL_MS,
    tick: pollReportLists,
})

const startFbPolling = () => { reportPollLoop.start() }
const stopFbPolling = () => { reportPollLoop.stop() }

const activatePage = () => {
    if (pageActive) return
    pageActive = true
    startFbPolling()
}

const deactivatePage = () => {
    if (!pageActive) return
    pageActive = false
    stopFbPolling()
}

const refreshCurrentTab = () => {
    if (activeTab.value === 'api') return
    fetchDevices()
    handleTabChange(activeTab.value)
}

watch(
    () => route.query.tab,
    (tab) => {
        const next = resolveTab(tab)
        activeTab.value = next
        if (!pageActive) return
        if (next === 'ui' && executions.value.length === 0) fetchData()
        if (next === 'fastbot' && fbTasks.value.length === 0) fetchFbTasks()
        if (next === 'startup' && startupTasks.value.length === 0) fetchStartupTasks()
        if (next === 'compatibility' && compatibilityRuns.value.length === 0) fetchCompatibilityRuns()
    }
)

onMounted(() => {
    skipNextActivated = true
    refreshCurrentTab()
    activatePage()
})

onActivated(() => {
    activatePage()
    if (skipNextActivated) {
        skipNextActivated = false
        return
    }
    refreshCurrentTab()
})

onDeactivated(() => {
    deactivatePage()
})

onUnmounted(() => {
    deactivatePage()
})
</script>

<template>
    <div v-if="isMobileMode" class="mobile-report-page">
        <div class="mobile-report-toolbar">
            <el-input
                v-model="searchQuery"
                placeholder="搜索场景..."
                :prefix-icon="Search"
                clearable
                class="mobile-search-input"
                @keyup.enter="handleSearch"
                @clear="handleSearch"
            />
            <el-button :icon="Refresh" aria-label="刷新报告" circle @click="fetchData()" />
        </div>

        <el-alert v-if="reportErrors.ui" :title="reportErrors.ui" type="error" :closable="false"><el-button link @click="handleTabChange('ui')">重新加载</el-button></el-alert>
        <el-radio-group v-model="filterStatus" class="mobile-status-filter" @change="handleSearch">
            <el-radio-button value="all">全部</el-radio-button>
            <el-radio-button value="pass">成功</el-radio-button>
            <el-radio-button value="warning">告警</el-radio-button>
            <el-radio-button value="fail">失败</el-radio-button>
        </el-radio-group>

        <div class="mobile-report-list" v-loading="loading">
            <article
                v-for="group in executions"
                :key="group.batch_id"
                class="mobile-report-card"
            >
                <header class="mobile-report-card-header">
                    <div class="mobile-report-title">
                        <button type="button" class="ad-name-button" @click="handleBatchView(group)">{{ group.scenario_name || group.batch_name }}</button>
                        <span>{{ formatDate(group.start_time) }} · {{ group.executions.length }} 台设备 · {{ runSourceLabel(group.executions[0] || group) }}</span>
                    </div>
                    <el-tag :type="runStatusTagType(group.status)" size="small" effect="plain">
                        {{ runStatusLabel(group.status) }}
                    </el-tag>
                </header>

                <div class="mobile-report-executions">
                    <div
                        v-for="item in group.executions"
                        :key="item.id"
                        class="mobile-report-execution"
                    >
                        <div class="mobile-report-execution-main" @click="handleView(item.id)">
                            <strong>{{ formatDeviceName(item.device_serial, item.device_info) }}</strong>
                            <span>{{ getDuration(item.duration) }} · {{ item.executor_name || group.executor_name || '-' }}</span>
                        </div>
                        <div class="mobile-report-execution-actions">
                            <el-tag size="small" :type="runStatusTagType(item.status)" effect="plain">
                                {{ runStatusLabel(item.status) }}
                            </el-tag>
                            <el-button
                                v-if="isExecutionRunning(item.status)"
                                type="danger"
                                link
                                :icon="CircleClose"
                                :loading="stoppingDeviceSerial === item.device_serial"
                                @click="handleStopExecutionFromReport(item)"
                            >
                                停止
                            </el-button>
                            <el-button v-else type="primary" link @click="handleView(item.id)">查看</el-button>
                        </div>
                    </div>
                </div>
            </article>
            <el-empty v-if="!loading && executions.length === 0" description="暂无测试记录" :image-size="90" />
        </div>

        <div class="mobile-pagination" v-if="totalRecords > 0">
            <el-pagination
                v-model:current-page="currentPage"
                :page-size="pageSize"
                :background="true"
                layout="prev, pager, next"
                :total="totalRecords"
                @current-change="handleCurrentChange"
            />
        </div>
    </div>

    <div v-else class="report-container ad-page">
        <PageHeader title="报告中心" />
        <div class="content-wrapper">
            <el-alert v-if="reportErrors[activeTab]" :title="reportErrors[activeTab]" type="error" :closable="false" class="report-load-error"><el-button link @click="handleTabChange(activeTab)">重新加载</el-button></el-alert>
            <!-- 顶层 Tab 切换 -->
            <el-tabs v-model="activeTab" class="report-tabs" @tab-change="handleReportTabChange">
                <el-tab-pane label="UI 场景报告" name="ui">
                    <div class="report-toolbar">
                        <div class="left-filters">
                            <el-input
                                v-model="searchQuery"
                                placeholder="搜索场景或设备..."
                                :prefix-icon="Search"
                                clearable
                                class="search-input"
                                @keyup.enter="handleSearch"
                                @clear="handleSearch"
                            />
                            <el-radio-group v-model="filterStatus" @change="handleSearch">
                                <el-radio-button value="all">全部</el-radio-button>
                                <el-radio-button value="pass">成功</el-radio-button>
                                <el-radio-button value="warning">告警</el-radio-button>
                                <el-radio-button value="fail">失败</el-radio-button>
                                <el-radio-button value="running">运行中</el-radio-button>
                            </el-radio-group>
                        </div>
                        <div class="right-actions">
                            <el-button
                                v-if="selectedBatchRows.length > 0"
                                type="danger"
                                plain
                                :icon="Delete"
                                :loading="batchDeleting"
                                @click="handleBatchDeleteSelected"
                            >
                                批量删除 ({{ selectedBatchRows.length }})
                            </el-button>
                            <el-button type="primary" plain :icon="TrendCharts" @click="showFlakyDrawer = true">
                                稳定性分析
                            </el-button>
                            <el-button :icon="Refresh" aria-label="刷新报告" circle @click="fetchData()" />
                        </div>
                    </div>

                    <div class="report-table-wrap" v-loading="loading">
                        <el-table
                            ref="uiReportTableRef"
                            :data="executions"
                            height="100%"
                            class="report-table-unified"
                            row-key="batch_id"
                            @selection-change="val => { selectedBatchRows = val }"
                        >
                            <el-table-column type="selection" width="44" :selectable="row => !isExecutionRunning(row.status)" />
                            <el-table-column label="运行批次 / 场景" min-width="220">
                                <template #default="{ row }">
                                    <div class="batch-name-cell">
                                        <button type="button" class="ad-name-button" @click="handleBatchView(row)">{{ row.scenario_name || row.batch_name }}</button>
                                        <span class="ad-metadata">{{ row.executions.length }} 台设备 · {{ runSourceLabel(row.executions[0] || row) }}</span>
                                    </div>
                                </template>
                            </el-table-column>

                            <el-table-column label="汇总状态" width="100" align="center">
                                <template #default="{ row }">
                                    <el-tag :type="runStatusTagType(row.status)" size="small" effect="plain">
                                        {{ runStatusLabel(row.status) }}
                                    </el-tag>
                                </template>
                            </el-table-column>

                            <el-table-column label="开始时间" width="140" align="center">
                                <template #default="{ row }">
                                    <span class="muted-text report-num" :title="formatFullDate(row.start_time)">{{ formatDate(row.start_time) }}</span>
                                </template>
                            </el-table-column>

                            <el-table-column label="最大耗时" width="96" align="center">
                                <template #default="{ row }">
                                    <span class="muted-text report-num">{{ getDuration(row.duration) }}</span>
                                </template>
                            </el-table-column>

                            <el-table-column label="触发人" width="110" align="center" show-overflow-tooltip>
                                <template #default="{ row }">
                                    <span class="muted-text">{{ row.executor_name || '-' }}</span>
                                </template>
                            </el-table-column>

                            <el-table-column label="操作" width="118" align="center" fixed="right">
                                <template #default="{ row }">
                                    <div class="report-row-actions">
                                        <el-button
                                            v-if="row.executions.length === 1 && isExecutionRunning(row.executions[0].status)"
                                            link
                                            type="danger"
                                            :loading="stoppingDeviceSerial === row.executions[0].device_serial"
                                            @click="handleStopExecutionFromReport(row.executions[0])"
                                        >
                                            停止
                                        </el-button>
                                        <el-tooltip v-else :content="row.executions.length > 1 ? '查看设备明细' : '查看报告'" placement="top">
                                            <el-button :icon="View" link type="primary" @click="handleBatchView(row)" />
                                        </el-tooltip>
                                        <el-dropdown trigger="click" @command="command => handleBatchCommand(command, row)">
                                            <el-button :icon="MoreFilled" link aria-label="更多报告操作" />
                                            <template #dropdown><el-dropdown-menu>
                                                <el-dropdown-item v-if="row.executions.length === 1" command="download">下载报告</el-dropdown-item>
                                                <el-dropdown-item v-else command="detail">查看设备明细</el-dropdown-item>
                                                <el-dropdown-item command="delete" :disabled="isExecutionRunning(row.status)">
                                                    {{ row.executions.length > 1 ? '删除批次' : '删除报告' }}
                                                </el-dropdown-item>
                                            </el-dropdown-menu></template>
                                        </el-dropdown>
                                    </div>
                                </template>
                            </el-table-column>

                            <template #empty>
                                <el-empty :description="searchQuery || filterStatus !== 'all' ? '未找到匹配的 UI 报告' : '暂无测试记录'" :image-size="80">
                                    <el-button v-if="searchQuery || filterStatus !== 'all'" link type="primary" @click="resetUiFilters">重置筛选</el-button>
                                </el-empty>
                            </template>
                        </el-table>
                    </div>

                    <div class="report-pagination-footer" v-if="totalRecords > 0">
                        <el-pagination
                            v-model:current-page="currentPage"
                            v-model:page-size="pageSize"
                            :page-sizes="[10, 20, 50, 100]"
                            :background="true"
                            layout="total, sizes, prev, pager, next, jumper"
                            :total="totalRecords"
                            @size-change="handleSizeChange"
                            @current-change="handleCurrentChange"
                        />
                    </div>
                </el-tab-pane>

                <el-tab-pane label="接口自动化" name="api">
                    <ApiRunList v-if="activeTab === 'api'" />
                </el-tab-pane>

                <el-tab-pane label="智能探索报告" name="fastbot">
                    <div class="report-toolbar">
                        <div class="left-filters">
                            <el-input
                                v-model="fbSearch"
                                placeholder="搜索包名或设备..."
                                :prefix-icon="Search"
                                clearable
                                class="search-input"
                                @keyup.enter="handleFbSearch"
                                @clear="handleFbSearch"
                            />
                            <el-radio-group v-model="fbStatus" @change="handleFbSearch">
                                <el-radio-button value="all">全部</el-radio-button>
                                <el-radio-button value="completed">已完成</el-radio-button>
                                <el-radio-button value="failed">失败</el-radio-button>
                                <el-radio-button value="aborted">已终止</el-radio-button>
                                <el-radio-button value="running">运行中</el-radio-button>
                            </el-radio-group>
                        </div>
                        <div class="right-actions">
                            <el-button
                                v-if="selectedFbRows.length > 0"
                                type="danger"
                                plain
                                :icon="Delete"
                                :loading="fbBatchDeleting"
                                @click="handleFbBatchDelete"
                            >
                                批量删除 ({{ selectedFbRows.length }})
                            </el-button>
                            <el-button :icon="Refresh" aria-label="刷新报告" circle @click="fetchFbTasks()" />
                        </div>
                    </div>

                    <div class="report-table-wrap" v-loading="fbLoading">
                        <el-table
                            ref="fbTableRef"
                            :data="fbTasksWithDevice"
                            height="100%"
                            class="report-table-unified"
                            row-key="id"
                            @selection-change="val => { selectedFbRows = val }"
                        >
                            <el-table-column type="selection" width="44" :selectable="row => !isFastbotActive(row.status)" />
                            <el-table-column label="目标包名" min-width="220">
                                <template #default="{ row }">
                                    <div class="name-with-tag">
                                        <button
                                            type="button"
                                            class="ad-name-button pkg-name"
                                            :disabled="!canViewFbReport(row)"
                                            :title="row.package_name"
                                            @click="handleFbView(row.id)"
                                        >
                                            {{ row.package_name }}
                                        </button>
                                        <el-tag v-if="row.session_type === 'fluency_manual'" size="small" type="info" effect="plain">流畅度</el-tag>
                                    </div>
                                </template>
                            </el-table-column>
                            <el-table-column label="运行设备" min-width="150" show-overflow-tooltip>
                                <template #default="{ row }">{{ row._resolved_device }}</template>
                            </el-table-column>
                            <el-table-column label="开始时间" width="140" align="center">
                                <template #default="{ row }">
                                    <span class="muted-text report-num" :title="formatFullDate(row.started_at || row.created_at)">{{ formatDate(row.started_at || row.created_at) }}</span>
                                </template>
                            </el-table-column>
                            <el-table-column label="耗时" width="90" align="center">
                                <template #default="{ row }">
                                    <span class="muted-text report-num">{{ getFbDuration(row) }}</span>
                                </template>
                            </el-table-column>
                            <el-table-column label="状态" width="96" align="center">
                                <template #default="{ row }">
                                    <el-tag :type="runStatusTagType(row.status)" size="small" effect="plain">
                                        {{ row.cancel_requested && isFastbotActive(row.status) ? '中止中' : runStatusLabel(row.status) }}
                                    </el-tag>
                                </template>
                            </el-table-column>
                            <el-table-column label="崩溃" width="70" align="center">
                                <template #default="{ row }">
                                    <span class="report-num" :class="{ 'text-danger': row.total_crashes > 0 }">{{ row.total_crashes }}</span>
                                </template>
                            </el-table-column>
                            <el-table-column label="ANR" width="70" align="center">
                                <template #default="{ row }">
                                    <span class="report-num" :class="{ 'text-warning': row.total_anrs > 0 }">{{ row.total_anrs }}</span>
                                </template>
                            </el-table-column>
                            <el-table-column label="信息" width="64" align="center"><template #default="{ row }">
                                <el-popover trigger="click" width="300" placement="left">
                                    <template #reference><el-button link aria-label="报告完整信息">详情</el-button></template>
                                    <dl class="report-metadata">
                                        <dt>报告 ID</dt><dd>{{ row.id }}</dd>
                                        <dt>采集类型</dt><dd>{{ row.session_type === 'fluency_manual' ? '流畅度录制' : '智能探索' }}</dd>
                                        <dt>执行人</dt><dd>{{ row.executor_name || '—' }}</dd>
                                        <dt>完整时间</dt><dd>{{ formatFullDate(row.started_at || row.created_at) }}</dd>
                                    </dl>
                                </el-popover>
                            </template></el-table-column>
                            <el-table-column label="操作" width="118" align="center" fixed="right">
                                <template #default="{ row }">
                                    <div class="report-row-actions">
                                        <el-tooltip v-if="canViewFbReport(row)" content="查看报告" placement="top">
                                            <el-button :icon="View" link type="primary" @click="handleFbView(row.id)" />
                                        </el-tooltip>
                                        <el-button
                                            v-if="isFastbotActive(row.status)"
                                            link
                                            type="danger"
                                            :loading="fbStopping.includes(row.id)"
                                            :disabled="row.cancel_requested"
                                            @click="stopFbTask(row)"
                                        >
                                            中止
                                        </el-button>
                                        <el-dropdown trigger="click" @command="command => { if (command === 'delete') handleFbDelete(row) }">
                                            <el-button :icon="MoreFilled" link aria-label="更多报告操作" />
                                            <template #dropdown><el-dropdown-menu><el-dropdown-item command="delete" :disabled="isFastbotActive(row.status)">删除报告</el-dropdown-item></el-dropdown-menu></template>
                                        </el-dropdown>
                                    </div>
                                </template>
                            </el-table-column>

                            <template #empty>
                                <el-empty :description="fbSearch || fbStatus !== 'all' ? '未找到匹配的探索报告' : '暂无智能探索记录'" :image-size="80">
                                    <el-button v-if="fbSearch || fbStatus !== 'all'" link type="primary" @click="resetFbFilters">重置筛选</el-button>
                                </el-empty>
                            </template>
                        </el-table>
                    </div>

                    <div class="report-pagination-footer" v-if="fbTotal > 0">
                        <el-pagination
                            v-model:current-page="fbPage"
                            v-model:page-size="fbPageSize"
                            :page-sizes="[10, 20, 50, 100]"
                            :background="true"
                            layout="total, sizes, prev, pager, next, jumper"
                            :total="fbTotal"
                            @size-change="handleFbSizeChange"
                            @current-change="handleFbPageChange"
                        />
                    </div>
                </el-tab-pane>

                <el-tab-pane label="冷热启动报告" name="startup">
                    <div class="report-toolbar">
                        <div class="left-filters">
                            <el-input
                                v-model="startupSearch"
                                placeholder="搜索包名或设备..."
                                :prefix-icon="Search"
                                clearable
                                class="search-input"
                                @keyup.enter="handleStartupSearch"
                                @clear="handleStartupSearch"
                            />
                            <el-radio-group v-model="startupStatus" @change="handleStartupSearch">
                                <el-radio-button value="all">全部</el-radio-button>
                                <el-radio-button value="completed">已完成</el-radio-button>
                                <el-radio-button value="failed">失败</el-radio-button>
                                <el-radio-button value="aborted">已终止</el-radio-button>
                                <el-radio-button value="running">运行中</el-radio-button>
                            </el-radio-group>
                        </div>
                        <div class="right-actions">
                            <el-button
                                v-if="selectedStartupRows.length > 0"
                                type="danger"
                                plain
                                :icon="Delete"
                                :loading="startupBatchDeleting"
                                @click="handleStartupBatchDelete"
                            >
                                批量删除 ({{ selectedStartupRows.length }})
                            </el-button>
                            <el-button :icon="Refresh" aria-label="刷新报告" circle @click="fetchStartupTasks()" />
                        </div>
                    </div>

                    <div class="report-table-wrap" v-loading="startupLoading">
                        <el-table
                            ref="startupTableRef"
                            :data="startupTasksWithDevice"
                            height="100%"
                            class="report-table-unified"
                            row-key="id"
                            @selection-change="val => { selectedStartupRows = val }"
                        >
                            <el-table-column type="selection" width="44" :selectable="row => !isStartupActive(row)" />
                            <el-table-column label="目标包名" min-width="170">
                                <template #default="{ row }">
                                    <button type="button" class="ad-name-button pkg-name" :disabled="!startupCanViewReport(row)" :title="row.package_name" @click="handleFbView(row.id)">{{ row.package_name }}</button>
                                    <div class="startup-meta">{{ startupPlatformLabel(row.platform || row.summary?.platform) }} · {{ startupExecutorLabel(row) }}</div>
                                </template>
                            </el-table-column>
                            <el-table-column label="运行设备" min-width="120" show-overflow-tooltip>
                                <template #default="{ row }">{{ row._resolved_device }}</template>
                            </el-table-column>
                            <el-table-column label="冷启动 P90" min-width="120" align="center">
                                <template #default="{ row }">
                                    <div class="startup-metric-line">
                                        <span class="report-num startup-num">{{ splitStartupPercentile(row, 'cold').value }}</span>
                                        <span v-if="splitStartupPercentile(row, 'cold').note" class="startup-sample-warn">{{ splitStartupPercentile(row, 'cold').note }}</span>
                                    </div>
                                    <div class="startup-meta startup-ellipsis" :title="startupMetricLabel(startupThresholdMetric(row), row.platform || row.summary?.platform)">{{ startupMetricLabel(startupThresholdMetric(row), row.platform || row.summary?.platform) }}</div>
                                </template>
                            </el-table-column>
                            <el-table-column label="后台恢复 P90" min-width="112" align="center">
                                <template #default="{ row }">
                                    <div class="report-num startup-num">{{ splitStartupPercentile(row, 'hot').value }}</div>
                                    <div v-if="splitStartupPercentile(row, 'hot').note" class="startup-sample-warn">{{ splitStartupPercentile(row, 'hot').note }}</div>
                                </template>
                            </el-table-column>
                            <el-table-column label="进度 / 有效" width="124" align="center">
                                <template #default="{ row }">
                                    <div class="report-num startup-num">{{ startupProgressText(row) }}</div>
                                    <div class="startup-meta">有效 {{ startupCounts(row).valid ?? '未校验' }} · 无效 {{ startupCounts(row).invalid ?? '未校验' }}</div>
                                </template>
                            </el-table-column>
                            <el-table-column label="超阈值" width="72" align="center">
                                <template #default="{ row }">
                                    <span class="report-num startup-num" :class="{ 'text-danger': getStartupSlowCount(row) > 0 }">{{ getStartupSlowCount(row) }}</span>
                                </template>
                            </el-table-column>
                            <el-table-column label="开始时间" width="136" align="center">
                                <template #default="{ row }">
                                    <span class="muted-text report-num" :title="formatFullDate(row.started_at || row.created_at)">{{ formatDate(row.started_at || row.created_at) }}</span>
                                </template>
                            </el-table-column>
                            <el-table-column label="状态" width="88" align="center">
                                <template #default="{ row }">
                                    <el-tag :type="runStatusTagType(row.status)" size="small" effect="plain">{{ row.cancel_requested && isStartupActive(row) ? '取消中' : runStatusLabel(row.status) }}</el-tag>
                                </template>
                            </el-table-column>
                            <el-table-column label="信息" width="64" align="center"><template #default="{ row }">
                                <el-popover trigger="click" width="300" placement="left">
                                    <template #reference><el-button link aria-label="报告完整信息">详情</el-button></template>
                                    <dl class="report-metadata"><dt>报告 ID</dt><dd>{{ row.id }}</dd><dt>执行人</dt><dd>{{ row.executor_name || '—' }}</dd><dt>完整时间</dt><dd>{{ formatFullDate(row.started_at || row.created_at) }}</dd><dt>启动模式 / 次数</dt><dd>{{ getStartupModes(row) }} / {{ getStartupIterations(row) }}</dd><dt>冷 / 热阈值指标 P90</dt><dd>{{ startupPercentileText(row, 'cold', startupThresholdMetric(row)) }} / {{ startupPercentileText(row, 'hot', startupThresholdMetric(row)) }}</dd><dt>失败轮次</dt><dd>{{ startupCounts(row).failed }}</dd><dt>测量版本</dt><dd>{{ row.summary?.measurement_version || '历史版本' }}</dd></dl>
                                </el-popover>
                            </template></el-table-column>
                            <el-table-column label="操作" width="118" align="center" fixed="right">
                                <template #default="{ row }">
                                    <div class="report-row-actions">
                                        <el-tooltip v-if="startupCanViewReport(row)" :content="isStartupActive(row) ? '查看部分报告' : '查看报告'" placement="top">
                                            <el-button :icon="View" link type="primary" @click="handleFbView(row.id)" />
                                        </el-tooltip>
                                        <el-button v-if="isStartupActive(row)" link type="danger" :loading="startupStopping.includes(row.id)" :disabled="row.cancel_requested" @click="stopStartupTask(row)">取消</el-button>
                                        <el-dropdown trigger="click" @command="command => { if (command === 'delete') handleStartupDelete(row) }">
                                            <el-button :icon="MoreFilled" link aria-label="更多报告操作" />
                                            <template #dropdown><el-dropdown-menu><el-dropdown-item command="delete" :disabled="isStartupActive(row)">删除报告</el-dropdown-item></el-dropdown-menu></template>
                                        </el-dropdown>
                                    </div>
                                </template>
                            </el-table-column>

                            <template #empty>
                                <el-empty :description="startupSearch || startupStatus !== 'all' ? '未找到匹配的启动报告' : '暂无冷热启动记录'" :image-size="80">
                                    <el-button v-if="startupSearch || startupStatus !== 'all'" link type="primary" @click="resetStartupFilters">重置筛选</el-button>
                                </el-empty>
                            </template>
                        </el-table>
                    </div>

                    <div class="report-pagination-footer" v-if="startupTotal > 0">
                        <el-pagination
                            v-model:current-page="startupPage"
                            v-model:page-size="startupPageSize"
                            :page-sizes="[10, 20, 50, 100]"
                            :background="true"
                            layout="total, sizes, prev, pager, next, jumper"
                            :total="startupTotal"
                            @size-change="handleStartupSizeChange"
                            @current-change="handleStartupPageChange"
                        />
                    </div>
                </el-tab-pane>

                <el-tab-pane label="兼容性报告" name="compatibility">
                    <div class="report-toolbar">
                        <div class="left-filters">
                            <el-input
                                v-model="compatibilitySearch"
                                placeholder="搜索任务或包名..."
                                :prefix-icon="Search"
                                clearable
                                class="search-input"
                                @keyup.enter="handleCompatibilitySearch"
                                @clear="handleCompatibilitySearch"
                            />
                            <el-radio-group v-model="compatibilityStatus" @change="handleCompatibilitySearch">
                                <el-radio-button value="all">全部</el-radio-button>
                                <el-radio-button value="pass">通过</el-radio-button>
                                <el-radio-button value="warning">告警</el-radio-button>
                                <el-radio-button value="fail">失败</el-radio-button>
                                <el-radio-button value="running">运行中</el-radio-button>
                            </el-radio-group>
                        </div>
                        <div class="right-actions">
                            <el-button
                                v-if="selectedCompatibilityRows.length > 0"
                                type="danger"
                                plain
                                :icon="Delete"
                                :loading="compatibilityBatchDeleting"
                                @click="handleCompatibilityBatchDelete"
                            >
                                批量删除 ({{ selectedCompatibilityRows.length }})
                            </el-button>
                            <el-button :icon="Refresh" aria-label="刷新报告" circle @click="fetchCompatibilityRuns()" />
                        </div>
                    </div>

                    <div class="report-table-wrap" v-loading="compatibilityLoading">
                        <el-table
                            ref="compatibilityTableRef"
                            :data="compatibilityRuns"
                            height="100%"
                            class="report-table-unified"
                            row-key="id"
                            @selection-change="val => { selectedCompatibilityRows = val }"
                        >
                            <el-table-column type="selection" width="44" :selectable="row => !isCompatibilityRunning(row.status)" />
                            <el-table-column label="任务" min-width="210">
                                <template #default="{ row }">
                                    <div class="run-name name-with-tag">
                                        <button type="button" class="ad-name-button" @click="handleCompatibilityView(row.id)">{{ row.name }}</button>
                                        <el-tag v-if="row.compare_mode === 'device'" size="small" type="warning" effect="plain">机型对比</el-tag>
                                    </div>
                                    <div class="muted-text pkg-name">{{ getCompatibilityPackage(row) }}</div>
                                </template>
                            </el-table-column>
                            <el-table-column label="来源" min-width="130" show-overflow-tooltip>
                                <template #default="{ row }">{{ getCompatibilitySource(row) }}</template>
                            </el-table-column>
                            <el-table-column label="模式" width="96" align="center">
                                <template #default="{ row }">{{ getCompatibilityMode(row) }}</template>
                            </el-table-column>
                            <el-table-column label="设备/链路" width="96" align="center">
                                <template #default="{ row }"><span class="report-num">{{ row.total_cells }} / {{ getCompatibilityPageCount(row) }}</span></template>
                            </el-table-column>
                            <el-table-column label="结果" width="112" align="center">
                                <template #default="{ row }">
                                    <span class="summary-count report-num pass">{{ row.pass_count }}</span>
                                    <span class="summary-count report-num warn">{{ row.warning_count }}</span>
                                    <span class="summary-count report-num fail">{{ row.fail_count }}</span>
                                </template>
                            </el-table-column>
                            <el-table-column label="状态" width="96" align="center">
                                <template #default="{ row }">
                                    <el-tag :type="runStatusTagType(row.status)" size="small" effect="plain">
                                        {{ runStatusLabel(row.status) }}
                                    </el-tag>
                                </template>
                            </el-table-column>
                            <el-table-column label="耗时" width="90" align="center">
                                <template #default="{ row }">
                                    <span class="muted-text report-num">{{ getCompatibilityDuration(row) }}</span>
                                </template>
                            </el-table-column>
                            <el-table-column label="开始时间" width="140" align="center">
                                <template #default="{ row }">
                                    <span class="muted-text report-num" :title="formatFullDate(row.started_at || row.created_at)">{{ formatDate(row.started_at || row.created_at) }}</span>
                                </template>
                            </el-table-column>
                            <el-table-column label="信息" width="64" align="center"><template #default="{ row }">
                                <el-popover trigger="click" width="300" placement="left">
                                    <template #reference><el-button link aria-label="报告完整信息">详情</el-button></template>
                                    <dl class="report-metadata"><dt>报告 ID</dt><dd>{{ row.id }}</dd><dt>执行人</dt><dd>{{ row.executor_name || '—' }}</dd><dt>完整时间</dt><dd>{{ formatFullDate(row.started_at || row.created_at) }}</dd></dl>
                                </el-popover>
                            </template></el-table-column>
                            <el-table-column label="操作" width="118" align="center" fixed="right">
                                <template #default="{ row }">
                                    <div class="report-row-actions">
                                        <el-tooltip content="查看报告" placement="top">
                                            <el-button :icon="View" link type="primary" @click="handleCompatibilityView(row.id)" />
                                        </el-tooltip>
                                        <el-button
                                            v-if="isCompatibilityRunning(row.status)"
                                            link
                                            type="danger"
                                            :loading="compatibilityStopping.includes(row.id)"
                                            @click="stopCompatibilityRun(row)"
                                        >
                                            取消
                                        </el-button>
                                        <el-dropdown trigger="click" @command="command => { if (command === 'delete') handleCompatibilityDelete(row) }">
                                            <el-button :icon="MoreFilled" link aria-label="更多报告操作" />
                                            <template #dropdown><el-dropdown-menu><el-dropdown-item command="delete" :disabled="isCompatibilityRunning(row.status)">删除报告</el-dropdown-item></el-dropdown-menu></template>
                                        </el-dropdown>
                                    </div>
                                </template>
                            </el-table-column>

                            <template #empty>
                                <el-empty :description="compatibilitySearch || compatibilityStatus !== 'all' ? '未找到匹配的兼容性报告' : '暂无兼容性测试记录'" :image-size="80">
                                    <el-button v-if="compatibilitySearch || compatibilityStatus !== 'all'" link type="primary" @click="resetCompatibilityFilters">重置筛选</el-button>
                                </el-empty>
                            </template>
                        </el-table>
                    </div>

                    <div class="report-pagination-footer" v-if="compatibilityTotal > 0">
                        <el-pagination
                            v-model:current-page="compatibilityPage"
                            v-model:page-size="compatibilityPageSize"
                            :page-sizes="[10, 20, 50, 100]"
                            :background="true"
                            layout="total, sizes, prev, pager, next, jumper"
                            :total="compatibilityTotal"
                            @size-change="handleCompatibilitySizeChange"
                            @current-change="handleCompatibilityPageChange"
                        />
                    </div>
                </el-tab-pane>

            </el-tabs>
        </div>

        <FlakyAnalysisDrawer v-model="showFlakyDrawer" />
    </div>
    <el-drawer v-model="batchDrawerVisible" :title="selectedBatch?.batch_name || '设备执行结果'" size="min(760px, 100vw)">
        <template v-if="selectedBatch">
            <div class="batch-drawer-toolbar">
                <p class="batch-summary">{{ selectedBatch.executions.length }} 台设备 · {{ formatDate(selectedBatch.start_time) }} · {{ selectedBatch.executor_name || '—' }} · {{ runSourceLabel(selectedBatch.executions[0] || selectedBatch) }}</p>
                <el-button
                    v-if="Number(selectedBatch.scenario_id) > 0 && selectedBatchFailedExecutions.length > 0"
                    type="primary"
                    size="small"
                    :icon="VideoPlay"
                    :loading="rerunningFailed"
                    @click="handleRerunFailedDevices"
                >
                    重跑失败设备 ({{ selectedBatchFailedExecutions.length }})
                </el-button>
            </div>
            <el-table :data="selectedBatch.executions" class="ad-table report-table-unified" row-key="id">
                <el-table-column label="设备" min-width="160">
                    <template #default="{ row }"><button type="button" class="ad-name-button" @click="handleView(row.id)">{{ formatDeviceName(row.device_serial, row.device_info) }}</button></template>
                </el-table-column>
                <el-table-column label="状态" width="110" align="center"><template #default="{ row }"><el-tag :type="runStatusTagType(row.status)" size="small" effect="plain">{{ runStatusLabel(row.status) }}</el-tag></template></el-table-column>
                <el-table-column label="耗时" width="90" align="center"><template #default="{ row }"><span class="report-num">{{ getDuration(row.duration) }}</span></template></el-table-column>
                <el-table-column label="操作" width="156" align="right">
                    <template #default="{ row }"><div class="report-row-actions">
                        <el-button v-if="isExecutionRunning(row.status)" link type="danger" :loading="stoppingDeviceSerial === row.device_serial" @click="handleStopExecutionFromReport(row)">停止</el-button>
                        <el-button v-else link type="primary" @click="handleView(row.id)">查看报告</el-button>
                        <el-dropdown trigger="click" @command="command => handleExecutionCommand(command, row)">
                            <el-button link :icon="MoreFilled" aria-label="更多执行操作" />
                            <template #dropdown><el-dropdown-menu>
                                <el-dropdown-item command="download">下载报告</el-dropdown-item>
                                <el-dropdown-item command="delete" :disabled="isExecutionRunning(row.status)">删除记录</el-dropdown-item>
                            </el-dropdown-menu></template>
                        </el-dropdown>
                    </div></template>
                </el-table-column>
            </el-table>
        </template>
    </el-drawer>
</template>

<style scoped src="./reportCenter.css"></style>
<style scoped>
.startup-meta { font-size: 12px; color: var(--ad-muted); margin-top: 2px; line-height: 1.4; }
.startup-ellipsis { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.startup-metric-line { display: inline-flex; align-items: baseline; justify-content: center; gap: 4px; flex-wrap: wrap; }
.startup-num { font-weight: 500; }
.startup-sample-warn { font-size: 11px; color: var(--ad-warning); white-space: nowrap; }
.batch-summary { color: var(--ad-muted); font-size: 12px; }
.batch-drawer-toolbar { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 12px; flex-wrap: wrap; }
.batch-drawer-toolbar .batch-summary { margin: 0; }
.batch-name-cell { display: flex; align-items: center; gap: 12px; min-width: 0; }
.batch-name-cell .ad-name-button { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.batch-name-cell .ad-metadata { white-space: nowrap; }
.name-with-tag { display: inline-flex; align-items: center; gap: 6px; max-width: 100%; min-width: 0; }
.name-with-tag .ad-name-button { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.report-metadata { display: grid; grid-template-columns: 90px 1fr; gap: 8px; font-size: 12px; margin: 0; }
.report-metadata dt { color: var(--ad-muted); }
.report-metadata dd { margin: 0; overflow-wrap: anywhere; }
.report-tabs :deep(.el-tabs__header) { margin: 0 0 10px; }
.report-tabs :deep(.el-tabs__item) { height: 40px; font-size: 13px; }
.report-load-error { margin-top: 8px; }

.report-container {
    flex: 1;
    height: 0;
    display: flex;
    flex-direction: column;
    background: var(--ad-bg);
    overflow: hidden;
}

.content-wrapper {
    flex: 1;
    height: 0;
    background: var(--ad-surface);
    border-radius: var(--ad-radius);
    display: flex;
    flex-direction: column;
    margin: 0;
    padding: 0 12px 12px;
    border: 1px solid var(--ad-border);
    overflow: hidden;
}

.report-tabs {
    flex: 1;
    height: 0;
    display: flex;
    flex-direction: column;
}

.report-tabs :deep(.el-tabs__content) {
    flex: 1;
    height: 0;
    display: flex;
    flex-direction: column;
    overflow: hidden;
}

.report-tabs :deep(.el-tab-pane) {
    flex: 1;
    height: 0;
    display: flex;
    flex-direction: column;
    overflow: hidden;
}

.pkg-name {
    font-family: monospace;
    font-size: 12px;
    color: var(--ad-text);
}

.run-name {
    font-weight: 600;
    color: var(--ad-text);
}

.muted-text {
    color: var(--ad-muted);
    font-size: 12px;
}

.summary-count {
    margin: 0 4px;
    font-weight: 700;
}

@media (max-width: 1100px) {
    .content-wrapper { padding: 12px; }
}

.pass { color: var(--ad-success); }
.warn { color: var(--ad-warning); }
.fail { color: var(--ad-danger); }

.text-danger { color: var(--ad-danger); font-weight: 600; }
.text-warning { color: var(--ad-warning); font-weight: 600; }

.mobile-report-page {
    height: 100%;
    display: flex;
    flex-direction: column;
    background: var(--ad-bg);
    padding: 12px;
    box-sizing: border-box;
    overflow: hidden;
}

.mobile-report-toolbar {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 8px;
    margin-bottom: 10px;
}

.mobile-search-input { width: 100%; }

.mobile-status-filter {
    margin-bottom: 10px;
    flex-shrink: 0;
    overflow-x: auto;
    max-width: 100%;
    padding-bottom: 2px;
    white-space: nowrap;
}

.mobile-report-list {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
    display: flex;
    flex-direction: column;
    gap: 8px;
}

.mobile-report-card {
    border: 1px solid var(--ad-border);
    border-radius: var(--ad-panel-radius);
    background: var(--ad-surface);
    padding: 14px;
}

.mobile-report-card-header {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 8px;
}

.mobile-report-title {
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 4px;
}

.mobile-report-title strong {
    font-size: 15px;
    color: var(--ad-text);
    overflow: hidden;
    text-overflow: ellipsis;
    display: -webkit-box;
    -webkit-box-orient: vertical;
    -webkit-line-clamp: 2;
    line-height: 1.35;
}

.mobile-report-title span {
    font-size: 14px;
    color: var(--ad-muted);
}

.mobile-report-executions {
    margin-top: 12px;
    display: flex;
    flex-direction: column;
    gap: 8px;
}

.mobile-report-execution {
    border-radius: 6px;
    background: var(--ad-bg);
    padding: 10px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
}

.mobile-report-execution-main {
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 4px;
    cursor: pointer;
}

.mobile-report-execution-main strong {
    font-size: 14px;
    color: var(--ad-text);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
}

.mobile-report-execution-main span {
    font-size: 14px;
    color: var(--ad-muted);
}

.mobile-report-execution-actions {
    display: flex;
    align-items: center;
    gap: 6px;
    flex-shrink: 0;
}

.mobile-pagination {
    padding-top: 10px;
    display: flex;
    justify-content: center;
    flex-shrink: 0;
}

@media (max-width: 767px) {
  :deep(.el-button), :deep(.el-radio-button__inner), :deep(.el-select__wrapper) { min-height: 44px; }
  :deep(.el-input__inner), :deep(.el-textarea__inner) { font-size: 16px; }
  [class*="mobile-"] { font-size: 14px; }
  [class*="mobile-"] strong, [class*="mobile-"] span, [class*="mobile-"] small { font-size: inherit; }
}
</style>
