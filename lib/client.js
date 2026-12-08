window.__ModuleLoader__.load({
  id: 'psy-memory-dsh-workbench',
  factory: (require) => {
    const React = require('react')
    const h = React.createElement
    const API = '/api/psy-memory-dsh/runtime'
    const NATIVE_FRAME_ORIGIN = 'dsh-desktop://harness'
    const FRAME_ORIGIN_HEADER = 'x-psy-memory-frame-origin'
    const STARTUP_FAILED = 'PsyMemory 本地工作台暂时无法启动。'
    const RECONNECT = '请确认 DSH Harness 正在运行，然后点击「重试」。若仍失败，请查看 DSH 插件日志中的 PsyMemory 启动记录。'

    class RuntimeStartError extends Error {
      constructor(message, suggestion) {
        super(message)
        this.suggestion = suggestion
      }
    }

    function parseLaunchUrl(value) {
      if (typeof value !== 'string') return null
      try {
        return new URL(value)
      } catch {
        return null
      }
    }

    function runtimeHeaders() {
      const headers = { 'content-type': 'application/json' }
      try {
        const page = new URL(location.href)
        if (page.protocol === 'dsh-desktop:' && page.host === 'harness' && !page.username && !page.password) {
          headers[FRAME_ORIGIN_HEADER] = NATIVE_FRAME_ORIGIN
        }
      } catch {}
      return headers
    }

    const toolbarCss = `
      .psymemory-panel-toolbar[data-dsh-compact-toolbar] {
        position: sticky;
        top: 0;
        z-index: 1;
      }
      @container psymemory-toolbar (max-width: 240px) {
        .psymemory-panel-status { display: none; }
      }
    `

    const styles = {
      root: { flex: 1, height: '100%', minHeight: 0, minWidth: 0, display: 'flex', flexDirection: 'column', background: '#07090d' },
      toolbar: { display: 'flex', alignItems: 'center', flexShrink: 0, width: '100%', boxSizing: 'border-box', containerType: 'inline-size', containerName: 'psymemory-toolbar', borderBottom: '1px solid rgba(255, 255, 255, 0.1)', background: '#101319' },
      toolbarContent: { display: 'flex', alignItems: 'center', flex: 1, minWidth: 0, marginInline: 16, gap: 12, lineHeight: '24px' },
      title: { fontSize: 15, fontWeight: 650, color: '#eef1f5', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
      status: { marginLeft: 'auto', flexShrink: 0, fontSize: 12, color: '#9ba4b1' },
      button: { flexShrink: 0, border: '1px solid rgba(255, 255, 255, 0.2)', borderRadius: 7, padding: '6px 10px', background: '#1a1f28', color: '#eef1f5', cursor: 'pointer' },
      frame: { flex: 1, minHeight: 0, width: '100%', border: 0, background: '#07090d' },
      empty: { flex: 1, minHeight: 0, display: 'grid', placeItems: 'center', padding: 24, color: '#9ba4b1', textAlign: 'center' },
      startupError: { display: 'grid', gap: 8, maxWidth: 520, lineHeight: 1.5 },
      errorTitle: { color: '#eef1f5' },
    }

    function PsyMemoryPanel() {
      const [state, setState] = React.useState({ phase: 'loading', url: null, error: null })
      const requestRuntime = React.useCallback(async () => {
        setState({ phase: 'loading', url: null, error: null })
        try {
          const response = await fetch(API, { method: 'POST', headers: runtimeHeaders(), body: '{}' })
          const payload = await response.json().catch(() => null)
          if (!response.ok || payload?.status !== 'ready') {
            throw new RuntimeStartError(
              typeof payload?.error === 'string' && payload.error.trim() ? payload.error : STARTUP_FAILED,
              typeof payload?.suggestion === 'string' && payload.suggestion.trim() ? payload.suggestion : RECONNECT,
            )
          }
          const launch = parseLaunchUrl(payload.url)
          if (!launch || launch.protocol !== 'http:' || !launch.port || !['127.0.0.1', 'localhost'].includes(launch.hostname) || launch.pathname !== '/dsh/start' || !launch.searchParams.get('token')) {
            throw new RuntimeStartError(
              'PsyMemory 返回了无效的本地入口。',
              '请点击「重试」获取新的启动地址。若仍失败，请核对工作台和运行组件是否来自同一版本。',
            )
          }
          setState({ phase: 'ready', url: payload.url, error: null })
        } catch (error) {
          const startupError = error instanceof RuntimeStartError
            ? error
            : new RuntimeStartError(STARTUP_FAILED, RECONNECT)
          setState({ phase: 'error', url: null, error: startupError })
        }
      }, [])

      React.useEffect(() => { requestRuntime() }, [requestRuntime])

      return h('div', { style: styles.root },
        h('header', { className: 'psymemory-panel-toolbar', 'data-dsh-workbench-toolbar': '', style: styles.toolbar },
          h('div', { style: styles.toolbarContent },
            h('span', { style: styles.title }, 'PsyMemory 0.3.10'),
            h('span', { className: 'psymemory-panel-status', style: styles.status }, state.phase === 'ready' ? '本机工作台' : state.phase === 'loading' ? '正在启动…' : '启动失败'),
            state.phase === 'error' ? h('button', { type: 'button', style: styles.button, onClick: requestRuntime, 'data-dsh-no-drag': '' }, '重试') : null,
          ),
        ),
        state.phase === 'ready'
          ? h('iframe', { title: 'PsyMemory 工作台', src: state.url, style: styles.frame, referrerPolicy: 'no-referrer' })
          : h('div', { style: styles.empty }, state.error
            ? h('div', { role: 'alert', style: styles.startupError },
              h('strong', { style: styles.errorTitle }, state.error.message),
              h('div', null, state.error.suggestion),
            )
            : h('div', { role: 'status' }, '正在连接本机 PsyMemory…')),
        h('style', null, toolbarCss),
      )
    }

    function apply(ctx) {
      ctx.effect(() => ctx.desktopWorkbenches.register({
        repository: "https://github.com/Tinayiii/psymemory-workbench",
        title: 'PsyMemory',
        description: '在本机导入、提取、查看和纠正记忆，并按授权用于对话。',
        customFrame: true,
        headerLayout: 'compact',
      }, PsyMemoryPanel))
    }

    return { apply, inject: ['desktopWorkbenches'] }
  },
})
