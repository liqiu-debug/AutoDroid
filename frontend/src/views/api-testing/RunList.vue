<script setup>
import { ref, nextTick, onMounted, onBeforeUnmount, onActivated, onDeactivated } from 'vue'
import { useRouter } from 'vue-router'
import { Search, Refresh, Delete, View, MoreFilled } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import dayjs from 'dayjs'
import api from '@/api'
import { apiError, activeStatus, statusLabel, statusType, downloadReport } from '@/utils/apiTesting'
import { pollRequestConfig } from '@/utils/polling'
import { useUserStore } from '@/stores/useUserStore'

const router = useRouter()
const user = useUserStore()
const rows = ref([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const keyword = ref('')
const status = ref('')
const loading = ref(false)
const loadError = ref('')
const downloading = ref(new Set())
const stopping = ref(new Set())
const rerunning = ref(new Set())
const tableRef = ref(null)
const selectedRows = ref([])
const batchDeleting = ref(false)
let timer
let alive = true

const formatDate = (value) => (value ? dayjs(value).format('MM-DD HH:mm:ss') : '-')
const formatFullDate = (value) => (value ? dayjs(value).format('YYYY-MM-DD HH:mm:ss') : '-')
const formatApiDuration = (ms) => {
  if (ms === null || ms === undefined || Number.isNaN(Number(ms))) return '-'
  const totalMs = Math.max(0, Number(ms))
  if (totalMs < 1000) return `${Math.round(totalMs)}ms`
  const secs = totalMs / 1000
  if (secs < 60) return `${secs.toFixed(1)}s`
  const m = Math.floor(secs / 60)
  const s = Math.round(secs % 60)
  return `${m}m ${s}s`
}

const canDeleteRun = (row) => (
  !activeStatus(row?.status)
  && row?.notification_status !== 'PENDING'
  && (user.isAdmin || user.userInfo?.id === row?.executor_id)
)
const canStopRun = (row) => (
  activeStatus(row?.status)
  && (user.isAdmin || user.userInfo?.id === row?.executor_id)
)

const restoreSelection = async (items, prevSelectedIds = null) => {
  const selectedIds = prevSelectedIds || new Set((selectedRows.value || []).map(item => item.id))
  if (selectedIds.size === 0) {
    selectedRows.value = []
    return
  }
  await nextTick()
  const table = tableRef.value
  if (!table?.clearSelection || !table?.toggleRowSelection) return
  table.clearSelection()
  const nextSelected = []
  for (const item of items) {
    if (selectedIds.has(item.id) && canDeleteRun(item)) {
      table.toggleRowSelection(item, true)
      nextSelected.push(item)
    }
  }
  selectedRows.value = nextSelected
}

async function load(quiet = false, { clampEmptyPage = false } = {}) {
  clearTimeout(timer)
  // 页面隐藏：暂停出票（不发 XHR），定时复查、可见即恢复
  if (typeof document !== 'undefined' && document.hidden) { timer = setTimeout(() => load(true), 2000); return }
  if (!quiet) loading.value = true
  loadError.value = ''
  try {
    // quiet=定时复查（真轮询）显式 8s 短超时；首次/手动加载走默认 30s
    const { data } = await api.apiTesting.get('/runs', { keyword: keyword.value, status: status.value || undefined, skip: (page.value - 1) * pageSize.value, limit: pageSize.value }, quiet ? pollRequestConfig() : undefined)
    if (!alive) return
    const items = data.items || []
    total.value = data.total || 0
    if (clampEmptyPage && items.length === 0 && page.value > 1) {
      page.value -= 1
      return load(quiet, { clampEmptyPage: false })
    }
    const prevSelectedIds = quiet ? new Set((selectedRows.value || []).map(item => item.id)) : null
    rows.value = items
    if (quiet) {
      await restoreSelection(items, prevSelectedIds)
    } else {
      selectedRows.value = []
      tableRef.value?.clearSelection?.()
    }
    if (rows.value.some(r => activeStatus(r.status) || r.notification_status === 'PENDING')) timer = setTimeout(() => load(true), 2000)
  } catch (err) {
    if (!quiet) {
      loadError.value = apiError(err)
      ElMessage.error(loadError.value)
    }
  } finally {
    loading.value = false
  }
}

function search() { page.value = 1; load() }
function resetFilters() { keyword.value = ''; status.value = ''; search() }
function handleSizeChange(val) { pageSize.value = val; page.value = 1; load() }

async function download(id) {
  if (downloading.value.has(id)) return
  downloading.value.add(id)
  try { await downloadReport(api.apiTesting, id) }
  catch (err) { ElMessage.error(apiError(err)) }
  finally { downloading.value.delete(id) }
}

async function stopRun(row) {
  if (!canStopRun(row) || stopping.value.has(row.id)) return
  try {
    await ElMessageBox.confirm('停止发送后续请求。已经发送的业务请求可能已生效，不能回滚。', '中止接口运行', {
      type: 'warning',
      confirmButtonText: '确认中止',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  stopping.value.add(row.id)
  try {
    await api.apiTesting.post(`/runs/${row.id}/cancel`)
    ElMessage.success('已请求中止')
    await load(true)
  } catch (err) {
    ElMessage.error(apiError(err))
  } finally {
    stopping.value.delete(row.id)
  }
}

async function rerun(row) {
  if (!row?.scenario_id || activeStatus(row.status) || rerunning.value.has(row.id)) return
  try {
    await ElMessageBox.confirm(
      `确定使用环境「${row.env_name || '默认环境'}」重新运行场景「${row.scenario_name}」？`,
      '重新运行接口场景',
      { type: 'info', confirmButtonText: '立即运行', cancelButtonText: '取消' }
    )
  } catch {
    return
  }
  rerunning.value.add(row.id)
  try {
    const { data } = await api.apiTesting.rerunRun(row.id)
    ElMessage.success('已提交重新运行')
    if (data?.id) {
      router.push(`/execution/reports/api/${data.id}`)
    } else {
      await load()
    }
  } catch (err) {
    ElMessage.error(apiError(err))
  } finally {
    rerunning.value.delete(row.id)
  }
}

async function remove(row) {
  try {
    await ElMessageBox.confirm(`删除「${row.scenario_name}」的这次报告？`, '删除报告', {
      type: 'warning',
      confirmButtonText: '删除',
      cancelButtonText: '取消',
    })
    await api.apiTesting.delete(`/runs/${row.id}`)
    ElMessage.success('已删除')
    await load(false, { clampEmptyPage: true })
  } catch (err) {
    if (!['cancel', 'close'].includes(err)) ElMessage.error(apiError(err))
  }
}

async function handleBatchDelete() {
  if (!selectedRows.value.length || batchDeleting.value) return
  const ids = selectedRows.value.map(item => item.id)
  try {
    await ElMessageBox.confirm(`确定批量删除已选的 ${ids.length} 条接口测试报告？`, '批量删除确认', {
      type: 'warning',
      confirmButtonText: '确认删除',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  batchDeleting.value = true
  try {
    const { data } = await api.apiTesting.batchDeleteRuns(ids)
    const deletedCount = Number(data?.deleted_count || 0)
    const skippedRunning = Number(data?.skipped_running_count || 0)
    const skippedForbidden = Number(data?.skipped_forbidden_count || 0)
    const skipNotes = []
    if (skippedRunning > 0) skipNotes.push(`跳过 ${skippedRunning} 条运行中`)
    if (skippedForbidden > 0) skipNotes.push(`跳过 ${skippedForbidden} 条无权限`)
    if (skipNotes.length > 0) {
      ElMessage.warning(`已删除 ${deletedCount} 条接口报告，${skipNotes.join('、')}`)
    } else {
      ElMessage.success(`已删除 ${deletedCount} 条接口报告`)
    }
    await load(false, { clampEmptyPage: true })
  } catch (err) {
    ElMessage.error(apiError(err))
  } finally {
    batchDeleting.value = false
  }
}

function handleCommand(command, row) {
  if (command === 'download') return download(row.id)
  if (command === 'rerun') return rerun(row)
  if (command === 'delete') return remove(row)
}

onMounted(load)
onActivated(() => { alive = true; load() })
onDeactivated(() => { alive = false; clearTimeout(timer) })
onBeforeUnmount(() => { alive = false; clearTimeout(timer) })
</script>

<template>
  <div class="api-run-list">
    <div class="report-toolbar">
      <div class="left-filters">
        <el-input
          v-model="keyword"
          placeholder="搜索场景名称..."
          :prefix-icon="Search"
          clearable
          class="search-input"
          @keyup.enter="search"
          @clear="search"
        />
        <el-radio-group v-model="status" @change="search">
          <el-radio-button value="">全部</el-radio-button>
          <el-radio-button value="PASS">通过</el-radio-button>
          <el-radio-button value="FAIL">失败</el-radio-button>
          <el-radio-button value="ABORTED">已中止</el-radio-button>
          <el-radio-button value="RUNNING">运行中</el-radio-button>
        </el-radio-group>
      </div>
      <div class="right-actions">
        <el-button
          v-if="selectedRows.length > 0"
          type="danger"
          plain
          :icon="Delete"
          :loading="batchDeleting"
          @click="handleBatchDelete"
        >
          批量删除 ({{ selectedRows.length }})
        </el-button>
        <el-button link type="primary" @click="router.push('/api-testing/scenarios')">自动化场景</el-button>
        <el-button :icon="Refresh" aria-label="刷新报告" circle @click="load()" />
      </div>
    </div>

    <el-alert v-if="loadError" :title="loadError" type="error" :closable="false" class="api-load-alert">
      <template #default><el-button link @click="load()">重新加载</el-button></template>
    </el-alert>

    <div class="report-table-wrap" v-loading="loading">
      <el-table
        ref="tableRef"
        height="100%"
        class="ad-table report-table-unified"
        row-key="id"
        :data="rows"
        @selection-change="val => { selectedRows = val }"
      >
        <el-table-column type="selection" width="44" :selectable="canDeleteRun" />
        <el-table-column label="场景" min-width="200">
          <template #default="{ row }">
            <div class="api-name-cell">
              <button type="button" class="ad-name-button" @click="router.push(`/execution/reports/api/${row.id}`)">{{ row.scenario_name }}</button>
              <el-tag v-if="row.task_id" size="small" type="info" effect="plain">定时</el-tag>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="100" align="center">
          <template #default="{ row }">
            <el-tag :type="statusType(row.status)" size="small" effect="plain">{{ statusLabel(row.status) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="环境" min-width="110" show-overflow-tooltip>
          <template #default="{ row }">{{ row.env_name || '-' }}</template>
        </el-table-column>
        <el-table-column label="执行人" width="100" align="center" show-overflow-tooltip>
          <template #default="{ row }">{{ row.executor_name || '-' }}</template>
        </el-table-column>
        <el-table-column label="耗时" width="90" align="center">
          <template #default="{ row }">
            <span class="muted-text report-num">{{ formatApiDuration(row.duration_ms) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="开始时间" width="140" align="center">
          <template #default="{ row }">
            <span class="muted-text report-num" :title="formatFullDate(row.started_at || row.created_at)">{{ formatDate(row.started_at || row.created_at) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="118" align="center" fixed="right">
          <template #default="{ row }">
            <div class="report-row-actions">
              <el-tooltip content="查看报告" placement="top">
                <el-button :icon="View" link type="primary" @click="router.push(`/execution/reports/api/${row.id}`)" />
              </el-tooltip>
              <el-button
                v-if="canStopRun(row)"
                link
                type="danger"
                :loading="stopping.has(row.id)"
                @click="stopRun(row)"
              >
                中止
              </el-button>
              <el-dropdown trigger="click" @command="command => handleCommand(command, row)">
                <el-button :icon="MoreFilled" link :aria-label="row.scenario_name + '报告的更多操作'" />
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item command="download" :disabled="downloading.has(row.id)">下载报告</el-dropdown-item>
                    <el-dropdown-item command="rerun" :disabled="activeStatus(row.status) || !row.scenario_id || rerunning.has(row.id)">重新运行</el-dropdown-item>
                    <el-dropdown-item command="delete" :disabled="!canDeleteRun(row)">
                      {{ activeStatus(row.status) || row.notification_status === 'PENDING' ? '运行中无法删除' : user.isAdmin || user.userInfo?.id === row.executor_id ? '删除报告' : '删除（仅执行人或管理员）' }}
                    </el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </div>
          </template>
        </el-table-column>
        <template #empty>
          <el-empty :description="loadError ? '报告加载失败，请重试' : (keyword || status ? '未找到匹配的接口报告' : '运行接口场景后，报告会出现在这里')" :image-size="80">
            <el-button v-if="keyword || status" link type="primary" @click="resetFilters">重置筛选</el-button>
          </el-empty>
        </template>
      </el-table>
    </div>

    <div class="report-pagination-footer" v-if="total > 0">
      <el-pagination
        v-model:current-page="page"
        v-model:page-size="pageSize"
        :page-sizes="[10, 20, 50, 100]"
        :background="true"
        layout="total, sizes, prev, pager, next, jumper"
        :total="total"
        @size-change="handleSizeChange"
        @current-change="load()"
      />
    </div>
  </div>
</template>

<style scoped src="../reports/reportCenter.css"></style>
<style scoped>
.api-run-list {
  padding: 0;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  flex: 1;
  overflow: hidden;
  background: transparent;
}
.api-load-alert {
  margin-bottom: 8px;
  flex-shrink: 0;
}
.api-name-cell {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 100%;
  min-width: 0;
}
.api-name-cell .ad-name-button {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
}
.muted-text {
  color: var(--ad-muted);
  font-size: 12px;
}
</style>
