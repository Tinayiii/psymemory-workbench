import Schema from '@deepseek-ai/schemastery'
import { ConversationCaptureCoordinator } from './conversation-capture.js'
import { MissingRuntimeComponentError, RuntimeError, SidecarRuntime, validateFrameRequest } from './runtime.js'
import { registerWriteTools } from './tools.js'
import { WriteTaskRetryCoordinator } from './write-task-retry.js'

export const name = 'psy-memory-dsh-workbench'
export const inject = ['connection', 'sessions', 'tools']
export const Config = Schema.object({
  root: Schema.string().required(),
  runtimeDir: Schema.string().default(''),
  projectRoot: Schema.string().default(''),
  pythonCommand: Schema.string().default('python'),
  startupTimeoutMs: Schema.number().min(1000).max(60000).default(15000),
})

function json(payload, status = 200) {
  return Response.json(payload, {
    status,
    headers: {
      'cache-control': 'no-store',
      'content-security-policy': "default-src 'none'; frame-ancestors 'none'",
    },
  })
}

export function startupFailure(error) {
  if (error instanceof MissingRuntimeComponentError) {
    const supported = process.platform === 'win32' && process.arch === 'x64'
    return {
      error_code: 'runtime_component_missing',
      error: supported ? '未找到当前版本的 PsyMemory 运行组件。' : '当前系统缺少可用的 PsyMemory 运行组件。',
      suggestion: supported
        ? '从工作台的同一发行版本获取 Windows x64 运行组件 ZIP 和 install-runtime.ps1，按安装说明使用 SHA-256 校验并安装，然后点击「重试」。'
        : '当前预构建组件适用于 Windows x64。请在该平台安装同版本工作台和运行组件。',
    }
  }
  if (error instanceof RuntimeError && error.status === 403) {
    return {
      error_code: 'runtime_access_denied',
      error: 'DSH 拒绝了本次启动请求。',
      suggestion: '请在 DSH Desktop 左侧的工作台列表重新打开 PsyMemory，再点击「重试」。',
    }
  }
  if (error instanceof RuntimeError && error.status === 409) {
    return {
      error_code: 'runtime_origin_conflict',
      error: 'PsyMemory 已从另一个 DSH 入口启动。',
      suggestion: '请回到原来的 DSH 入口打开 PsyMemory。若需要切换入口，先重启当前运行 PsyMemory 的 Harness，再从目标入口打开。',
    }
  }
  const detail = String(error?.message ?? '')
  if (/safe01|schema_fingerprint|write.fence|migration|backup/i.test(detail)) {
    return {
      error_code: 'database_upgrade_failed',
      error: '记忆库升级或备份校验失败。',
      suggestion: '保留现有记忆库和备份文件，查看本机服务日志中的数据库错误，修复后点击「重试」。',
    }
  }
  if (/timed out/i.test(detail)) {
    return {
      error_code: 'startup_timeout',
      error: '本机记忆服务启动超时。',
      suggestion: '点击「重试」再启动一次。若仍超时，请查看 DSH 插件日志里的 PsyMemory 启动记录。',
    }
  }
  if (/could not start/i.test(detail)) {
    return {
      error_code: 'python_start_failed',
      error: '无法启动本机 Python 服务。',
      suggestion: '请确认同版本运行组件安装完整。若使用自定义 Python，检查插件配置里的 Python 路径与项目目录，再点击「重试」。',
    }
  }
  return {
    error_code: 'runtime_unavailable',
    error: '本机记忆服务启动失败。',
    suggestion: '请查看 DSH 插件日志中的 PsyMemory 启动错误，排查后点击「重试」。',
  }
}

export function apply(ctx, config) {
  const runtime = new SidecarRuntime({ ...config, logger: ctx.logger })
  const capture = new ConversationCaptureCoordinator(runtime, { logger: ctx.logger })
  const retries = new WriteTaskRetryCoordinator(runtime)
  ctx.effect(() => () => runtime.dispose())
  registerWriteTools(ctx, capture, null, retries)
  ctx.connection.fetch.register({
    path: '/api/psy-memory-dsh/runtime',
    methods: ['POST'],
    requestBody: 'buffered',
    async fetch(request) {
      try {
        const frameOrigin = validateFrameRequest(request)
        return json(await runtime.ensure(frameOrigin))
      } catch (error) {
        const status = error instanceof RuntimeError ? error.status : 503
        ctx.logger?.warn?.('PsyMemory runtime request failed: %s', error?.message ?? error)
        return json({ status: 'error', ...startupFailure(error) }, status)
      }
    },
  })
}
