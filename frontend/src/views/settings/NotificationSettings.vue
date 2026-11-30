<script setup>
import { ref, onMounted, watch, computed } from 'vue'
import { ElMessage } from 'element-plus'
import { Link, Monitor, Key, Cpu, Connection } from '@element-plus/icons-vue'
import api from '@/api'
import { useUserStore } from '@/stores/useUserStore'
import PageHeader from '@/components/PageHeader.vue'

const userStore = useUserStore()
const loading = ref(false)
const saving = ref(false)
const loadError = ref('')
const testingUi = ref(false)
const testingApi = ref(false)
const testingFb = ref(false)
const testingAi = ref(false)
const activeTab = ref('notification')
const savedSnapshot = ref('')
const dirty = computed(() => Boolean(savedSnapshot.value) && JSON.stringify(form.value) !== savedSnapshot.value)
const activeFeatureGroups = ref(['assets', 'execution'])
const activeStorageGroups = ref([])
const assetStatus = ref(null)

const form = ref({
  feishu_webhook: '',
  api_testing_webhook: '',
  system_base_url: '',
  fastbot_webhook: '',
  ai_api_key: '',
  ai_api_base: '',
  ai_model: '',
  api_testing_ai_enabled: false,
  content_addressed_assets: false,
  tiered_asset_retention: false,
  driver_pool_enabled: false,
  recording_enable_resource_id: false,
  recording_enable_class_name: false,
  recording_locator_priority: 'semantic_first',
})

const assetFeatureEnabledCount = computed(() => (
  (form.value.content_addressed_assets ? 1 : 0) + (form.value.tiered_asset_retention ? 1 : 0)
))

const saveStateMeta = computed(() => {
  if (saving.value) return { text: '正在保存配置…', tone: 'saving' }
  if (loadError.value) return { text: '加载失败，请重试', tone: 'error' }
  if (dirty.value) return { text: '有未保存的修改', tone: 'dirty' }
  return { text: '配置已同步', tone: 'synced' }
})

const loadAssetStatus = async () => {
  try {
    const response = await api.getAssetStorageStatus()
    assetStatus.value = response.data || null
  } catch {
    assetStatus.value = null
  }
}

const formatBytes = value => {
  if (value === null || value === undefined || value === '') return '-'
  const bytes = Number(value) || 0
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MiB`
  return `${(bytes / 1024 / 1024 / 1024).toFixed(2)} GiB`
}

const formatPercent = value => (
  value === null || value === undefined || value === '' ? '-' : `${value}%`
)

const loadSettings = async () => {
  loading.value = true
  loadError.value = ''
  try {
    const [res, flagRes] = await Promise.all([
      api.getSettings(),
      api.getFeatureFlags(),
    ])
    const settings = res.data || []
    let hasPrioritySetting = false
    for (const s of settings) {
      if (s.key === 'feishu_webhook') form.value.feishu_webhook = s.value
      if (s.key === 'api_testing_webhook') form.value.api_testing_webhook = s.value
      if (s.key === 'system_base_url') form.value.system_base_url = s.value
      if (s.key === 'fastbot_webhook') form.value.fastbot_webhook = s.value
      if (s.key === 'ai_api_key') form.value.ai_api_key = s.value
      if (s.key === 'ai_api_base') form.value.ai_api_base = s.value
      if (s.key === 'ai_model') form.value.ai_model = s.value
      if (s.key === 'api_testing_ai_enabled') form.value.api_testing_ai_enabled = s.value === 'true'
      if (s.key === 'recording_locator_priority') {
        hasPrioritySetting = true
        form.value.recording_locator_priority = s.value === 'id_first' ? 'id_first' : 'semantic_first'
      }
    }
    if (!hasPrioritySetting) {
      form.value.recording_locator_priority = 'semantic_first'
    }
    form.value.content_addressed_assets = flagRes.data?.content_addressed_assets === true
    form.value.tiered_asset_retention = flagRes.data?.tiered_asset_retention === true
    form.value.driver_pool_enabled = flagRes.data?.driver_pool_enabled === true
    form.value.recording_enable_resource_id = flagRes.data?.recording_enable_resource_id === true
    form.value.recording_enable_class_name = flagRes.data?.recording_enable_class_name === true
    if (!form.value.content_addressed_assets) form.value.tiered_asset_retention = false
    if (!form.value.recording_enable_resource_id && form.value.recording_locator_priority === 'id_first') {
      form.value.recording_locator_priority = 'semantic_first'
    }
    savedSnapshot.value = JSON.stringify(form.value)
  } catch (err) {
    console.error('加载配置失败', err)
    loadError.value = err.response?.data?.detail || err.message || '系统设置加载失败'
    ElMessage.error('系统设置加载失败，请重试后再保存')
  } finally {
    loading.value = false
  }
}

const handleSave = async () => {
  if (saving.value || loading.value) return
  if (loadError.value) {
    ElMessage.warning('配置尚未完整加载，请先重试')
    return
  }
  if (!form.value.content_addressed_assets) form.value.tiered_asset_retention = false
  if (!form.value.recording_enable_resource_id && form.value.recording_locator_priority === 'id_first') {
    form.value.recording_locator_priority = 'semantic_first'
  }
  const submittedSnapshot = JSON.stringify(form.value)
  saving.value = true
  try {
    await api.saveSettings([
      { key: 'feishu_webhook', value: form.value.feishu_webhook, description: 'UI 场景报告 Webhook 地址' },
      { key: 'api_testing_webhook', value: form.value.api_testing_webhook, description: '接口自动化报告 Webhook 地址' },
      { key: 'system_base_url', value: form.value.system_base_url, description: '系统访问基础地址' },
      { key: 'fastbot_webhook', value: form.value.fastbot_webhook, description: '智能探索报告 Webhook 地址' },
      { key: 'ai_api_key', value: form.value.ai_api_key, description: 'AI 模型 API Key' },
      { key: 'ai_api_base', value: form.value.ai_api_base, description: 'AI 模型 API 地址' },
      { key: 'ai_model', value: form.value.ai_model, description: 'AI 模型名称' },
      { key: 'api_testing_ai_enabled', value: form.value.api_testing_ai_enabled ? 'true' : 'false', description: '接口自动化 AI 校验建议和失败解释（可选）' },
      { key: 'content_addressed_assets', value: form.value.content_addressed_assets ? 'true' : 'false', description: '内容寻址报告资产双写' },
      { key: 'tiered_asset_retention', value: form.value.tiered_asset_retention ? 'true' : 'false', description: '报告资产分层保留和清理' },
      { key: 'driver_pool_enabled', value: form.value.driver_pool_enabled ? 'true' : 'false', description: '设备执行驱动连接池复用（团队服务器推荐）' },
      { key: 'recording_enable_resource_id', value: form.value.recording_enable_resource_id ? 'true' : 'false', description: '录制时启用 Resource ID 定位' },
      { key: 'recording_enable_class_name', value: form.value.recording_enable_class_name ? 'true' : 'false', description: '录制时启用 ClassName 定位' },
      { key: 'recording_locator_priority', value: form.value.recording_locator_priority, description: '录制定位优先级（semantic_first / id_first）' },
    ])
    await userStore.fetchFeatureFlags()
    if (activeTab.value === 'features' && activeStorageGroups.value.includes('capacity')) {
      await loadAssetStatus()
    }
    savedSnapshot.value = submittedSnapshot
    ElMessage.success('配置已保存')
  } catch (err) {
    ElMessage.error('保存失败: ' + (err.response?.data?.detail || err.message))
  } finally {
    saving.value = false
  }
}

watch(() => form.value.content_addressed_assets, enabled => {
  if (enabled) return
  form.value.tiered_asset_retention = false
})

watch(() => form.value.recording_enable_resource_id, enabled => {
  if (enabled) return
  if (form.value.recording_locator_priority === 'id_first') {
    form.value.recording_locator_priority = 'semantic_first'
  }
})

watch([activeTab, activeStorageGroups], ([tab, groups]) => {
  if (tab === 'features' && groups.includes('capacity') && !assetStatus.value) {
    loadAssetStatus()
  }
}, { deep: true })

const handleTestUi = async () => {
  if (testingUi.value) return
  if (!form.value.feishu_webhook) {
    ElMessage.warning('请先填写 UI 场景报告的 Webhook 地址')
    return
  }
  testingUi.value = true
  try {
    await api.sendTestNotification(form.value.feishu_webhook)
    ElMessage.success('测试消息已发送，请检查对应群聊')
  } catch (err) {
    ElMessage.error('发送失败: ' + (err.response?.data?.detail || err.message))
  } finally {
    testingUi.value = false
  }
}

const handleTestApi = async () => {
  if (testingApi.value) return
  if (!form.value.api_testing_webhook) return ElMessage.warning('请先填写接口自动化报告的 Webhook 地址')
  testingApi.value = true
  try {
    await api.sendTestNotification(form.value.api_testing_webhook)
    ElMessage.success('测试消息已发送，请检查对应群聊')
  } catch (err) {
    ElMessage.error('发送失败: ' + (err.response?.data?.detail || err.message))
  } finally {
    testingApi.value = false
  }
}

const handleTestFb = async () => {
  if (testingFb.value) return
  if (!form.value.fastbot_webhook) {
    ElMessage.warning('请先填写智能探索报告的 Webhook 地址')
    return
  }
  testingFb.value = true
  try {
    await api.sendTestNotification(form.value.fastbot_webhook)
    ElMessage.success('测试消息已发送，请检查对应群聊')
  } catch (err) {
    ElMessage.error('发送失败: ' + (err.response?.data?.detail || err.message))
  } finally {
    testingFb.value = false
  }
}

const handleTestAi = async () => {
  if (testingAi.value) return
  if (!form.value.ai_api_key) {
    ElMessage.warning('请先填写 API Key')
    return
  }
  testingAi.value = true
  try {
    // 轻量探针接口：直传表单当前值（未保存也可测），秒级返回
    const res = await api.testAiConnection({
      api_key: form.value.ai_api_key,
      api_base: form.value.ai_api_base,
      model: form.value.ai_model,
    })
    const { model, latency_ms: latencyMs } = res.data || {}
    const info = [model, latencyMs != null ? `${latencyMs}ms` : ''].filter(Boolean).join(', ')
    ElMessage.success(info ? `AI 模型连接测试成功！(${info})` : 'AI 模型连接测试成功！')
  } catch (err) {
    ElMessage.error('测试失败: ' + (err.response?.data?.detail || err.message))
  } finally {
    testingAi.value = false
  }
}

onMounted(loadSettings)
</script>

<template>
  <div class="notification-settings ad-page" v-loading="loading">
    <div class="settings-shell">
      <PageHeader title="系统设置" />

      <el-alert
        v-if="loadError"
        title="系统设置未完整加载，已禁止保存以免覆盖现有配置"
        type="error"
        :closable="false"
        show-icon
        class="load-error-alert"
      >
        <template #default>
          <el-button link type="primary" @click="loadSettings">重新加载</el-button>
        </template>
      </el-alert>

      <el-tabs v-model="activeTab" class="settings-tabs">
        <!-- 通知推送 Tab -->
        <el-tab-pane label="通知推送" name="notification">
          <div class="notification-layout">
            <el-card shadow="never" class="base-url-card">
              <template #header>
                <div class="card-header">
                  <span>报告访问地址</span>
                  <span class="card-header-sub">所有通知卡片共用同一系统跳转基址</span>
                </div>
              </template>
              <el-form label-position="top" class="compact-form">
                <el-form-item label="系统访问地址">
                  <el-input
                    v-model="form.system_base_url"
                    placeholder="http://localhost:5173"
                    clearable
                    class="base-url-input"
                  >
                    <template #prefix><el-icon><Monitor /></el-icon></template>
                  </el-input>
                  <div class="form-tip">用于在飞书通知卡片中生成「查看详细报告」的跳转链接。</div>
                </el-form-item>
              </el-form>
            </el-card>

            <div class="webhook-grid">
              <el-card shadow="never" class="panel-card">
                <template #header>
                  <div class="card-header">
                    <span>UI 场景报告</span>
                    <el-tag :type="form.feishu_webhook ? 'success' : 'info'" size="small" effect="plain">
                      {{ form.feishu_webhook ? '已配置' : '未配置' }}
                    </el-tag>
                  </div>
                </template>
                <el-form label-position="top" class="webhook-card-form">
                  <el-form-item label="Webhook 地址">
                    <el-input
                      v-model="form.feishu_webhook"
                      placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/xxxxxx"
                      clearable
                    >
                      <template #prefix><el-icon><Link /></el-icon></template>
                    </el-input>
                    <div class="form-tip">定时任务执行完毕后，向此地址发送执行结果卡片。</div>
                  </el-form-item>
                  <div class="form-actions">
                    <el-button @click="handleTestUi" :loading="testingUi" :disabled="!form.feishu_webhook">发送测试消息</el-button>
                  </div>
                </el-form>
              </el-card>

              <el-card shadow="never" class="panel-card">
                <template #header>
                  <div class="card-header">
                    <span>接口自动化报告</span>
                    <el-tag :type="form.api_testing_webhook ? 'success' : 'info'" size="small" effect="plain">
                      {{ form.api_testing_webhook ? '已配置' : '未配置' }}
                    </el-tag>
                  </div>
                </template>
                <el-form label-position="top" class="webhook-card-form">
                  <el-form-item label="Webhook 地址">
                    <el-input
                      v-model="form.api_testing_webhook"
                      placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/xxxxxx"
                      clearable
                    >
                      <template #prefix><el-icon><Link /></el-icon></template>
                    </el-input>
                    <div class="form-tip">接口场景手动运行或定时任务开启通知后发送；未配置时跳过。</div>
                  </el-form-item>
                  <div class="form-actions">
                    <el-button @click="handleTestApi" :loading="testingApi" :disabled="!form.api_testing_webhook">发送测试消息</el-button>
                  </div>
                </el-form>
              </el-card>

              <el-card shadow="never" class="panel-card">
                <template #header>
                  <div class="card-header">
                    <span>智能探索报告</span>
                    <el-tag :type="form.fastbot_webhook ? 'success' : 'info'" size="small" effect="plain">
                      {{ form.fastbot_webhook ? '已配置' : '未配置' }}
                    </el-tag>
                  </div>
                </template>
                <el-form label-position="top" class="webhook-card-form">
                  <el-form-item label="Webhook 地址">
                    <el-input
                      v-model="form.fastbot_webhook"
                      placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/xxxxxx"
                      clearable
                    >
                      <template #prefix><el-icon><Link /></el-icon></template>
                    </el-input>
                    <div class="form-tip">定时探索任务完成后，自动推送探索结果卡片。</div>
                  </el-form-item>
                  <div class="form-actions">
                    <el-button @click="handleTestFb" :loading="testingFb" :disabled="!form.fastbot_webhook">发送测试消息</el-button>
                  </div>
                </el-form>
              </el-card>
            </div>

            <details class="settings-guidance">
              <summary>查看通知配置说明</summary>
              <div class="guidance-box">
                <ol>
                  <li>UI 场景报告：填写 Webhook 地址，定时任务执行完毕后自动推送执行结果卡片。</li>
                  <li>接口自动化报告：填写独立的 Webhook，场景手动运行或定时任务开启通知后推送；未配置时跳过，不会复用 UI 场景地址。</li>
                  <li>智能探索报告：填写 Webhook 地址，定时探索任务完成后自动推送探索结果卡片。</li>
                  <li>三类通知可使用相同或不同的 Webhook 地址实现分群推送，点击对应测试按钮即可验证。</li>
                </ol>
              </div>
            </details>
          </div>
        </el-tab-pane>

        <!-- AI 模型配置 Tab -->
        <el-tab-pane label="AI 模型" name="ai">
          <div class="narrow-section">
            <el-card shadow="never" class="ai-card">
              <template #header>
                <div class="card-header">
                  <span>AI 模型配置</span>
                  <el-tag type="info" size="small" effect="plain">支持 OpenAI / DeepSeek / 通义千问 等</el-tag>
                </div>
              </template>

              <el-form label-position="top" class="ai-form">
                <div class="ai-form-grid">
                  <el-form-item label="API Key" class="api-key-item">
                    <el-input
                      v-model="form.ai_api_key"
                      type="password"
                      show-password
                      placeholder="sk-xxxxxxxxxxxxxxxxxxxxxxxx"
                      clearable
                    >
                      <template #prefix><el-icon><Key /></el-icon></template>
                    </el-input>
                    <div class="form-tip">从 AI 模型服务商获取的 API 密钥，请妥善保管。</div>
                  </el-form-item>

                  <el-form-item label="API 地址 (Base URL)">
                    <el-input
                      v-model="form.ai_api_base"
                      placeholder="https://api.openai.com/v1"
                      clearable
                    >
                      <template #prefix><el-icon><Link /></el-icon></template>
                    </el-input>
                    <div class="form-tip">
                      常用地址：
                      <code>https://api.deepseek.com/v1</code> |
                      <code>https://api.openai.com/v1</code> |
                      <code>https://dashscope.aliyuncs.com/compatible-mode/v1</code>
                    </div>
                  </el-form-item>

                  <el-form-item label="模型名称">
                    <el-input
                      v-model="form.ai_model"
                      placeholder="gpt-3.5-turbo / deepseek-chat / qwen-turbo"
                      clearable
                    >
                      <template #prefix><el-icon><Cpu /></el-icon></template>
                    </el-input>
                    <div class="form-tip">填写模型标识，如 deepseek-chat、gpt-4o-mini、qwen-turbo 等。</div>
                  </el-form-item>
                </div>

                <div class="feature-setting-row ai-assist-row">
                  <div>
                    <div class="feature-name">接口自动化 AI 辅助</div>
                    <div class="feature-desc">启用响应校验建议与失败解释。仅发送必要的字段结构和脱敏摘要，建议确认后加入草稿；不会自动执行请求。</div>
                  </div>
                  <el-switch v-model="form.api_testing_ai_enabled" />
                </div>

                <div class="form-actions">
                  <el-button
                    :icon="Connection"
                    @click="handleTestAi"
                    :loading="testingAi"
                    :disabled="!form.ai_api_key"
                  >
                    测试 AI 连接
                  </el-button>
                </div>
              </el-form>
            </el-card>

            <details class="settings-guidance">
              <summary>查看 AI 配置说明</summary>
              <div class="guidance-box">
                <ol>
                  <li>配置 API Key 和模型后，可在 Fastbot 报告中使用「AI 根因分析」及在接口自动化中使用 AI 辅助能力。</li>
                  <li>支持兼容 OpenAI 协议的多种模型服务商，包括 OpenAI、DeepSeek、通义千问等。</li>
                  <li>API Key 属于敏感配置，请仅在受信任的管理环境中填写。</li>
                  <li>点击「测试 AI 连接」按钮可验证当前填写的凭据与模型是否可用。</li>
                </ol>
              </div>
            </details>
          </div>
        </el-tab-pane>

        <!-- 试验功能 Tab -->
        <el-tab-pane label="试验功能" name="features">
          <div class="narrow-section">
            <el-card shadow="never" class="feature-card">
              <el-collapse v-model="activeFeatureGroups" class="feature-groups">
                <el-collapse-item name="assets">
                  <template #title>
                    <div class="feature-group-title">
                      <div class="feature-group-heading">
                        <strong>资产治理</strong>
                        <span>降低截图、XML 和报告的磁盘占用</span>
                      </div>
                      <el-tag size="small" effect="plain" :type="assetFeatureEnabledCount ? 'primary' : 'info'">
                        {{ assetFeatureEnabledCount }}/2 已开启
                      </el-tag>
                    </div>
                  </template>
                  <div class="feature-setting-row">
                    <div>
                      <div class="feature-name">报告资产去重</div>
                      <div class="feature-desc">相同内容只保存一份，由多个任务共同引用。</div>
                    </div>
                    <el-switch v-model="form.content_addressed_assets" />
                  </div>
                  <div class="feature-setting-row">
                    <div>
                      <div class="feature-name">分层保留</div>
                      <div class="feature-desc">按 7 天、90 天和长期引用分层保留报告资产。</div>
                    </div>
                    <div class="feature-control">
                      <el-switch v-model="form.tiered_asset_retention" :disabled="!form.content_addressed_assets" />
                      <span v-if="!form.content_addressed_assets" class="dependency-reason">需先启用报告资产去重</span>
                    </div>
                  </div>
                </el-collapse-item>
                <el-collapse-item name="execution">
                  <template #title>
                    <div class="feature-group-title">
                      <div class="feature-group-heading">
                        <strong>执行加速</strong>
                        <span>按设备复用驱动连接，降低连续执行建连耗时</span>
                      </div>
                      <el-tag size="small" effect="plain" :type="form.driver_pool_enabled ? 'primary' : 'info'">
                        {{ form.driver_pool_enabled ? '1/1 已开启' : '0/1 已开启' }}
                      </el-tag>
                    </div>
                  </template>
                  <div class="feature-setting-row">
                    <div>
                      <div class="feature-name">设备驱动连接池</div>
                      <div class="feature-desc">在连续执行 UI 测试时复用已健康的设备连接（环境变量 AUTODROID_DRIVER_POOL 可覆盖此项）。</div>
                    </div>
                    <el-switch v-model="form.driver_pool_enabled" />
                  </div>
                </el-collapse-item>
              </el-collapse>
            </el-card>

            <el-collapse v-model="activeStorageGroups" class="storage-collapse">
              <el-collapse-item name="capacity">
                <template #title>
                  <div class="storage-collapse-title">
                    <div>
                      <strong>报告资产容量</strong>
                      <span>磁盘 {{ formatPercent(assetStatus?.used_percent ?? assetStatus?.disk_used_percent) }} · 可回收 {{ formatBytes(assetStatus?.reclaimable_bytes) }}</span>
                    </div>
                    <el-button link type="primary" @click.stop="loadAssetStatus">刷新</el-button>
                  </div>
                </template>
                <div class="storage-stats">
                  <div><span>单任务上限</span><strong>512 MiB</strong></div>
                  <div><span>200 页面目标</span><strong>200 MiB</strong></div>
                  <div><span>磁盘水位</span><strong>{{ formatPercent(assetStatus?.used_percent ?? assetStatus?.disk_used_percent) }}</strong></div>
                  <div><span>去重资产</span><strong>{{ formatBytes(assetStatus?.stored_bytes ?? assetStatus?.cas_bytes ?? assetStatus?.store_bytes) }}</strong></div>
                  <div><span>长期保留引用</span><strong>{{ assetStatus?.pinned_reference_count ?? assetStatus?.pinned_count ?? 0 }}</strong></div>
                  <div><span>可回收</span><strong>{{ formatBytes(assetStatus?.reclaimable_bytes) }}</strong></div>
                  <div><span>完整资产保留</span><strong>7 天</strong></div>
                  <div><span>代表资产保留</span><strong>90 天</strong></div>
                  <div><span>旧文件回滚</span><strong>14 天</strong></div>
                </div>
                <el-alert
                  v-if="assetStatus && assetStatus.can_start === false"
                  title="磁盘水位达到临界值，新的兼容性任务已暂停"
                  type="error"
                  :closable="false"
                  show-icon
                />
                <el-alert
                  v-else-if="assetStatus && ['WATCH', 'HIGH'].includes(assetStatus.pressure_level)"
                  :title="assetStatus.pressure_level === 'HIGH' ? '磁盘水位超过 90%，正在优先回收已过期资产' : '磁盘水位超过 80%，请关注报告资产增长'"
                  type="warning"
                  :closable="false"
                  show-icon
                />
              </el-collapse-item>
            </el-collapse>
          </div>
        </el-tab-pane>

        <!-- 录制定位 Tab -->
        <el-tab-pane label="录制定位" name="recording">
          <div class="narrow-section">
            <el-card shadow="never" class="feature-card recording-card">
              <template #header>
                <div class="card-header">
                  <span>录制元素定位策略</span>
                </div>
              </template>
              <div class="feature-setting-row">
                <div>
                  <div class="feature-name">启用 Resource ID 定位</div>
                  <div class="feature-desc">录制点击时允许识别元素 Resource ID。全页唯一时直接生成 ID 定位；若同 ID 存在多个元素，将自动组合 Text/Desc 消歧。</div>
                </div>
                <el-switch v-model="form.recording_enable_resource_id" />
              </div>
              <div class="feature-setting-row">
                <div>
                  <div class="feature-name">启用 ClassName 定位</div>
                  <div class="feature-desc">录制点击时允许使用控件类名（如 EditText、Button）参与消歧或作为页面唯一控件的定位器，通用布局容器不会单独作为定位。</div>
                </div>
                <el-switch v-model="form.recording_enable_class_name" />
              </div>
              <div class="feature-setting-row">
                <div>
                  <div class="feature-name">录制定位优先级</div>
                  <div class="feature-desc">语义优先更适合跨端复用与无 ID 壳应用；ID 优先适合原生 Android 或多语言/动态文案应用。</div>
                </div>
                <div class="feature-control">
                  <el-radio-group v-model="form.recording_locator_priority" size="small" :disabled="!form.recording_enable_resource_id">
                    <el-radio-button value="semantic_first">语义优先</el-radio-button>
                    <el-radio-button value="id_first">ID 优先</el-radio-button>
                  </el-radio-group>
                  <span v-if="!form.recording_enable_resource_id" class="dependency-reason">需先启用 Resource ID 定位</span>
                </div>
              </div>
            </el-card>

            <details class="settings-guidance">
              <summary>查看录制定位策略说明</summary>
              <div class="guidance-box">
                <ol>
                  <li>关闭 Resource ID 与 ClassName（默认）：保持纯语义录制（Text → Description），无合适属性时提示转为图像点击。</li>
                  <li>开启任一开关后：系统会对整页 XML 进行唯一性校验，确保不会把多个同 ID 图标误录成同一位置。</li>
                  <li>若同 ID 在页面中出现多次但文案不同，将自动生成 <code>组合定位（ID + Text）</code>，PC 端与设备端脚本均原生支持执行。</li>
                  <li>若所有属性组合在页面中均不唯一，仍会安全拦截并引导使用「图像点击」，避免回放点偏。</li>
                  <li>已有用例中的 ID / ClassName / 组合定位步骤在执行与步骤编辑器中始终可用，不受录制开关限制。</li>
                </ol>
              </div>
            </details>
          </div>
        </el-tab-pane>
      </el-tabs>

      <div class="global-actions">
        <span class="save-state" role="status">
          <span class="save-dot" :class="`is-${saveStateMeta.tone}`" aria-hidden="true" />
          {{ saveStateMeta.text }}
        </span>
        <el-button type="primary" :disabled="Boolean(loadError)" @click="handleSave" :loading="saving">保存全部配置</el-button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.notification-settings {
  flex: 1;
  width: 100%;
  height: 0;
  min-height: 0;
  padding: 0;
  box-sizing: border-box;
  overflow-x: hidden;
  overflow-y: auto;
  overscroll-behavior: contain;
  scrollbar-gutter: stable;
  background: var(--ad-bg);
}

.settings-shell {
  width: 100%;
  min-height: 100%;
  min-width: 0;
  padding: 16px 16px 0;
  display: flex;
  flex-direction: column;
  box-sizing: border-box;
  container-name: settings-shell;
  container-type: inline-size;
}

.load-error-alert {
  margin-bottom: 12px;
}

.settings-tabs {
  flex: 1;
  min-height: 0;
}

.settings-tabs :deep(.el-tabs__content),
.settings-tabs :deep(.el-tab-pane) {
  overflow: visible;
}

.settings-tabs :deep(.el-tabs__header) {
  margin-bottom: 14px;
}

.settings-tabs :deep(.el-tabs__item) {
  font-size: 13px;
  padding: 0 16px;
}

.notification-layout {
  max-width: 1160px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.narrow-section {
  max-width: 880px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.base-url-card :deep(.el-card__header),
.panel-card :deep(.el-card__header),
.ai-card :deep(.el-card__header),
.recording-card :deep(.el-card__header) {
  padding: 12px 16px;
  background: var(--ad-surface);
}

.base-url-card :deep(.el-card__body),
.panel-card :deep(.el-card__body),
.ai-card :deep(.el-card__body) {
  padding: 16px;
}

.compact-form :deep(.el-form-item:last-child) {
  margin-bottom: 0;
}

.base-url-input {
  max-width: 520px;
}

.webhook-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
  align-items: stretch;
}

.panel-card {
  min-width: 0;
  display: flex;
  flex-direction: column;
}

.panel-card :deep(.el-card__body) {
  flex: 1;
  display: flex;
  flex-direction: column;
}

.webhook-card-form {
  flex: 1;
  display: flex;
  flex-direction: column;
}

.webhook-card-form .form-actions {
  margin-top: auto;
  padding-top: 4px;
}

.card-header {
  font-weight: 600;
  font-size: 13px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.card-header-sub {
  font-size: 12px;
  font-weight: 400;
  color: var(--ad-muted);
}

.form-tip {
  font-size: 12px;
  color: var(--ad-muted);
  margin-top: 6px;
  line-height: 1.5;
}

.form-tip code {
  background: var(--ad-bg);
  padding: 1px 6px;
  border-radius: 3px;
  font-size: 12px;
  color: var(--ad-text);
}

.form-actions {
  margin-top: 12px;
  display: flex;
  gap: 12px;
}

.ai-form-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 0 20px;
}

.api-key-item {
  grid-column: 1 / -1;
}

.ai-assist-row {
  margin-top: 4px;
  border-top: 1px solid var(--ad-border);
}

.feature-card :deep(.el-card__body) {
  padding: 0 16px;
}

.feature-groups {
  border: 0;
}

.feature-groups :deep(.el-collapse-item__header) {
  min-height: 46px;
  height: auto;
  line-height: 1.3;
}

.feature-groups :deep(.el-collapse-item__content) {
  padding-bottom: 8px;
}

.feature-group-title {
  width: 100%;
  min-width: 0;
  padding-right: 12px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.feature-group-heading {
  min-width: 0;
  display: flex;
  align-items: baseline;
  gap: 12px;
}

.feature-group-heading strong {
  color: var(--ad-text);
  font-size: 13px;
}

.feature-group-heading span {
  color: var(--ad-muted);
  font-size: 12px;
  font-weight: 400;
}

.feature-setting-row {
  min-height: 50px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 24px;
  padding: 10px 0;
  border-top: 1px solid var(--el-border-color-lighter);
}

.feature-setting-row:first-child {
  border-top: 0;
}

.feature-setting-row > div {
  min-width: 0;
}

.feature-setting-row :deep(.el-switch) {
  flex-shrink: 0;
}

.feature-name {
  color: var(--ad-text);
  font-size: 13px;
  font-weight: 600;
}

.feature-desc {
  margin-top: 3px;
  color: var(--ad-muted);
  font-size: 12px;
  line-height: 1.45;
}

.feature-control {
  flex-shrink: 0;
  display: flex;
  align-items: flex-end;
  flex-direction: column;
  gap: 4px;
}

.dependency-reason {
  color: var(--ad-warning);
  font-size: 12px;
  line-height: 1.35;
  text-align: right;
  white-space: nowrap;
}

.storage-collapse {
  padding: 0 16px;
  border: 1px solid var(--ad-border);
  border-radius: var(--ad-panel-radius);
  background: var(--ad-surface);
}

.storage-collapse :deep(.el-collapse-item__header) {
  min-height: 48px;
  height: auto;
  line-height: 1.35;
}

.storage-collapse-title {
  min-width: 0;
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding-right: 12px;
}

.storage-collapse-title > div {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.storage-collapse-title strong {
  color: var(--ad-text);
  font-size: 13px;
}

.storage-collapse-title span {
  overflow: hidden;
  color: var(--ad-muted);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.storage-stats {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 1px;
  margin-bottom: 12px;
  background: var(--ad-border);
  border: 1px solid var(--ad-border);
  border-radius: var(--ad-radius);
  overflow: hidden;
}

.storage-stats > div {
  min-height: 64px;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 6px;
  background: var(--ad-surface);
}

.storage-stats span {
  color: var(--ad-muted);
  font-size: 12px;
}

.storage-stats strong {
  color: var(--ad-text);
  font-size: 16px;
  font-variant-numeric: tabular-nums;
}

.settings-guidance {
  margin: 0 0 4px;
}

.settings-guidance > summary {
  cursor: pointer;
  color: var(--ad-muted);
  font-size: 12px;
  line-height: 28px;
  user-select: none;
}

.settings-guidance > summary:hover {
  color: var(--ad-primary);
}

.guidance-box {
  margin-top: 6px;
  padding: 12px 16px;
  border: 1px solid var(--ad-border);
  border-radius: var(--ad-panel-radius);
  background: var(--ad-surface);
}

.guidance-box ol {
  margin: 0;
  padding-left: 18px;
  line-height: 1.9;
  font-size: 12px;
  color: var(--ad-text);
}

.guidance-box code {
  background: var(--ad-bg);
  padding: 1px 6px;
  border-radius: 3px;
  font-size: 12px;
}

.global-actions {
  position: sticky;
  z-index: 10;
  bottom: 0;
  margin-top: 16px;
  padding: 12px 0 16px;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  border-top: 1px solid var(--ad-border);
  background: var(--ad-bg);
}

.save-state {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: var(--ad-muted);
}

.save-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--ad-success);
}

.save-dot.is-dirty {
  background: var(--ad-warning);
}

.save-dot.is-saving {
  background: var(--ad-primary);
}

.save-dot.is-error {
  background: var(--ad-danger);
}

@container settings-shell (max-width: 1080px) {
  .webhook-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@container settings-shell (max-width: 760px) {
  .webhook-grid,
  .ai-form-grid {
    grid-template-columns: 1fr;
  }

  .storage-stats {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .feature-group-heading {
    align-items: flex-start;
    flex-direction: column;
    gap: 2px;
    padding: 6px 0;
  }

  .feature-setting-row {
    align-items: flex-start;
    gap: 12px;
  }

  .dependency-reason {
    white-space: normal;
  }
}

@media (max-width: 760px) {
  .settings-shell {
    padding: 12px 12px 0;
  }

  .card-header-sub,
  .form-tip,
  .feature-name,
  .feature-desc,
  .feature-group-heading strong,
  .feature-group-heading span,
  .storage-collapse-title strong,
  .storage-collapse-title span,
  .storage-stats span,
  .dependency-reason,
  .save-state,
  .settings-guidance > summary {
    font-size: 14px;
  }

  .settings-guidance > summary {
    min-height: 44px;
    line-height: 44px;
  }

  .feature-setting-row {
    flex-direction: column;
    align-items: stretch;
    padding: 12px 0;
  }

  .feature-control {
    align-items: flex-start;
  }

  .global-actions {
    align-items: stretch;
    flex-direction: column;
  }

  .global-actions .el-button {
    width: 100%;
    margin: 0;
  }

  .storage-collapse-title span {
    white-space: normal;
  }
}

@media (max-height: 620px) {
  .settings-shell {
    padding-top: 10px;
  }

  .settings-tabs :deep(.el-tabs__header) {
    margin-bottom: 10px;
  }

  .global-actions {
    margin-top: 8px;
    padding-top: 8px;
    padding-bottom: 8px;
  }
}
</style>
