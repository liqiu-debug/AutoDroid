<script setup>
import { computed, onMounted, ref } from 'vue'
import dayjs from 'dayjs'
import { ElMessage, ElMessageBox } from 'element-plus'
import { CirclePlus, CopyDocument, Key, Refresh, Search } from '@element-plus/icons-vue'
import api from '@/api'
import { useUserStore } from '@/stores/useUserStore'
import PageHeader from '@/components/PageHeader.vue'

const userStore = useUserStore()
const isAdmin = computed(() => userStore.isAdmin)

const loading = ref(false)
const creating = ref(false)
const showAll = ref(false)
const searchKeyword = ref('')
const statusFilter = ref('all')
const tokens = ref([])

const createDialogVisible = ref(false)
const createFormRef = ref(null)
const createForm = ref({ name: '' })
const createRules = {
  name: [{ required: true, message: '请输入 Token 名称（如 jenkins-regression）', trigger: 'blur' }],
}

// 创建成功后仅本次展示的明文 token
const createdToken = ref('')

const activeTokenCount = computed(() => tokens.value.filter(item => item.is_active).length)

const scopeMode = computed({
  get: () => (showAll.value ? 'all' : 'mine'),
  set: (value) => {
    const next = value === 'all'
    if (showAll.value === next) return
    showAll.value = next
    loadTokens()
  },
})

const filteredTokens = computed(() => {
  const kw = searchKeyword.value.trim().toLowerCase()
  return tokens.value.filter((item) => {
    if (statusFilter.value === 'active' && !item.is_active) return false
    if (statusFilter.value === 'revoked' && item.is_active) return false
    if (!kw) return true
    const fields = [item.name, item.token_prefix, item.username]
    return fields.some(val => String(val || '').toLowerCase().includes(kw))
  })
})

const hasActiveFilter = computed(() => Boolean(searchKeyword.value.trim()) || statusFilter.value !== 'all')

const resetFilters = () => {
  searchKeyword.value = ''
  statusFilter.value = 'all'
}

const formatDate = (value) => (value ? dayjs(value).format('YYYY-MM-DD HH:mm') : '—')

const loadTokens = async () => {
  loading.value = true
  try {
    const params = showAll.value && isAdmin.value ? { all: 1 } : {}
    const res = await api.getApiTokens(params)
    tokens.value = res.data || []
  } catch (error) {
    ElMessage.error(error.response?.data?.detail || '加载 API Token 列表失败')
  } finally {
    loading.value = false
  }
}

const openCreateDialog = () => {
  createForm.value.name = ''
  createdToken.value = ''
  createFormRef.value?.clearValidate()
  createDialogVisible.value = true
}

const handleCreate = async () => {
  if (!createFormRef.value) return
  await createFormRef.value.validate(async (valid) => {
    if (!valid) return
    creating.value = true
    try {
      const res = await api.createApiToken(createForm.value.name.trim())
      createdToken.value = res.data?.token || ''
      await loadTokens()
    } catch (error) {
      ElMessage.error(error.response?.data?.detail || '创建 Token 失败')
    } finally {
      creating.value = false
    }
  })
}

const handleCopy = async () => {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(createdToken.value)
    } else {
      const textarea = document.createElement('textarea')
      textarea.value = createdToken.value
      document.body.appendChild(textarea)
      textarea.select()
      document.execCommand('copy')
      document.body.removeChild(textarea)
    }
    ElMessage.success('Token 已复制到剪贴板')
  } catch {
    ElMessage.error('复制失败，请手动选择复制')
  }
}

const handleCloseCreateDialog = () => {
  createDialogVisible.value = false
  createdToken.value = ''
  createForm.value.name = ''
}

const handleRevoke = async (row) => {
  try {
    await ElMessageBox.confirm(
      `确定要吊销 Token「${row.name}」（${row.token_prefix}…）吗？吊销后使用该 Token 的 CI 任务将立即失效。`,
      '吊销确认',
      {
        confirmButtonText: '吊销',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }

  try {
    await api.revokeApiToken(row.id)
    ElMessage.success('Token 已吊销')
    await loadTokens()
  } catch (error) {
    ElMessage.error(error.response?.data?.detail || '吊销 Token 失败')
  }
}

onMounted(loadTokens)
</script>

<template>
  <div class="tokens-page ad-page" v-loading="loading">
    <PageHeader title="API Token">
      <template #meta>
        <el-tag type="info" size="small" effect="plain">
          有效 {{ activeTokenCount }} / 共 {{ tokens.length }}
        </el-tag>
      </template>
      <template #actions>
        <el-button :icon="Refresh" @click="loadTokens">刷新</el-button>
        <el-button type="primary" :icon="CirclePlus" @click="openCreateDialog">创建 Token</el-button>
      </template>
    </PageHeader>

    <div class="usage-banner ad-surface">
      <span class="usage-label">调用方式</span>
      <span class="usage-text">
        请求头携带 <code>Authorization: Bearer &lt;token&gt;</code>，权限与创建者账号一致；明文仅在创建时展示一次。
      </span>
    </div>

    <section class="table-panel ad-surface">
      <div class="table-toolbar ad-toolbar">
        <div class="toolbar-left">
          <el-input
            v-model="searchKeyword"
            :placeholder="showAll ? '搜索名称 / 前缀 / 属主' : '搜索 Token 名称或前缀'"
            clearable
            class="search-input"
            :prefix-icon="Search"
          />
          <el-radio-group v-model="statusFilter" size="small">
            <el-radio-button value="all">全部</el-radio-button>
            <el-radio-button value="active">有效</el-radio-button>
            <el-radio-button value="revoked">已吊销</el-radio-button>
          </el-radio-group>
        </div>
        <div class="toolbar-right">
          <span class="ad-metadata">显示 {{ filteredTokens.length }} 条</span>
          <el-button v-if="hasActiveFilter" link type="primary" @click="resetFilters">重置</el-button>
          <el-radio-group v-if="isAdmin" v-model="scopeMode" size="small">
            <el-radio-button value="mine">仅看我的</el-radio-button>
            <el-radio-button value="all">全部用户</el-radio-button>
          </el-radio-group>
        </div>
      </div>

      <div class="table-wrap">
        <el-table :data="filteredTokens" row-key="id" height="100%" class="token-table ad-table">
          <el-table-column label="名称" prop="name" min-width="180" show-overflow-tooltip>
            <template #default="{ row }">
              <span class="token-name">{{ row.name }}</span>
            </template>
          </el-table-column>
          <el-table-column label="Token 前缀" width="160">
            <template #default="{ row }">
              <code class="token-prefix">{{ row.token_prefix }}…</code>
            </template>
          </el-table-column>
          <el-table-column v-if="showAll" label="属主" prop="username" width="130" show-overflow-tooltip>
            <template #default="{ row }">{{ row.username || '—' }}</template>
          </el-table-column>
          <el-table-column label="创建时间" width="160" align="center">
            <template #default="{ row }">
              <span class="tabular-date">{{ formatDate(row.created_at) }}</span>
            </template>
          </el-table-column>
          <el-table-column label="最近使用" width="160" align="center">
            <template #default="{ row }">
              <span class="tabular-date">{{ formatDate(row.last_used_at) }}</span>
            </template>
          </el-table-column>
          <el-table-column label="状态" width="100" align="center">
            <template #default="{ row }">
              <el-tag :type="row.is_active ? 'success' : 'info'" size="small" effect="plain">
                {{ row.is_active ? '有效' : '已吊销' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="96" align="center" fixed="right">
            <template #default="{ row }">
              <el-button
                link
                type="danger"
                :disabled="!row.is_active"
                @click="handleRevoke(row)"
              >
                吊销
              </el-button>
            </template>
          </el-table-column>
          <template #empty>
            <el-empty :description="hasActiveFilter ? '未找到匹配的 API Token' : '暂无 API Token，点击「创建 Token」生成 CI 凭证'" :image-size="76">
              <el-button v-if="hasActiveFilter" link type="primary" @click="resetFilters">重置筛选</el-button>
              <el-button v-else type="primary" @click="openCreateDialog">创建 Token</el-button>
            </el-empty>
          </template>
        </el-table>
      </div>
    </section>

    <el-dialog
      class="ad-dialog"
      v-model="createDialogVisible"
      title="创建 API Token"
      width="min(520px, calc(100vw - 32px))"
      :close-on-click-modal="false"
      @closed="handleCloseCreateDialog"
    >
      <!-- 第一步：输入名称 -->
      <el-form
        v-if="!createdToken"
        ref="createFormRef"
        :model="createForm"
        :rules="createRules"
        label-position="top"
        scroll-to-error
        @submit.prevent
      >
        <el-form-item label="Token 名称" prop="name">
          <el-input
            v-model="createForm.name"
            :prefix-icon="Key"
            placeholder="例如：jenkins-regression"
            maxlength="64"
            @keyup.enter="handleCreate"
          />
          <div class="form-tip">建议以「CI 系统 + 用途」命名，便于识别与轮换。</div>
        </el-form-item>
      </el-form>

      <!-- 第二步：展示明文（仅一次） -->
      <div v-else class="token-result">
        <el-alert
          type="warning"
          title="请立即复制并妥善保存，关闭后无法再查看该 Token"
          description="Token 与你的账号权限绑定，请存入 CI 的密钥管理（Credentials / Secrets），不要写入代码仓库。"
          :closable="false"
          show-icon
        />
        <div class="token-display">
          <code class="token-plaintext">{{ createdToken }}</code>
          <el-button type="primary" :icon="CopyDocument" @click="handleCopy">复制</el-button>
        </div>
      </div>

      <template #footer>
        <template v-if="!createdToken">
          <el-button @click="createDialogVisible = false">取消</el-button>
          <el-button type="primary" :loading="creating" @click="handleCreate">生成 Token</el-button>
        </template>
        <template v-else>
          <el-button type="primary" @click="handleCloseCreateDialog">我已保存，关闭</el-button>
        </template>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.tokens-page {
  height: 100%;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  padding: 16px;
  background: var(--ad-bg);
}

.usage-banner {
  margin-bottom: 12px;
  padding: 10px 14px;
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  flex-shrink: 0;
}

.usage-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--ad-text);
  padding: 2px 8px;
  border-radius: 4px;
  background: var(--ad-bg);
  border: 1px solid var(--ad-border);
}

.usage-text {
  font-size: 12px;
  color: var(--ad-muted);
  line-height: 1.5;
}

.usage-text code {
  background: var(--ad-bg);
  padding: 1px 6px;
  border-radius: 4px;
  font-size: 12px;
  color: var(--ad-text);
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

.token-table {
  width: 100%;
}

.token-name {
  font-weight: 500;
  color: var(--ad-text);
}

.token-prefix {
  background: var(--ad-bg);
  padding: 2px 8px;
  border-radius: var(--ad-radius);
  font-size: 12px;
  color: var(--ad-text);
}

.tabular-date {
  color: var(--ad-muted);
  font-variant-numeric: tabular-nums;
}

.form-tip {
  font-size: 12px;
  color: var(--ad-muted);
  margin-top: 6px;
  line-height: 1.5;
}

.token-result {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.token-display {
  display: flex;
  align-items: center;
  gap: 10px;
}

.token-plaintext {
  flex: 1;
  min-width: 0;
  background: var(--ad-primary-soft);
  color: var(--ad-text);
  padding: 10px 12px;
  border-radius: 6px;
  font-size: 13px;
  word-break: break-all;
  user-select: all;
}

@media (max-width: 760px) {
  .tokens-page {
    padding: 12px;
    overflow: auto;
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

  .table-panel {
    overflow: auto;
    flex-shrink: 0;
    min-height: 280px;
  }

  .token-display {
    align-items: stretch;
    flex-direction: column;
  }

  .token-prefix,
  .token-plaintext,
  .usage-text {
    font-size: 14px;
  }
}
</style>
