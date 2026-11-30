import axios from 'axios'
import { normalizeError } from '@/utils/errors'
import { versionRequestConfig } from '@/utils/versionToken'
import { createSessionExpiredController, SESSION_EXPIRED_MESSAGE, TOKEN_STORAGE_KEY } from '@/utils/sessionExpiry'

export const LOGIN_NOTICE_KEY = 'autodroid.login_notice'

const api = axios.create({
    baseURL: '/api', // Proxy handles this
    timeout: 30000  // 30 seconds default
})

// 轮询类 GET 的显式短超时：闲置/劣化网络下慢请求快速失败，避免 pending XHR
// 堆积打满同域连接池把点击请求饿死。全局默认 30s 保留；这些方法可在调用处
// 用 config.timeout 覆盖（如确有更长的合法慢请求）。
const POLL_GET_TIMEOUT_MS = 8000

// 一次性大载荷 GET（报告/场景详情等首载）显式用全局 30s：8s 短超时只留给
// 真轮询，不再误伤一次性的大响应首载。
const DETAIL_GET_TIMEOUT_MS = 30000

const buildReportAssetUrl = (path) => {
    const normalized = String(path || '').trim().replace(/^\/+/, '')
    const encodedPath = normalized.split('/').map(encodeURIComponent).join('/')
    return encodedPath ? `/api/report-assets/${encodedPath}` : ''
}

// window.desktop preload bridge (Electron). Missing in pure web mode, where every
// desktop helper below degrades to a no-op / null so call sites never branch on it.
const desktopBridge = () => {
    if (typeof window === 'undefined') return null
    return window.desktop || null
}

// Manual sign-out flag: marks the saved login (loggedOut=true, autoLogin cleared) so
// auto-login stays off across restarts until the user logs in again with 自动登录.
// Bridge method is markLoggedOut (IPC desktop:mark-logged-out); when it is absent or
// fails this degrades to a silent no-op — logout is never blocked by it.
// manual=true (传参) marks the user-initiated sign-out; the flag is only ever set
// explicitly, never inferred. The preload's markLoggedOut() is zero-arg.
const markLoggedLogout = (manual = true) => {
    const bridge = desktopBridge()
    if (!bridge?.markLoggedOut || manual !== true) return Promise.resolve()
    return Promise.resolve().then(() => bridge.markLoggedOut()).catch(() => {})
}

// ===== 会话过期（401）单飞处理 =====
// 闲置劣化后在途请求会成批打回 401：无单飞门闩时每发一个 401 都弹一框、跳一次。
// 这里模块级 redirecting 单飞，只处理首个；「会话过期」处理器可注入
// （setSessionExpiredHandler，默认 ElMessageBox.confirm「登录状态已过期，请重新登录」
// → 用户点击后 router.push('/login')，用户手势内跳转绕开桌面壳吞程序化跳转）；
// 状态清理统一经 useUserStore.logout()（pinia token 与 localStorage 一并清）。
// 控制器惰性创建、清理用动态 import，避免与 useUserStore/router 形成模块环。
let sessionExpiredController = null
let sessionExpiredHandler = null

// 默认状态清理：经 useUserStore.logout() 统一清 pinia token 与 localStorage。
const clearSessionOnExpiry = async () => {
    try {
        const { useUserStore } = await import('@/stores/useUserStore')
        useUserStore().logout()
    } catch {
        try {
            localStorage.removeItem(TOKEN_STORAGE_KEY)
        } catch { /* 无可清时忽略 */ }
    }
}

const getSessionExpiredController = () => {
    if (!sessionExpiredController) {
        sessionExpiredController = createSessionExpiredController({
            // 显式传存储：控制器的「未登录不弹框」判定与请求门闩同一份 token
            storage: typeof window !== 'undefined' ? window.localStorage : null,
            handler: sessionExpiredHandler,
            logout: clearSessionOnExpiry,
        })
    }
    return sessionExpiredController
}

// 注入「会话过期」处理器（测试/自定义 UI）：只替换呈现与跳转，单飞与清理不变；
// 传非函数恢复默认弹框流程。
export const setSessionExpiredHandler = (handler) => {
    sessionExpiredHandler = typeof handler === 'function' ? handler : null
    sessionExpiredController?.setHandler(sessionExpiredHandler)
}

// 重置单飞状态与注入（测试隔离用）。
export const resetSessionExpired = () => {
    sessionExpiredHandler = null
    sessionExpiredController = null
}

// 预登录端点（登录/注册/客户端模式探测）：无 token 也照常放行。
const PRE_LOGIN_PATHS = ['/auth/token', '/auth/register', '/auth/registration-status', '/client/info']

const requestPath = (url) => String(url || '').split('?')[0].replace(/\/+$/, '') || '/'

const isPreLoginRequest = (url) => {
    return PRE_LOGIN_PATHS.includes(requestPath(url))
}

// 无 token 时的本地快速拒绝：会话已结束（401 处理/手动登出），轮询/后台请求
// 「发起前」即停，不再打网络堆积连接池；中文 message 让提示层不露英文。
const createSessionExpiredAbort = (config) => {
    const error = new Error(SESSION_EXPIRED_MESSAGE)
    error.code = 'ERR_SESSION_EXPIRED'
    error.sessionExpired = true
    error.config = config
    return error
}

// Request interceptor
api.interceptors.request.use(
    (config) => {
        // Axios runs request interceptors asynchronously. The store has already
        // cleared localStorage by then, so this local revocation request keeps
        // the token captured at logout and can also revoke an expired session.
        if (config.localSessionLogout === true
            && String(config.method).toLowerCase() === 'post'
            && requestPath(config.url) === '/client/session/logout') return config
        const token = localStorage.getItem('token')
        if (token) {
            config.headers ||= {}
            config.headers.Authorization = `Bearer ${token}`
        } else if (!isPreLoginRequest(config.url)) {
            // 401/登出后 token 已清：发起前本地拒绝，轮询自动静默停止
            throw createSessionExpiredAbort(config)
        }
        return config
    },
    (error) => {
        return Promise.reject(error)
    }
)

// Response interceptor
api.interceptors.response.use(
    (response) => {
        return response
    },
    (error) => {
        // Every failure leaves here with Chinese `message` and `data.detail`,
        // so call sites that print either never show axios/English text.
        normalizeError(error)
        if (error.response && error.response.status === 401 && !error.config?.silent401) {
            // 会话过期：单飞处理（弹框 + useUserStore.logout() 清态 + 确认后
            // router.push('/login')），不再 window.location.href 硬跳（桌面壳
            // 会吞跳转且无单飞时连环跳）；未登录时处理器静默放行。
            // silent401（路由守卫取 userInfo 的请求）不弹框：由守卫静默收口
            // /login，弹框只服务会话中途的后台 401（取消=留在当前页仍有效）。
            getSessionExpiredController().handleSessionExpired()
        }
        return Promise.reject(error)
    }
)

const IMAGE_MATCHER_UPGRADE_MESSAGE = '请升级桌面客户端以使用高精度图像功能'
const RUN_START_TIMEOUT_MS = 60000
let imageClientInfoPromise = null
let executionSessionRevision = 0
let capabilitySession = null
let executionSessionToken = null
const executionSessionKey = () => {
    let token = ''
    try { token = localStorage.getItem('token') || '' } catch { /* test / SSR */ }
    if (token !== executionSessionToken) {
        executionSessionToken = token
        executionSessionRevision += 1
    }
    return String(executionSessionRevision)
}
const imageMatcherSupported = info => {
    const capability = info?.image_matcher
    return capability?.version === 'strict-v1' && capability.profiles?.includes('adaptive-v2') && capability.descriptor_versions?.includes(1) && capability.validated === true
        && capability.preview === true && capability.metadata === true
}
const imageClientInfo = () => {
    const session = executionSessionKey()
    if (session !== capabilitySession) {
        imageClientInfoPromise = null
        capabilitySession = session
    }
    if (!imageClientInfoPromise) {
        imageClientInfoPromise = api.get('/client/info', { silent401: true }).then(response => response?.data || {}).catch(error => {
            if (error.response?.status === 404 && !desktopBridge()) return { clientMode: false }
            imageClientInfoPromise = null
            throw new Error(error.response?.status === 404 ? IMAGE_MATCHER_UPGRADE_MESSAGE : '无法确认图像匹配能力，请检查桌面客户端连接后重试')
        })
    }
    return imageClientInfoPromise
}
const executionCapabilities = async (options = {}) => {
    if (options.refresh) imageClientInfoPromise = null
    return imageClientInfo()
}
const launchRequestConfig = async launch => {
    const config = { timeout: RUN_START_TIMEOUT_MS }
    if (!launch?.requestId) return config
    const info = await imageClientInfo()
    if (info.clientMode !== true || info.launch_idempotency !== true || info.engine_instance_id !== launch.engineInstanceId) {
        throw new Error('桌面引擎已变化，请查看原执行记录后再运行')
    }
    config.headers = { 'Idempotency-Key': launch.requestId, 'X-AutoDroid-Engine-Instance': launch.engineInstanceId }
    return config
}
const assertImageMatcher = async () => {
    const info = await imageClientInfo()
    if (info.clientMode === true && !imageMatcherSupported(info)) throw new Error(IMAGE_MATCHER_UPGRADE_MESSAGE)
}
const imageSteps = value => Array.isArray(value) ? value : Array.isArray(value?.items) ? value.items : null
const requiresImageMatcher = action => ['click_image', 'assert_image'].includes(String(action || '').toLowerCase())
const containsImageAction = steps => steps.some(step => requiresImageMatcher(step?.action))
const assertCaseImageMatcher = async id => {
    const info = await imageClientInfo()
    if (info.clientMode !== true || imageMatcherSupported(info)) return
    let steps
    try { steps = imageSteps((await api.get(`/cases/${id}/steps`)).data) } catch { /* legacy case below */ }
    if (!steps) {
        const entity = (await api.get(`/cases/${id}`)).data
        steps = imageSteps(entity?.steps)
    }
    if (!steps || containsImageAction(steps)) throw new Error(IMAGE_MATCHER_UPGRADE_MESSAGE)
}
const assertScenarioImageMatcher = async id => {
    const info = await imageClientInfo()
    if (info.clientMode !== true || imageMatcherSupported(info)) return
    const steps = imageSteps((await api.get(`/scenarios/${id}/steps`)).data)
    if (!steps || steps.some(step => !step?.case_id)) throw new Error(IMAGE_MATCHER_UPGRADE_MESSAGE)
    await Promise.all([...new Set(steps.map(step => step.case_id))].map(assertCaseImageMatcher))
}

export default {
    ensureImageMatcher: assertImageMatcher,
    ensureCaseExecutionAllowed: assertCaseImageMatcher,
    ensureScenarioExecutionAllowed: assertScenarioImageMatcher,
    getExecutionCapabilities: executionCapabilities,
    getExecutionSessionKey: executionSessionKey,
    // Typed, device-independent HTTP automation. Uses the same auth interceptors.
    apiTesting: {
        // 一次性 GET（详情/首载大载荷）：默认全局 30s；真轮询调用处显式传
        // pollRequestConfig() 用 8s 短超时（8s 只留给真轮询）
        get: (path, params, config) => api.get(`/api-testing${path}`, { timeout: DETAIL_GET_TIMEOUT_MS, params, ...config }),
        post: (path, data, config) => api.post(`/api-testing${path}`, data, config),
        put: (path, data) => api.put(`/api-testing${path}`, data),
        patch: (path, data) => api.patch(`/api-testing${path}`, data),
        delete: path => api.delete(`/api-testing${path}`),
        download: id => api.get(`/api-testing/runs/${id}/download`, { responseType: 'blob' }),
        batchDeleteRuns: runIds => api.post('/api-testing/runs/batch-delete', { run_ids: runIds }),
        rerunRun: (id, data = {}) => api.post(`/api-testing/runs/${id}/rerun`, data),
    },
    // Auth
    // options.server: 客户端（桌面引擎）模式下的上游服务器地址，随 X-AutoDroid-Server
    // 头交给本地引擎归一化后反代；纯 Web 模式不传该头，行为不变。
    login(data, options = {}) {
        executionSessionRevision += 1
        imageClientInfoPromise = null
        const config = {}
        const server = typeof options?.server === 'string' ? options.server.trim() : ''
        if (server) config.headers = { 'X-AutoDroid-Server': server }
        return api.post('/auth/token', data, config)
    },
    register(data) {
        return api.post('/auth/register', data)
    },
    getRegistrationStatus() {
        return api.get('/auth/registration-status')
    },
    // config.silent401：该请求的 401 不触发「会话过期」弹框（路由守卫静默收口用）
    getUserInfo(config = {}) {
        return api.get('/auth/users/me', config)
    },
    changePassword(data) {
        return api.put('/auth/password', data)
    },

    // Desktop client (local engine): GET /api/client/info returns 200 with
    // {clientMode:true,...} only in the local engine; 404/transport failure = web mode.
    getClientInfo() {
        return api.get('/client/info')
    },
    // Saved login (window.desktop preload). Returns null when absent or unbridged.
    getSavedLogin() {
        const bridge = desktopBridge()
        return bridge?.getSavedLogin ? Promise.resolve(bridge.getSavedLogin()) : Promise.resolve(null)
    },
    // data=null clears the saved login; password is only handed to the preload,
    // which encrypts it with safeStorage before anything touches disk.
    saveLogin(data) {
        const bridge = desktopBridge()
        return bridge?.saveLogin ? Promise.resolve(bridge.saveLogin(data)) : Promise.resolve()
    },
    // Manual sign-out flag → bridge markLoggedOut (IPC desktop:mark-logged-out).
    // Silent no-op when the bridge method is missing or fails (see markLoggedLogout).
    markLoggedLogout,
    // Alias for the `api.markLoggedOut()` spelling; same behavior.
    markLoggedOut: markLoggedLogout,

    // Cases
    getTestCases(params) {
        return api.get('/cases/', { params })
    },
    getTestCase(id) {
        return api.get(`/cases/${id}`)
    },
    createTestCase(data) {
        return api.post('/cases/', data)
    },
    async runTestCase(id, launch) {
        await assertCaseImageMatcher(id)
        // Sync run (deprecated for long runs but kept for simple ones)
        return api.post(`/cases/${id}/run`, null, await launchRequestConfig(launch))
    },
    async runTestCaseAsync(id, envId, deviceSerial, launch) {
        await assertCaseImageMatcher(id)
        let qs = []
        if (envId) qs.push(`env_id=${envId}`)
        if (deviceSerial) qs.push(`device_serial=${deviceSerial}`)
        const qsStr = qs.length ? `?${qs.join('&')}` : ''
        return api.post(`/cases/${id}/run${qsStr}`, null, await launchRequestConfig(launch))
    },
    async runTestCaseBatch(id, envId, deviceSerials, launch) {
        await assertCaseImageMatcher(id)
        return api.post(`/cases/${id}/run-batch`, {
            env_id: envId || null,
            device_serials: Array.isArray(deviceSerials) ? deviceSerials : (deviceSerials ? [deviceSerials] : [])
        }, await launchRequestConfig(launch))
    },
    async precheckTestCase(id, envId, deviceSerial) {
        await assertCaseImageMatcher(id)
        let qs = []
        if (envId) qs.push(`env_id=${envId}`)
        if (deviceSerial) qs.push(`device_serial=${deviceSerial}`)
        const qsStr = qs.length ? `?${qs.join('&')}` : ''
        return api.get(`/cases/${id}/precheck${qsStr}`)
    },
    deleteTestCase(id) {
        return api.delete(`/cases/${id}`)
    },
    duplicateTestCase(id) {
        return api.post(`/cases/${id}/duplicate`)
    },
    updateTestCase(id, data) {
        return api.put(`/cases/${id}`, data)
    },
    getCaseStandardSteps(id) {
        return api.get(`/cases/${id}/steps`)
    },
    // 步骤全量替换带乐观锁令牌（If-Match + version/expected_updated_at），
    // 并发修改服务端返回 409，调用方提示刷新重拉而不是静默覆盖。
    replaceCaseStandardSteps(id, steps, versionState = null) {
        return api.put(`/cases/${id}/steps`, steps, versionRequestConfig(versionState))
    },

    // Folders
    getFolderTree() {
        return api.get('/folders/tree')
    },
    createFolder(data) {
        return api.post('/folders/', data)
    },
    renameFolder(id, data) {
        return api.put(`/folders/${id}`, data)
    },
    deleteFolder(id) {
        return api.delete(`/folders/${id}`)
    },
    moveCase(caseId, folderId) {
        return api.patch(`/folders/move-case/${caseId}`, { folder_id: folderId })
    },

    // Scenario Folders
    getScenarioFolderTree() {
        return api.get('/scenario-folders/tree')
    },
    createScenarioFolder(data) {
        return api.post('/scenario-folders/', data)
    },
    renameScenarioFolder(id, data) {
        return api.put(`/scenario-folders/${id}`, data)
    },
    deleteScenarioFolder(id) {
        return api.delete(`/scenario-folders/${id}`)
    },
    moveScenario(scenarioId, folderId) {
        return api.patch(`/scenario-folders/move-scenario/${scenarioId}`, { folder_id: folderId })
    },

    // Device
    getDeviceDump(serial, options = {}) {
        const signal = options?.signal
        const params = {}
        if (serial) params.serial = serial
        if (Object.prototype.hasOwnProperty.call(options, 'includeDeviceInfo')) {
            params.include_device_info = options.includeDeviceInfo
        }
        if (Object.prototype.hasOwnProperty.call(options, 'includeHierarchy')) {
            params.include_hierarchy = options.includeHierarchy
        }
        if (Object.prototype.hasOwnProperty.call(options, 'includeScreenshot')) {
            params.include_screenshot = options.includeScreenshot
        }
        const requestConfig = { params }
        if (signal) {
            requestConfig.signal = signal
        }
        return api.get('/device/dump', requestConfig)
    },
    inspectDevice(x, y, serial) {
        const query = serial ? `&serial=${serial}` : ''
        return api.post(`/device/inspect?x=${x}&y=${y}${query}`)
    },
    interactDevice(x, y, operation, xml_dump, action_data, serial, record_step = true, include_screenshot = true, locator_config = null) {
        const payload = { x, y, operation, xml_dump, action_data, device_serial: serial, record_step, include_screenshot }
        if (locator_config && typeof locator_config === 'object') {
            payload.locator_config = locator_config
        }
        return api.post('/device/interact', payload)
    },
    async executeStep(step) {
        if (requiresImageMatcher(step?.step?.action)) await assertImageMatcher()
        return api.post('/device/execute_step', step)
    },
    async cropTemplate(screenshot_base64, x1, y1, x2, y2) {
        await assertImageMatcher()
        return api.post('/device/crop_template', { screenshot_base64, x1, y1, x2, y2 })
    },
    async matchImage(payload) {
        await assertImageMatcher()
        return api.post('/device/match_image', payload)
    },

    getScenarios(params) {
        return api.get('/scenarios/', { params })
    },
    createScenario(data) {
        return api.post('/scenarios/', data)
    },
    getScenario(id) {
        return api.get(`/scenarios/${id}`)
    },
    getScenarioSteps(id) {
        return api.get(`/scenarios/${id}/steps`)
    },
    // 场景步骤替换与用例步骤同一乐观锁契约（versionState 见 utils/versionToken.js）。
    updateScenarioSteps(id, steps, versionState = null) {
        return api.post(`/scenarios/${id}/steps`, steps, versionRequestConfig(versionState))
    },
    updateScenario(id, data) {
        return api.put(`/scenarios/${id}`, data)
    },
    deleteScenario(id) {
        return api.delete(`/scenarios/${id}`)
    },
    async runScenario(id, envId, deviceSerials, launch) {
        await assertScenarioImageMatcher(id)
        return api.post(`/scenarios/${id}/run`, {
            env_id: envId || null,
            device_serials: Array.isArray(deviceSerials) ? deviceSerials : (deviceSerials ? [deviceSerials] : [])
        }, await launchRequestConfig(launch))
    },
    async precheckScenario(id, envId, deviceSerial) {
        await assertScenarioImageMatcher(id)
        let qs = []
        if (envId) qs.push(`env_id=${envId}`)
        if (deviceSerial) qs.push(`device_serial=${deviceSerial}`)
        const qsStr = qs.length ? `?${qs.join('&')}` : ''
        return api.get(`/scenarios/${id}/precheck${qsStr}`)
    },

    // Scrcpy 设备流
    getDevices(config = {}) {
        return api.get('/stream/devices', { timeout: POLL_GET_TIMEOUT_MS, ...config })
    },
    getDevice(serial) {
        return api.get(`/stream/devices/${serial}`)
    },
    reconnectDeviceStream(serial) {
        return api.post(`/stream/devices/${serial}/reconnect`)
    },
    getStreamProfile(serial) {
        return api.get(`/stream/devices/${serial}/stream-profile`)
    },
    setStreamProfile(serial, profile) {
        return api.post(`/stream/devices/${serial}/stream-profile`, { profile })
    },
    sendTouch(serial, action, x, y, options = {}) {
        const payload = { action, x, y }
        if (options.method) {
            payload.method = options.method
        }
        return api.post(`/stream/devices/${serial}/touch`, payload)
    },

    // Reports
    getReports(params, config = {}) {
        return api.get('/reports/executions', { params, ...config })
    },
    getReport(id) {
        return api.get(`/reports/executions/${id}`)
    },
    getReportDownloadUrl(id) {
        return `/api/reports/executions/${id}/download`
    },
    getReportAssetUrl(path) {
        return buildReportAssetUrl(path)
    },
    getDashboardStats() {
        return api.get('/reports/dashboard/stats')
    },
    getFlakyAnalysis(params) {
        return api.get('/reports/flaky', { params })
    },
    compareExecutions(baseId, targetId) {
        return api.get('/reports/executions/compare', { params: { base_id: baseId, target_id: targetId } })
    },
    getDashboardOverview(params, config = {}) {
        return api.get('/reports/dashboard/overview', { timeout: POLL_GET_TIMEOUT_MS, params, ...config })
    },
    deleteExecution(id) {
        return api.delete(`/reports/executions/${id}`)
    },
    deleteBatch(batchId) {
        return api.delete(`/reports/batch/${batchId}`)
    },
    batchDeleteReports(payload) {
        return api.post('/reports/batch-delete', payload)
    },
    cancelRun(data) {
        return api.post('/runs/cancel', data)
    },
    getActiveRuns(kind, targetId, config = {}) {
        return api.get('/runs/active', { timeout: POLL_GET_TIMEOUT_MS, params: { kind, target_id: targetId }, ...config })
    },
    // Limiter (执行限流/排队)
    getLimiterStats() {
        return api.get('/limiter/stats')
    },

    // Tasks (定时任务)
    getTasks(params) {
        return api.get('/tasks/', { params })
    },
    createTask(data) {
        return api.post('/tasks/', data)
    },
    updateTask(id, data) {
        return api.put(`/tasks/${id}`, data)
    },
    toggleTask(id) {
        return api.patch(`/tasks/${id}/toggle`)
    },
    deleteTask(id) {
        return api.delete(`/tasks/${id}`)
    },

    // Settings (系统配置)
    getSettings() {
        return api.get('/settings/')
    },
    getFeatureFlags() {
        return api.get('/settings/feature-flags')
    },
    getRecordingLocatorConfig() {
        return api.get('/settings/recording-locator')
    },
    getAssetStorageStatus() {
        return api.get('/assets/status')
    },
    saveSettings(items) {
        return api.post('/settings/', items)
    },
    sendTestNotification(webhookUrl) {
        return api.post('/settings/test-notification', { webhook_url: webhookUrl })
    },

    // API Tokens (CI 集成机器凭证)
    getApiTokens(params) {
        return api.get('/tokens/', { params })
    },
    createApiToken(name) {
        return api.post('/tokens/', { name })
    },
    revokeApiToken(id) {
        return api.delete(`/tokens/${id}`)
    },

    // Admin (用户管理)
    getAdminRegistrationSettings() {
        return api.get('/admin/registration-settings')
    },
    updateAdminRegistrationSettings(allowRegistration) {
        return api.put('/admin/registration-settings', { allow_registration: allowRegistration })
    },
    getAdminUsers(params) {
        return api.get('/admin/users', { params })
    },
    createAdminUser(data) {
        return api.post('/admin/users', data)
    },
    updateAdminUserStatus(id, isActive) {
        return api.patch(`/admin/users/${id}/status`, { is_active: isActive })
    },

    // Fastbot (性能测试)
    getFastbotTasks(params, config = {}) {
        return api.get('/fastbot/tasks', { timeout: POLL_GET_TIMEOUT_MS, params, ...config })
    },
    getFastbotTask(id, config = {}) {
        return api.get(`/fastbot/tasks/${id}`, { timeout: DETAIL_GET_TIMEOUT_MS, ...config })
    },
    deleteFastbotTask(id) {
        return api.delete(`/fastbot/tasks/${id}`)
    },
    batchDeleteFastbotTasks(taskIds) {
        return api.post('/fastbot/tasks/batch-delete', { task_ids: taskIds })
    },
    stopFastbotTask(taskId) {
        return api.post(`/fastbot/tasks/${taskId}/stop`)
    },
    runFastbot(data) {
        return api.post('/fastbot/run', data)
    },
    getFastbotReport(taskId, config = {}) {
        return api.get(`/fastbot/reports/${taskId}`, { timeout: DETAIL_GET_TIMEOUT_MS, ...config })
    },
    getFastbotReplay(taskId, filename) {
        return api.get(`/fastbot/replays/${taskId}/${encodeURIComponent(filename)}`, {
            responseType: 'blob',
            timeout: 120000,
        })
    },
    getFluencySessions(params, config = {}) {
        return api.get('/fastbot/fluency/sessions', { timeout: POLL_GET_TIMEOUT_MS, params, ...config })
    },
    getStartupTasks(params, config = {}) {
        return api.get('/fastbot/startup/tasks', { timeout: POLL_GET_TIMEOUT_MS, params, ...config })
    },
    getStartupDevices(config = {}) {
        return api.get('/fastbot/startup/devices', { timeout: DETAIL_GET_TIMEOUT_MS, ...config })
    },
    getStartupLocalResults(config = {}) {
        return api.get('/fastbot/startup/local-results', { timeout: POLL_GET_TIMEOUT_MS, ...config })
    },
    runStartupTest(data) {
        return api.post('/fastbot/startup/run', data)
    },
    logoutClientSession(token) {
        const sessionToken = token ?? localStorage.getItem('token')
        return api.post('/client/session/logout', {}, {
            timeout: 5000,
            silent401: true,
            localSessionLogout: true,
            headers: sessionToken ? { Authorization: `Bearer ${sessionToken}` } : {},
        })
    },
    stopStartupTask(taskId) {
        return api.post(`/fastbot/startup/tasks/${taskId}/stop`)
    },
    startFluencySession(data) {
        return api.post('/fastbot/fluency/start', data)
    },
    addFluencyMarker(taskId, data) {
        return api.post(`/fastbot/fluency/${taskId}/markers`, data)
    },
    stopFluencySession(taskId) {
        return api.post(`/fastbot/fluency/${taskId}/stop`)
    },
    analyzeFastbotTrace(taskId, data) {
        return api.post(`/fastbot/reports/${taskId}/trace_ai_summary`, data, { timeout: 120000 })
    },
    getFastbotDevices(params) {
        return api.get('/fastbot/devices', params ? { params } : undefined)
    },

    // Compatibility (视觉兼容性)
    getCompatPageSets() {
        return api.get('/compatibility/page-sets')
    },
    createCompatPageSet(data) {
        return api.post('/compatibility/page-sets', data)
    },
    updateCompatPageSet(id, data) {
        return api.put(`/compatibility/page-sets/${id}`, data)
    },
    deleteCompatPageSet(id) {
        return api.delete(`/compatibility/page-sets/${id}`)
    },
    getCompatibilityRuns(params, config = {}) {
        return api.get('/compatibility/runs', { timeout: POLL_GET_TIMEOUT_MS, params, ...config })
    },
    createCompatibilityRun(data) {
        return api.post('/compatibility/runs', data)
    },
    getCompatibilityRun(id, config = {}) {
        // 报告详情一次性大载荷：全局 30s（8s 只留给真轮询）
        return api.get(`/compatibility/runs/${id}`, { timeout: DETAIL_GET_TIMEOUT_MS, ...config })
    },
    getCompatibilityPageDiff(runId, pageResultId) {
        return api.get(`/compatibility/runs/${runId}/pages/${pageResultId}/diff`, {
            timeout: 60000,
        })
    },
    deleteCompatibilityRun(id) {
        return api.delete(`/compatibility/runs/${id}`)
    },
    batchDeleteCompatibilityRuns(runIds) {
        return api.post('/compatibility/runs/batch-delete', { run_ids: runIds })
    },
    cancelCompatibilityRun(id) {
        return api.post(`/compatibility/runs/${id}/cancel`)
    },

    getAsset(assetId, responseType = 'blob', options = {}) {
        if (assetId === null || assetId === undefined || assetId === '') {
            return Promise.reject(new Error('资产 ID 无效'))
        }
        const headers = { ...(options.headers || {}) }
        if (options.range) headers.Range = options.range
        return api.get(`/assets/${encodeURIComponent(String(assetId))}`, {
            responseType,
            timeout: options.timeout || 60000,
            headers,
        })
    },

    // Log Analysis (AI 智能分析)
    analyzeLog(data) {
        return api.post('/fastbot/analyze_log', data, { timeout: 120000 })
    },

    // AI 连接测试（轻量探针，秒级返回 { success, model, latency_ms }）
    testAiConnection(data) {
        return api.post('/ai/test-connection', data, { timeout: 30000 })
    },

    // Device Management (设备管理)
    getDeviceList(options = {}) {
        const params = {}
        if (Object.prototype.hasOwnProperty.call(options, 'refreshIosWda')) {
            params.refresh_ios_wda = options.refreshIosWda
        }
        // 设备列表是 2s 级轮询目标：默认短超时，options.timeout 可覆盖
        return api.get('/devices/', {
            timeout: options.timeout ?? POLL_GET_TIMEOUT_MS,
            params
        })
    },
    syncDevices() {
        return api.post('/devices/sync')
    },
    bindAppDevice(serial, physicalSerial) {
        return api.post(`/devices/${encodeURIComponent(serial)}/app-binding`, { physical_serial: physicalSerial || null })
    },
    getDeviceScreenshot(serial) {
        return api.get(`/devices/${serial}/screenshot`, { timeout: 30000 })
    },
    unlockDevice(serial) {
        return api.post(`/devices/${serial}/unlock`)
    },
    stopDeviceExecution(serial) {
        return api.post(`/devices/${serial}/unlock`)
    },
    rebootDevice(serial) {
        return api.post(`/devices/${serial}/reboot`)
    },
    checkDeviceWda(serial) {
        return api.post(`/devices/${serial}/wda/check`)
    },
    enableDeviceWireless(serial, payload = {}) {
        return api.post(`/devices/${serial}/wireless/enable`, payload)
    },
    disableDeviceWireless(serial) {
        return api.post(`/devices/${serial}/wireless/disable`)
    },
    renameDevice(serial, customName) {
        return api.put(`/devices/${serial}/name`, { custom_name: customName })
    },
    deleteDevice(serial) {
        return api.delete(`/devices/${serial}`)
    },
    getDeviceTransportMetrics(serial) {
        return api.get(`/devices/${serial}/transport-metrics`)
    },

    // App Packages (包管理)
    getPackages(params) {
        return api.get('/packages/', { params })
    },
    createPackageUploadSession(data) {
        return api.post('/packages/upload-sessions', data)
    },
    uploadPackageChunk(uploadId, index, formData, config = {}) {
        return api.post(`/packages/upload-sessions/${uploadId}/chunks/${index}`, formData, {
            timeout: 300000,
            ...config,
            headers: {
                ...(config.headers || {}),
                'Content-Type': 'multipart/form-data'
            }
        })
    },
    completePackageUpload(uploadId) {
        return api.post(`/packages/upload-sessions/${uploadId}/complete`, null, { timeout: 300000 })
    },
    cancelPackageUpload(uploadId) {
        return api.delete(`/packages/upload-sessions/${uploadId}`)
    },
    deletePackage(id) {
        return api.delete(`/packages/${id}`)
    },
    // 只改「更新提示」（changelog）：客户端检查更新弹窗展示的文案，改文案不必重传安装包
    updatePackage(id, data) {
        return api.patch(`/packages/${id}`, data)
    },
    getPackageDownloadUrl(id) {
        return `/api/packages/${id}/download`
    },
    installPackage(id, serial) {
        return api.post(`/packages/${id}/install`, { serial }, { timeout: 480000 })
    },

    // Environments (全局变量库)
    getEnvironments() {
        return api.get('/environments/')
    },
    createEnvironment(data) {
        return api.post('/environments/', data)
    },
    updateEnvironment(id, data) {
        return api.put(`/environments/${id}`, data)
    },
    deleteEnvironment(id) {
        return api.delete(`/environments/${id}`)
    },
    getVariables(envId) {
        return api.get(`/environments/${envId}/variables`)
    },
    createVariable(envId, data) {
        return api.post(`/environments/${envId}/variables`, data)
    },
    updateVariable(varId, data) {
        return api.put(`/environments/variables/${varId}`, data)
    },
    deleteVariable(varId) {
        return api.delete(`/environments/variables/${varId}`)
    },

    // AI (NL2Script) - 自然语言生成测试步骤
    generateAISteps(text) {
        return api.post('/ai/generate-steps', { text }, { timeout: 120000 })
    }
}
