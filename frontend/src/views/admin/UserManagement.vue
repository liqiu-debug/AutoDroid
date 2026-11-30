<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import dayjs from 'dayjs'
import { ElMessage, ElMessageBox } from 'element-plus'
import { CirclePlus, Refresh, Search, User, Lock, Message } from '@element-plus/icons-vue'
import api from '@/api'
import { useUserStore } from '@/stores/useUserStore'
import PageHeader from '@/components/PageHeader.vue'

const userStore = useUserStore()

const loading = ref(false)
const savingRegistration = ref(false)
const creating = ref(false)
const createDialogVisible = ref(false)
const searchKeyword = ref('')
const statusFilter = ref('all')
const allowRegistration = ref(true)
const users = ref([])
const createFormRef = ref(null)

const createForm = reactive({
  username: '',
  full_name: '',
  email: '',
  initial_password: '',
})

const createRules = {
  username: [{ required: true, message: '请输入用户名', trigger: 'blur' }],
  initial_password: [
    { required: true, message: '请输入初始密码', trigger: 'blur' },
    { min: 6, message: '密码至少 6 位', trigger: 'blur' },
  ],
}

const activeUserCount = computed(() => users.value.filter(item => item.is_active).length)

const filteredUsers = computed(() => {
  if (statusFilter.value === 'active') return users.value.filter(item => item.is_active)
  if (statusFilter.value === 'inactive') return users.value.filter(item => !item.is_active)
  return users.value
})

const hasActiveFilter = computed(() => Boolean(searchKeyword.value.trim()) || statusFilter.value !== 'all')

const formatDate = (value) => (value ? dayjs(value).format('YYYY-MM-DD HH:mm') : '—')

const isCurrentUser = (row) => row.id === userStore.userInfo?.id

const loadRegistrationSettings = async () => {
  const res = await api.getAdminRegistrationSettings()
  allowRegistration.value = res.data?.allow_registration !== false
}

const loadUsers = async () => {
  const params = {}
  const keyword = searchKeyword.value.trim()
  if (keyword) {
    params.search = keyword
  }
  const res = await api.getAdminUsers(params)
  users.value = res.data || []
}

const loadData = async () => {
  loading.value = true
  try {
    await Promise.all([loadRegistrationSettings(), loadUsers()])
  } catch (error) {
    ElMessage.error(error.response?.data?.detail || '加载用户管理数据失败')
  } finally {
    loading.value = false
  }
}

const resetFilters = async () => {
  statusFilter.value = 'all'
  if (searchKeyword.value.trim()) {
    searchKeyword.value = ''
    await loadUsers()
  }
}

const handleRegistrationChange = async (value) => {
  savingRegistration.value = true
  try {
    await api.updateAdminRegistrationSettings(value)
    ElMessage.success(value ? '已开启公开注册' : '已关闭公开注册')
  } catch (error) {
    allowRegistration.value = !value
    ElMessage.error(error.response?.data?.detail || '更新注册开关失败')
  } finally {
    savingRegistration.value = false
  }
}

const resetCreateForm = () => {
  createForm.username = ''
  createForm.full_name = ''
  createForm.email = ''
  createForm.initial_password = ''
  createFormRef.value?.clearValidate()
}

const openCreateDialog = () => {
  resetCreateForm()
  createDialogVisible.value = true
}

const handleCreateUser = async () => {
  if (!createFormRef.value) return

  await createFormRef.value.validate(async (valid) => {
    if (!valid) return

    creating.value = true
    try {
      await api.createAdminUser({
        username: createForm.username,
        full_name: createForm.full_name,
        email: createForm.email,
        initial_password: createForm.initial_password,
      })
      ElMessage.success('用户已新增')
      createDialogVisible.value = false
      resetCreateForm()
      await loadUsers()
    } catch (error) {
      ElMessage.error(error.response?.data?.detail || '新增用户失败')
    } finally {
      creating.value = false
    }
  })
}

const handleToggleStatus = async (row) => {
  const nextActive = !row.is_active
  const actionText = nextActive ? '恢复' : '停用'

  try {
    await ElMessageBox.confirm(`确定要${actionText}用户「${row.username}」吗？`, '提示', {
      confirmButtonText: '确定',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return
  }

  try {
    const res = await api.updateAdminUserStatus(row.id, nextActive)
    Object.assign(row, res.data)
    ElMessage.success(`用户已${actionText}`)
  } catch (error) {
    ElMessage.error(error.response?.data?.detail || `${actionText}用户失败`)
  }
}

onMounted(loadData)
</script>

<template>
  <div class="admin-page ad-page" v-loading="loading">
    <PageHeader title="用户管理">
      <template #meta>
        <el-tag type="info" size="small" effect="plain">
          共 {{ users.length }} 人 · 启用 {{ activeUserCount }}
        </el-tag>
      </template>
      <template #actions>
        <el-button :icon="Refresh" @click="loadData">刷新</el-button>
        <el-button type="primary" :icon="CirclePlus" @click="openCreateDialog">新增用户</el-button>
      </template>
    </PageHeader>

    <section class="settings-panel ad-surface">
      <div class="setting-row">
        <div class="setting-copy">
          <div class="setting-title">允许公开注册</div>
          <div class="setting-desc">开启后登录页开放自助注册；关闭后仅管理员可创建账号。</div>
        </div>
        <el-switch
          v-model="allowRegistration"
          :loading="savingRegistration"
          aria-label="允许公开注册"
          @change="handleRegistrationChange"
        />
      </div>
    </section>

    <section class="table-panel ad-surface">
      <div class="table-toolbar ad-toolbar">
        <div class="toolbar-left">
          <el-input
            v-model="searchKeyword"
            placeholder="搜索用户名或姓名"
            clearable
            class="search-input"
            :prefix-icon="Search"
            @keyup.enter="loadUsers"
            @clear="loadUsers"
          />
          <el-button :icon="Search" @click="loadUsers">搜索</el-button>
          <el-radio-group v-model="statusFilter" size="small">
            <el-radio-button value="all">全部</el-radio-button>
            <el-radio-button value="active">启用</el-radio-button>
            <el-radio-button value="inactive">停用</el-radio-button>
          </el-radio-group>
        </div>
        <div class="toolbar-right">
          <span class="ad-metadata">显示 {{ filteredUsers.length }} 条</span>
          <el-button v-if="hasActiveFilter" link type="primary" @click="resetFilters">重置</el-button>
        </div>
      </div>

      <div class="table-wrap">
        <el-table :data="filteredUsers" row-key="id" height="100%" class="user-table ad-table">
          <el-table-column label="用户名" prop="username" min-width="180">
            <template #default="{ row }">
              <div class="user-cell">
                <span class="username-text">{{ row.username }}</span>
                <el-tag v-if="isCurrentUser(row)" size="small" type="info" effect="plain">当前账号</el-tag>
              </div>
            </template>
          </el-table-column>
          <el-table-column label="姓名" prop="full_name" min-width="140">
            <template #default="{ row }">{{ row.full_name || '—' }}</template>
          </el-table-column>
          <el-table-column label="邮箱" prop="email" min-width="180" show-overflow-tooltip>
            <template #default="{ row }">{{ row.email || '—' }}</template>
          </el-table-column>
          <el-table-column label="状态" width="100" align="center">
            <template #default="{ row }">
              <el-tag :type="row.is_active ? 'success' : 'info'" size="small" effect="plain">
                {{ row.is_active ? '启用' : '停用' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="创建时间" width="160" align="center">
            <template #default="{ row }">
              <span class="tabular-date">{{ formatDate(row.created_at) }}</span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="100" align="center" fixed="right">
            <template #default="{ row }">
              <el-button
                link
                :type="row.is_active ? 'danger' : 'primary'"
                :disabled="isCurrentUser(row) && row.is_active"
                @click="handleToggleStatus(row)"
              >
                {{ row.is_active ? '停用' : '恢复' }}
              </el-button>
            </template>
          </el-table-column>
          <template #empty>
            <el-empty :description="hasActiveFilter ? '未找到匹配的用户' : '暂无用户记录'" :image-size="72">
              <el-button v-if="hasActiveFilter" link type="primary" @click="resetFilters">重置筛选</el-button>
              <el-button v-else type="primary" @click="openCreateDialog">新增用户</el-button>
            </el-empty>
          </template>
        </el-table>
      </div>
    </section>

    <el-dialog
      class="ad-dialog"
      v-model="createDialogVisible"
      title="新增用户"
      width="min(460px, calc(100vw - 32px))"
      @closed="resetCreateForm"
    >
      <el-form ref="createFormRef" :model="createForm" :rules="createRules" label-position="top" scroll-to-error>
        <el-form-item label="用户名" prop="username">
          <el-input v-model="createForm.username" :prefix-icon="User" autocomplete="off" />
        </el-form-item>
        <el-form-item label="姓名">
          <el-input v-model="createForm.full_name" :prefix-icon="User" autocomplete="off" />
        </el-form-item>
        <el-form-item label="邮箱">
          <el-input v-model="createForm.email" :prefix-icon="Message" autocomplete="off" />
        </el-form-item>
        <el-form-item label="初始密码" prop="initial_password">
          <el-input
            v-model="createForm.initial_password"
            type="password"
            show-password
            :prefix-icon="Lock"
            autocomplete="new-password"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="creating" @click="handleCreateUser">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.admin-page {
  height: 100%;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  padding: 16px;
  background: var(--ad-bg);
}

.settings-panel {
  margin-bottom: 12px;
  padding: 12px 16px;
  flex-shrink: 0;
}

.setting-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
}

.setting-copy {
  min-width: 0;
}

.setting-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--ad-text);
}

.setting-desc {
  margin-top: 2px;
  font-size: 12px;
  color: var(--ad-muted);
  line-height: 1.45;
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

.user-table {
  width: 100%;
}

.user-cell {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex-wrap: wrap;
}

.username-text {
  font-weight: 500;
  color: var(--ad-text);
}

.tabular-date {
  color: var(--ad-muted);
  font-variant-numeric: tabular-nums;
}

@media (max-width: 760px) {
  .admin-page {
    padding: 12px;
    overflow: auto;
  }

  .setting-row,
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

  .setting-title,
  .setting-desc {
    font-size: 14px;
  }
}
</style>
