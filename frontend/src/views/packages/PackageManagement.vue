<script setup>
import { h, ref, onMounted, computed } from 'vue'
import { ElMessage, ElMessageBox, ElNotification } from 'element-plus'
import { UploadFilled, Cellphone, Refresh, Search, Upload } from '@element-plus/icons-vue'
import api from '@/api'
import { useClientApp } from '@/composables/useClientApp'
import { createProgressNotice, formatDownloadProgress } from '@/utils/progressNotice'
import { packageSizeHint } from '@/utils/appUpdate'
import PageHeader from '@/components/PageHeader.vue'

const CHUNK_SIZE = 20 * 1024 * 1024
const MAX_CHUNK_RETRIES = 2

// 客户端（桌面引擎）模式：iOS IPA 一键安装恒 501（P2 仅 Android adb install 本地化），
// 隐藏/禁用 iOS 安装入口并降级提示，避免点进死路；纯 Web 模式行为零变化。
const { isClientApp, detectClientApp } = useClientApp()

const isIosInstallBlocked = (row) => isClientApp.value && (row?.platform || 'android') === 'ios'

// ==================== 状态 ====================
const packages = ref([])
const loading = ref(false)
const total = ref(0)
const currentPage = ref(1)
const pageSize = ref(20)
const searchKeyword = ref('')
const platformFilter = ref('all')

// 安装弹窗
const installDialogVisible = ref(false)
const installLoading = ref(false)
const installTarget = ref(null) // 当前要安装的包
const selectedSerial = ref('')
const deviceList = ref([])
const deviceLoading = ref(false)

// 上传相关
const uploadDialogVisible = ref(false)
const uploadInProgress = ref(false)
const uploadCancelling = ref(false)
const uploadStatus = ref('idle')
const uploadStatusText = ref('')
const uploadFileName = ref('')
const uploadFileSize = ref(0)
const uploadUploadedBytes = ref(0)
const uploadCurrentChunkLoaded = ref(0)
const uploadCurrentChunk = ref(0)
const uploadTotalChunks = ref(0)
const activeUploadId = ref('')
// 「更新提示」：桌面客户端检查更新弹窗展示的文案；上传时手写，随本次上传写进包记录
const uploadChangelog = ref('')
const changelogDialogVisible = ref(false)
const changelogTarget = ref(null)
const changelogDraft = ref('')
const changelogSaving = ref(false)

let uploadCancelRequested = false
let activeUploadController = null

const uploadProgress = computed(() => {
  if (!uploadFileSize.value) return 0
  const uploaded = uploadUploadedBytes.value + uploadCurrentChunkLoaded.value
  return Math.min(100, Math.max(0, Math.round((uploaded / uploadFileSize.value) * 100)))
})

const uploadProgressStatus = computed(() => {
  if (uploadStatus.value === 'error') return 'exception'
  if (uploadStatus.value === 'success') return 'success'
  return undefined
})

const uploadDialogCanClose = computed(() => !uploadInProgress.value && !uploadCancelling.value)
const uploadChunkLabel = computed(() => (
  uploadTotalChunks.value ? `${uploadCurrentChunk.value} / ${uploadTotalChunks.value}` : '—'
))

// ==================== 方法 ====================

// 桌面包（windows/macos）：无对应设备可推送，隐藏「安装」入口；下载扩展按平台映射
const isDesktopPackage = (row) => ['windows', 'macos'].includes((row?.platform || '').toLowerCase())
const platformLabel = (platform) => ({ ios: 'iOS', android: 'Android', windows: 'Windows', macos: 'macOS' }[(platform || 'android').toLowerCase()] || platform)

const filteredPackages = computed(() => {
  const kw = searchKeyword.value.trim().toLowerCase()
  return packages.value.filter((row) => {
    const plat = (row?.platform || 'android').toLowerCase()
    if (platformFilter.value === 'android' && plat !== 'android') return false
    if (platformFilter.value === 'ios' && plat !== 'ios') return false
    if (platformFilter.value === 'desktop' && !isDesktopPackage(row)) return false
    if (!kw) return true
    const fields = [row.app_name, row.package_name, row.version_name, row.changelog]
    return fields.some(val => String(val || '').toLowerCase().includes(kw))
  })
})

const hasActiveFilter = computed(() => Boolean(searchKeyword.value.trim()) || platformFilter.value !== 'all')

const resetFilters = () => {
  searchKeyword.value = ''
  platformFilter.value = 'all'
}

/** 加载安装包列表 */
const fetchPackages = async () => {
  loading.value = true
  try {
    const { data } = await api.getPackages({
      page: currentPage.value,
      page_size: pageSize.value
    })
    packages.value = data.items || []
    total.value = data.total || 0
  } catch (e) {
    ElMessage.error('加载失败：' + (e.response?.data?.detail || e.message))
  } finally {
    loading.value = false
  }
}

/** 上传前校验（与平台 SUPPORTED_PACKAGE_EXTENSIONS 同步：.apk/.ipa + 桌面包 .exe/.msi/.dmg） */
const beforeUpload = (file) => {
  if (uploadInProgress.value) {
    ElMessage.warning('已有上传任务进行中')
    return false
  }
  const extension = file.name.toLowerCase().split('.').pop()
  const supported = ['apk', 'ipa', 'exe', 'msi', 'dmg'].includes(extension)
  if (!supported) {
    ElMessage.warning('仅支持 .apk、.ipa、.exe、.msi 或 .dmg 文件')
  }
  return supported
}

const packageExtension = (row) => {
  const match = /\.([A-Za-z0-9]+)$/.exec(String(row?.file_path || ''))
  const ext = match ? match[1].toLowerCase() : ''
  if (['apk', 'ipa', 'exe', 'msi', 'dmg'].includes(ext)) return ext
  return { ios: 'ipa', windows: 'exe', macos: 'dmg' }[(row?.platform || '').toLowerCase()] || 'apk'
}

const getErrorMessage = (error, fallback = '上传失败') => (
  error?.response?.data?.detail || error?.message || fallback
)

const isCancelError = (error) => (
  uploadCancelRequested || error?.code === 'ERR_CANCELED' || error?.name === 'CanceledError'
)

const resetUploadProgress = () => {
  uploadStatus.value = 'idle'
  uploadStatusText.value = ''
  uploadFileName.value = ''
  uploadFileSize.value = 0
  uploadUploadedBytes.value = 0
  uploadCurrentChunkLoaded.value = 0
  uploadCurrentChunk.value = 0
  uploadTotalChunks.value = 0
  activeUploadId.value = ''
  uploadCancelRequested = false
  activeUploadController = null
}

const openUploadDialog = () => {
  if (!uploadInProgress.value) {
    resetUploadProgress()
  }
  uploadDialogVisible.value = true
}

const reselectUploadFile = () => {
  resetUploadProgress()
}

const formatBytes = (bytes) => {
  if (!bytes) return '0 KB'
  const mb = bytes / (1024 * 1024)
  if (mb >= 1) return `${mb >= 100 ? mb.toFixed(0) : mb.toFixed(1)} MB`
  return `${(bytes / 1024).toFixed(0)} KB`
}

const cleanupActiveUploadSession = async () => {
  if (!activeUploadId.value) return
  try {
    await api.cancelPackageUpload(activeUploadId.value)
  } catch (error) {
    if (!error?.response || error.response.status !== 404) {
      ElMessage.warning(getErrorMessage(error, '取消上传失败，临时文件会在 24 小时后自动清理'))
    }
  }
}

const cancelActiveUpload = async () => {
  uploadCancelRequested = true
  uploadCancelling.value = true
  uploadStatusText.value = '正在取消上传'
  if (activeUploadController) {
    activeUploadController.abort()
  }
  await cleanupActiveUploadSession()
}

const uploadChunkWithRetry = async (uploadId, index, chunk, fileName) => {
  let attempt = 0
  while (attempt <= MAX_CHUNK_RETRIES) {
    if (uploadCancelRequested) {
      throw new Error('上传已取消')
    }

    const formData = new FormData()
    formData.append('file', chunk, fileName)
    activeUploadController = new AbortController()

    try {
      await api.uploadPackageChunk(uploadId, index, formData, {
        signal: activeUploadController.signal,
        onUploadProgress: (event) => {
          uploadCurrentChunkLoaded.value = Math.min(event.loaded || 0, chunk.size)
        }
      })
      return
    } catch (error) {
      if (isCancelError(error)) {
        throw error
      }
      if (attempt >= MAX_CHUNK_RETRIES) {
        throw error
      }
      attempt += 1
      uploadCurrentChunkLoaded.value = 0
      uploadStatusText.value = `分片 ${index + 1} 上传失败，正在重试 ${attempt} / ${MAX_CHUNK_RETRIES}`
    } finally {
      activeUploadController = null
    }
  }
}

const uploadPackageInChunks = async ({ file, onSuccess, onError }) => {
  resetUploadProgress()
  uploadDialogVisible.value = true
  uploadInProgress.value = true
  uploadStatus.value = 'uploading'
  uploadFileName.value = file.name
  uploadFileSize.value = file.size
  uploadTotalChunks.value = Math.ceil(file.size / CHUNK_SIZE)
  uploadStatusText.value = '正在创建上传会话'

  try {
    const { data: session } = await api.createPackageUploadSession({
      filename: file.name,
      file_size: file.size,
      chunk_size: CHUNK_SIZE,
      total_chunks: uploadTotalChunks.value,
      // 更新提示随会话落盘，complete 时写进包记录（桌面客户端检查更新弹窗展示）
      changelog: uploadChangelog.value.trim()
    })
    activeUploadId.value = session.upload_id

    for (let index = 0; index < uploadTotalChunks.value; index += 1) {
      if (uploadCancelRequested) {
        throw new Error('上传已取消')
      }
      const start = index * CHUNK_SIZE
      const end = Math.min(file.size, start + CHUNK_SIZE)
      const chunk = file.slice(start, end)
      uploadCurrentChunk.value = index + 1
      uploadCurrentChunkLoaded.value = 0
      uploadStatusText.value = `正在上传分片 ${index + 1} / ${uploadTotalChunks.value}`

      await uploadChunkWithRetry(session.upload_id, index, chunk, file.name)
      uploadUploadedBytes.value += chunk.size
      uploadCurrentChunkLoaded.value = 0
    }

    uploadStatus.value = 'merging'
    uploadStatusText.value = '正在合并并解析安装包'
    const { data: result } = await api.completePackageUpload(session.upload_id)

    uploadStatus.value = 'success'
    uploadUploadedBytes.value = file.size
    uploadStatusText.value = '上传完成'
    ElMessage.success(`上传成功：${result.app_name} v${result.version_name}`)
    onSuccess?.(result)
    // 本次更新提示已随包落库，清空输入框免得下一版误带上一次的文案
    uploadChangelog.value = ''
    await fetchPackages()
    uploadDialogVisible.value = false
  } catch (error) {
    if (isCancelError(error)) {
      await cleanupActiveUploadSession()
      uploadStatus.value = 'cancelled'
      uploadStatusText.value = '上传已取消'
      ElMessage.info('上传已取消')
    } else {
      uploadStatus.value = 'error'
      uploadStatusText.value = getErrorMessage(error)
      ElMessage.error(uploadStatusText.value)
    }
    onError?.(error)
  } finally {
    uploadInProgress.value = false
    uploadCancelling.value = false
    activeUploadController = null
  }
}

/** 下载安装包 */
const handleDownload = async (row) => {
  const token = localStorage.getItem('token')
  const fileName = `${row.app_name}_${row.version_name}.${packageExtension(row)}`
  const bridge = typeof window === 'undefined' ? null : window.desktop
  // 客户端模式：走壳内断点续传下载（经隧道的大文件被截断可续传 + 大小校验），
  // 落地系统「下载」目录并自动定位文件；Web 模式保持浏览器下载。
  if (isClientApp.value && typeof bridge?.downloadPackage === 'function') {
    const relative = api.getPackageDownloadUrl(row.id)
    let absolute = relative
    try {
      absolute = new URL(relative, location.origin).toString()
    } catch {
      absolute = relative
    }
    const query = token ? `?token=${encodeURIComponent(token)}` : ''
    const notice = createProgressNotice({
      notify: ElNotification,
      h,
      ref,
      title: '下载安装包',
      message: `正在下载 ${fileName}：准备中…`,
    })
    let unsubscribe = () => {}
    try {
      unsubscribe = bridge.onDownloadProgress?.((evt) => {
        if (evt?.phase === 'downloading') {
          notice.update(`正在下载 ${fileName}：${formatDownloadProgress(evt)}`)
        }
      }) || (() => {})
      const payload = { url: `${absolute}${query}`, fileName }
      // file_size 是 MB 近似值：只给壳估算进度（响应没声明总长时），不做完整性校验
      const sizeHint = packageSizeHint(row)
      if (sizeHint > 0) payload.sizeHint = sizeHint
      await bridge.downloadPackage(payload)
      ElMessage.success('下载完成，已在文件管理器中定位')
    } catch (e) {
      ElMessage.error('下载失败：' + (e?.message || '未知错误'))
    } finally {
      unsubscribe()
      notice.close()
    }
    return
  }
  // 通过动态 a 标签触发浏览器下载
  const link = document.createElement('a')
  link.href = `${api.getPackageDownloadUrl(row.id)}?token=${token}`
  link.download = fileName
  link.target = '_blank'
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
}

/** 删除安装包 */
const handleDelete = async (row) => {
  try {
    await ElMessageBox.confirm(
      `确定要删除 ${row.app_name} v${row.version_name} 吗？`,
      '确认删除',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' }
    )
    await api.deletePackage(row.id)
    ElMessage.success('删除成功')
    fetchPackages()
  } catch (e) {
    if (e !== 'cancel') {
      ElMessage.error('删除失败：' + (e.response?.data?.detail || e.message))
    }
  }
}

/** 行操作分发：下载 / 编辑更新提示 / 删除（下拉菜单 command 三选一）。 */
const handleRowCommand = (command, row) => {
  if (command === 'download') return handleDownload(row)
  if (command === 'changelog') return openChangelogDialog(row)
  return handleDelete(row)
}

/** 打开「更新提示」弹窗（老包补写文案，不必重传安装包）。 */
const openChangelogDialog = (row) => {
  changelogTarget.value = row
  changelogDraft.value = row?.changelog || ''
  changelogDialogVisible.value = true
}

/** 保存「更新提示」：PATCH /api/packages/{id}，成功后就地回填该行，不整页刷新。 */
const saveChangelog = async () => {
  const target = changelogTarget.value
  if (!target || changelogSaving.value) return
  changelogSaving.value = true
  try {
    const { data } = await api.updatePackage(target.id, { changelog: changelogDraft.value })
    const index = packages.value.findIndex(item => item.id === target.id)
    if (index >= 0) packages.value[index] = { ...packages.value[index], ...data }
    ElMessage.success('更新提示已保存')
    changelogDialogVisible.value = false
  } catch (error) {
    ElMessage.error('保存失败：' + getErrorMessage(error, '未知错误'))
  } finally {
    changelogSaving.value = false
  }
}

/** 打开安装弹窗 */
const openInstallDialog = async (row) => {
  // 先落定客户端模式探测（幂等缓存），避免探测完成前的竞态点击漏进 501 死路
  await detectClientApp()
  if (isIosInstallBlocked(row)) {
    ElMessage.info('iOS 安装请用平台/后续版本')
    return
  }
  installTarget.value = row
  selectedSerial.value = ''
  installDialogVisible.value = true
  // 加载设备列表
  deviceLoading.value = true
  try {
    const { data } = await api.getDeviceList()
    const targetPlatform = row.platform || 'android'
    deviceList.value = (data || []).filter(d => (d.platform || 'android') === targetPlatform)
  } catch {
    ElMessage.error('获取设备列表失败')
    deviceList.value = []
  } finally {
    deviceLoading.value = false
  }
}

/** 确认安装 */
const handleInstall = async () => {
  if (installLoading.value) return
  if (!selectedSerial.value) {
    ElMessage.warning('请选择目标设备')
    return
  }
  installLoading.value = true
  try {
    const { data } = await api.installPackage(installTarget.value.id, selectedSerial.value)
    ElMessage.success(data.msg || '安装成功')
    installDialogVisible.value = false
  } catch (e) {
    ElMessage.error(e.response?.data?.detail || '安装失败')
  } finally {
    installLoading.value = false
  }
}

/** 设备名称展示 */
const getDeviceDisplayName = (device) => (
  device?.custom_name || device?.market_name || device?.model || device?.serial || ''
)

const isDeviceInstallable = (device) => {
  if (!device) return false
  if ((installTarget.value?.platform || 'android') === 'ios') {
    return device.status === 'IDLE' || device.status === 'WDA_DOWN'
  }
  return device.status === 'IDLE'
}

const getDeviceStatusText = (device) => {
  if (device.status === 'IDLE') return '🟢 空闲'
  if (device.status === 'BUSY') return '🔴 运行中'
  if (device.status === 'WDA_DOWN') return '🟠 WDA异常（可安装）'
  return '⚫ 离线'
}

/** 文件大小格式化 */
const formatSize = (size) => {
  if (!size) return '—'
  return size >= 1 ? `${size.toFixed(1)} MB` : `${(size * 1024).toFixed(0)} KB`
}

/** 时间格式化 */
const formatTime = (time) => {
  if (!time) return '—'
  const d = new Date(time)
  const pad = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

/** 分页切换 */
const handlePageChange = (page) => {
  currentPage.value = page
  fetchPackages()
}

// ==================== 生命周期 ====================
onMounted(() => {
  detectClientApp()
  fetchPackages()
})
</script>

<template>
  <div class="package-management ad-page">
    <PageHeader title="App 包管理">
      <template #meta>
        <el-tag type="info" size="small" effect="plain">{{ total }} 个安装包</el-tag>
      </template>
      <template #actions>
        <el-button :icon="Refresh" @click="fetchPackages">刷新</el-button>
        <el-button type="primary" :icon="Upload" @click="openUploadDialog">上传安装包</el-button>
      </template>
    </PageHeader>

    <section class="table-panel ad-surface">
      <div class="table-toolbar ad-toolbar">
        <div class="toolbar-left">
          <el-input
            v-model="searchKeyword"
            placeholder="搜索应用名称、包名或版本号"
            clearable
            class="search-input"
            :prefix-icon="Search"
          />
          <el-radio-group v-model="platformFilter" size="small">
            <el-radio-button value="all">全部</el-radio-button>
            <el-radio-button value="android">Android</el-radio-button>
            <el-radio-button value="ios">iOS</el-radio-button>
            <el-radio-button value="desktop">桌面端</el-radio-button>
          </el-radio-group>
        </div>
        <div class="toolbar-right">
          <span class="ad-metadata">支持 .apk / .ipa / .exe / .msi / .dmg</span>
          <el-button v-if="hasActiveFilter" link type="primary" @click="resetFilters">重置</el-button>
        </div>
      </div>

      <div class="table-wrap">
        <el-table
          :data="filteredPackages"
          v-loading="loading"
          height="100%"
          class="ad-table package-table"
        >
          <!-- 应用名称 + 最新标签 -->
          <el-table-column label="应用名称" min-width="180">
            <template #default="{ row }">
              <div class="app-name-cell">
                <span class="app-name">{{ row.app_name }}</span>
                <el-tag
                  :type="row.platform === 'ios' ? 'primary' : 'info'"
                  size="small"
                  effect="plain"
                  round
                >{{ platformLabel(row.platform) }}</el-tag>
                <el-tag
                  v-if="row.is_latest"
                  type="success"
                  size="small"
                  effect="plain"
                  round
                >最新</el-tag>
              </div>
            </template>
          </el-table-column>

          <!-- 包名 -->
          <el-table-column label="包名 / Bundle ID" prop="package_name" min-width="170" show-overflow-tooltip>
            <template #default="{ row }">
              <span class="mono-text">{{ row.package_name || '—' }}</span>
            </template>
          </el-table-column>

          <!-- 版本号 -->
          <el-table-column label="版本号" min-width="115">
            <template #default="{ row }">
              <span>{{ row.version_name || '—' }}</span>
              <span v-if="row.version_code" class="version-code">({{ row.version_code }})</span>
            </template>
          </el-table-column>

          <!-- 文件大小 -->
          <el-table-column label="文件大小" width="90" align="center">
            <template #default="{ row }">
              <span class="tabular-num">{{ formatSize(row.file_size) }}</span>
            </template>
          </el-table-column>

          <!-- 上传时间 -->
          <el-table-column label="上传时间" width="150" align="center">
            <template #default="{ row }">
              <span class="tabular-num">{{ formatTime(row.upload_time) }}</span>
            </template>
          </el-table-column>

          <!-- 上传者 -->
          <el-table-column label="上传者" prop="uploader_name" width="100" align="center">
            <template #default="{ row }">{{ row.uploader_name || '—' }}</template>
          </el-table-column>

          <!-- 更新提示（桌面客户端检查更新弹窗的正文，长文案截断悬停看全） -->
          <el-table-column label="更新提示" min-width="200">
            <template #default="{ row }">
              <span v-if="row.changelog" class="changelog-cell" :title="row.changelog">{{ row.changelog }}</span>
              <span v-else class="changelog-empty">—</span>
            </template>
          </el-table-column>

          <!-- 操作 -->
          <el-table-column label="操作" width="120" align="center" fixed="right">
            <template #default="{ row }">
              <div class="ad-row-actions package-row-actions">
                <el-button
                  v-if="isIosInstallBlocked(row)"
                  type="info"
                  link
                  :icon="Cellphone"
                  disabled
                  title="iOS 安装请用平台/后续版本"
                >
                  安装
                </el-button>
                <el-button v-else-if="!isDesktopPackage(row)" type="primary" link :icon="Cellphone" @click="openInstallDialog(row)">
                  安装
                </el-button>
                <el-dropdown trigger="click" @command="handleRowCommand($event, row)">
                  <el-button link :aria-label="row.app_name + '的更多操作'">更多</el-button>
                  <template #dropdown>
                    <el-dropdown-menu>
                      <el-dropdown-item command="download">下载</el-dropdown-item>
                      <el-dropdown-item command="changelog">编辑更新提示</el-dropdown-item>
                      <el-dropdown-item command="delete" divided>删除</el-dropdown-item>
                    </el-dropdown-menu>
                  </template>
                </el-dropdown>
              </div>
            </template>
          </el-table-column>

          <template #empty>
            <el-empty :description="hasActiveFilter ? '当前页暂无匹配的安装包' : '暂无安装包，点击右上角「上传安装包」开始上传'" :image-size="76">
              <el-button v-if="hasActiveFilter" link type="primary" @click="resetFilters">重置筛选</el-button>
              <el-button v-else type="primary" @click="openUploadDialog">上传安装包</el-button>
            </el-empty>
          </template>
        </el-table>
      </div>

      <!-- 分页 -->
      <div class="pagination-wrapper" v-if="total > pageSize">
        <el-pagination
          v-model:current-page="currentPage"
          :page-size="pageSize"
          :total="total"
          layout="total, prev, pager, next"
          @current-change="handlePageChange"
        />
      </div>
    </section>

    <!-- 上传安装包一体化弹窗（先填更新提示，再拖拽/选择文件并展示分片进度） -->
    <el-dialog
      class="ad-dialog"
      v-model="uploadDialogVisible"
      :title="uploadStatus === 'idle' ? '上传安装包' : '安装包上传'"
      width="min(520px, calc(100vw - 32px))"
      :show-close="uploadDialogCanClose"
      :close-on-click-modal="uploadDialogCanClose"
      :close-on-press-escape="uploadDialogCanClose"
      @closed="resetUploadProgress"
    >
      <div v-if="uploadStatus === 'idle'" class="upload-dialog-body">
        <!-- 更新提示先填后传：桌面客户端启动自动检查更新时，弹窗展示的正文就是这条 -->
        <div class="changelog-field">
          <div class="changelog-field-head">
            <span class="changelog-field-label">更新提示</span>
            <span class="changelog-field-hint">桌面客户端「检查更新」弹窗展示的文案，可留空；上传后也能在列表里补写</span>
          </div>
          <el-input
            v-model="uploadChangelog"
            type="textarea"
            :rows="3"
            maxlength="20000"
            show-word-limit
            :disabled="uploadInProgress"
            placeholder="例：修复录制过程中偶发断连；新增 iOS 稳定性测试；优化安装包下载速度"
          />
        </div>

        <el-upload
          class="upload-dropzone"
          action="/api/packages/upload-sessions"
          :http-request="uploadPackageInChunks"
          :before-upload="beforeUpload"
          :show-file-list="false"
          :disabled="uploadInProgress"
          accept=".apk,.ipa,.exe,.msi,.dmg"
          drag
          name="file"
        >
          <el-icon class="upload-icon"><UploadFilled /></el-icon>
          <div class="upload-text">将安装包文件拖到此处，或 <em>点击上传</em></div>
          <div class="upload-tip">支持 Android .apk、Ad Hoc 签名的 iOS .ipa，以及桌面安装包 .exe/.msi/.dmg（文件名需含版本号，如 AutoDroid Setup 1.2.3.exe）</div>
        </el-upload>
      </div>

      <div v-else class="upload-progress-dialog">
        <div class="upload-file-name">{{ uploadFileName || '—' }}</div>
        <div class="upload-meta-grid">
          <span>大小</span>
          <strong>{{ formatBytes(uploadFileSize) }}</strong>
          <span>分片</span>
          <strong>{{ uploadChunkLabel }}</strong>
        </div>
        <el-progress
          :percentage="uploadProgress"
          :status="uploadProgressStatus"
          :stroke-width="10"
          striped
          striped-flow
        />
        <div class="upload-status-text">{{ uploadStatusText }}</div>
      </div>

      <template #footer>
        <template v-if="uploadStatus === 'idle'">
          <el-button @click="uploadDialogVisible = false">取消</el-button>
        </template>
        <template v-else-if="uploadInProgress && uploadStatus === 'uploading'">
          <el-button :loading="uploadCancelling" @click="cancelActiveUpload">取消上传</el-button>
        </template>
        <template v-else>
          <el-button v-if="['error', 'cancelled'].includes(uploadStatus)" @click="reselectUploadFile">重新选择</el-button>
          <el-button type="primary" :disabled="!uploadDialogCanClose" @click="uploadDialogVisible = false">关闭</el-button>
        </template>
      </template>
    </el-dialog>

    <!-- 安装到设备弹窗 -->
    <el-dialog
      class="ad-dialog"
      v-model="installDialogVisible"
      :title="installTarget?.platform === 'ios' ? '安装 IPA 到指定 iPhone' : '推送到指定设备'"
      width="min(480px, calc(100vw - 32px))"
      align-center
      destroy-on-close
    >
      <div v-if="installTarget" style="margin-bottom: 16px; color: var(--ad-text);">
        即将安装：<strong>{{ installTarget.app_name }}</strong> v{{ installTarget.version_name }}
      </div>
      <el-alert
        v-if="installTarget?.platform === 'ios'"
        title="目标 iPhone 需已配对并信任当前 Mac、开启开发者模式，且 UDID 已包含在 Ad Hoc 描述文件中。"
        type="info"
        :closable="false"
        show-icon
        style="margin-bottom: 16px;"
      />
      <el-form label-position="top">
        <el-form-item label="目标设备">
          <el-select
            v-model="selectedSerial"
            placeholder="请选择设备"
            style="width: 100%;"
            v-loading="deviceLoading"
          >
            <el-option
              v-for="d in deviceList"
              :key="d.serial"
              :value="d.serial"
              :label="getDeviceDisplayName(d)"
              :disabled="!isDeviceInstallable(d)"
            >
              <span>{{ getDeviceDisplayName(d) }}</span>
              <span style="float: right; color: var(--ad-muted); font-size: 12px;">
                {{ getDeviceStatusText(d) }}
              </span>
            </el-option>
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="installDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="installLoading" @click="handleInstall">确定安装</el-button>
      </template>
    </el-dialog>

    <!-- 更新提示弹窗：补写 / 修改已上传包的文案（客户端检查更新弹窗展示） -->
    <el-dialog
      class="ad-dialog"
      v-model="changelogDialogVisible"
      title="编辑更新提示"
      width="min(520px, calc(100vw - 32px))"
      align-center
      destroy-on-close
    >
      <div v-if="changelogTarget" class="changelog-dialog-subject">
        {{ changelogTarget.app_name }} v{{ changelogTarget.version_name }}
      </div>
      <el-input
        v-model="changelogDraft"
        type="textarea"
        :rows="6"
        maxlength="20000"
        show-word-limit
        placeholder="桌面客户端「检查更新」弹窗展示的文案，留空表示本次更新不写提示"
      />
      <template #footer>
        <el-button @click="changelogDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="changelogSaving" @click="saveChangelog">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.package-management {
  padding: 16px;
  height: 100%;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  background: var(--ad-bg);
}

.table-panel {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  padding: 12px 16px;
}

.table-toolbar {
  margin-bottom: 10px;
  min-height: 36px;
  flex-shrink: 0;
}

.toolbar-left,
.toolbar-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.search-input {
  width: 240px;
}

.table-wrap {
  flex: 1;
  min-height: 0;
  overflow: hidden;
}

.package-table {
  width: 100%;
}

.app-name-cell {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.app-name {
  font-weight: 600;
  color: var(--ad-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.mono-text {
  font-family: 'SF Mono', 'Menlo', 'Monaco', monospace;
  font-size: 12px;
  color: var(--ad-text);
}

.version-code {
  font-size: 12px;
  color: var(--ad-muted);
  margin-left: 4px;
}

.tabular-num {
  font-variant-numeric: tabular-nums;
  color: var(--ad-muted);
}

.changelog-cell {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  white-space: pre-wrap;
  font-size: 12px;
  color: var(--ad-text);
}

.changelog-empty {
  color: var(--ad-muted);
}

.package-row-actions {
  justify-content: center;
  gap: 10px;
}

.package-row-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.package-row-actions :deep(.el-dropdown) {
  display: inline-flex;
  align-items: center;
}

.pagination-wrapper {
  display: flex;
  justify-content: flex-end;
  padding: 12px 0 0;
  flex-shrink: 0;
}

.upload-dialog-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.changelog-field-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 6px;
}

.changelog-field-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--ad-text);
}

.changelog-field-hint {
  font-size: 12px;
  color: var(--ad-muted);
}

.upload-dropzone {
  width: 100%;
}

.upload-dropzone :deep(.el-upload) {
  width: 100%;
}

.upload-dropzone :deep(.el-upload-dragger) {
  width: 100%;
  padding: 20px 16px;
  border: 1px dashed var(--ad-border);
  border-radius: var(--ad-panel-radius);
  background: var(--ad-bg);
  transition: border-color 0.2s ease, background-color 0.2s ease;
}

.upload-dropzone :deep(.el-upload-dragger:hover) {
  border-color: var(--ad-primary);
  background: var(--ad-primary-soft);
}

.upload-icon {
  font-size: 28px;
  color: var(--ad-primary);
  margin-bottom: 6px;
}

.upload-text {
  font-size: 13px;
  color: var(--ad-text);
}

.upload-text em {
  color: var(--ad-primary);
  font-style: normal;
  font-weight: 600;
}

.upload-tip {
  font-size: 12px;
  color: var(--ad-muted);
  margin-top: 6px;
  line-height: 1.5;
}

.upload-progress-dialog {
  display: grid;
  gap: 16px;
}

.upload-file-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--ad-text);
  word-break: break-all;
}

.upload-meta-grid {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 8px 14px;
  font-size: 13px;
}

.upload-meta-grid span {
  color: var(--ad-muted);
}

.upload-meta-grid strong {
  color: var(--ad-text);
  font-weight: 600;
}

.upload-status-text {
  min-height: 20px;
  font-size: 13px;
  color: var(--ad-text);
}

.changelog-dialog-subject {
  margin-bottom: 12px;
  font-size: 14px;
  color: var(--ad-text);
}

@media (max-width: 760px) {
  .package-management {
    padding: 12px;
    overflow: auto;
  }

  .table-panel {
    overflow: auto;
    flex-shrink: 0;
    min-height: 300px;
  }

  .table-toolbar {
    align-items: stretch;
    flex-direction: column;
  }

  .toolbar-left,
  .toolbar-right,
  .search-input {
    width: 100%;
  }

  .upload-text,
  .upload-tip,
  .upload-file-name,
  .upload-status-text,
  .mono-text,
  .version-code {
    font-size: 14px;
  }

  .upload-dropzone :deep(.el-upload-dragger) {
    padding: 16px;
  }

  .pagination-wrapper {
    justify-content: flex-start;
    overflow: auto;
  }
}
</style>
