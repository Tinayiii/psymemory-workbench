import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { setImmediate } from 'node:timers/promises'
import { runInNewContext } from 'node:vm'
import { startupFailure } from '../dsh/index.js'
import { MissingRuntimeComponentError, SidecarRuntime } from '../dsh/runtime.js'

const clientSource = await readFile(new URL('../lib/client.js', import.meta.url), 'utf8')

function mountPanel(fetch) {
  let state
  let onMount
  let render
  let descriptor
  const react = {
    createElement: (type, props, ...children) => ({ type, props, children }),
    useState(initial) {
      state ??= initial
      return [state, next => { state = next }]
    },
    useCallback: callback => callback,
    useEffect: effect => { onMount = effect },
  }
  runInNewContext(clientSource, {
    URL,
    fetch,
    location: { href: 'dsh-desktop://harness/' },
    window: { __ModuleLoader__: { load({ factory }) {
      factory(() => react).apply({
        effect: effect => effect(),
        desktopWorkbenches: { register: (entry, panel) => { descriptor = entry; render = panel } },
      })
    } } },
  })
  render()
  return {
    descriptor,
    async start() {
      onMount()
      await setImmediate()
    },
    render: () => render(),
  }
}

function find(node, predicate) {
  if (!node || typeof node !== 'object') return undefined
  if (predicate(node)) return node
  for (const child of node.children) {
    const match = find(child, predicate)
    if (match) return match
  }
}

test('registers a single full-width compact toolbar outside the scrolling frame', async () => {
  const url = 'http://127.0.0.1:8765/dsh/start?token=test-token'
  const panel = mountPanel(async () => Response.json({ status: 'ready', url }))
  assert.equal(panel.descriptor.customFrame, true)
  assert.equal(panel.descriptor.headerLayout, 'compact')
  await panel.start()
  const root = panel.render()
  const [toolbar, content] = root.children
  assert.equal(toolbar.props['data-dsh-workbench-toolbar'], '')
  assert.equal(toolbar.props.style.width, '100%')
  assert.equal(toolbar.props.style.minHeight, undefined)
  assert.equal(toolbar.props.style.padding, undefined)
  assert.equal(content.type, 'iframe')
  assert.equal(content.props.src, url)
  assert.equal(root.props.style.overflow, undefined)
  assert.equal(find(root, node => node.props?.['data-dsh-compact-toolbar'] !== undefined ||
    node.props?.['data-dsh-compact-valid'] !== undefined), undefined)
})

test('shows the installation action for a missing runtime and opens the panel after retry', async () => {
  const failure = startupFailure(new MissingRuntimeComponentError())
  const url = 'http://127.0.0.1:8765/dsh/start?token=test-token'
  const responses = [
    Response.json({ status: 'error', ...failure }, { status: 503 }),
    Response.json({ status: 'ready', url }),
  ]
  const panel = mountPanel(async () => responses.shift())
  await panel.start()
  const tree = panel.render()
  const alert = find(tree, node => node.props?.role === 'alert')
  assert.ok(alert)
  assert.match(JSON.stringify(alert), /运行组件/)
  assert.match(JSON.stringify(alert), /INSTALL\.md.*Python 3\.13.*requirements\.txt/)
  assert.match(JSON.stringify(alert), /projectRoot.*pythonCommand.*runtimeDir/)
  assert.match(JSON.stringify(alert), /环境变量.*重新启动 DSH/)
  assert.doesNotMatch(JSON.stringify(alert), /ZIP|install-runtime\.ps1/)
  const retry = find(tree, node => node.type === 'button' && node.children.includes('重试'))
  await retry.props.onClick()
  assert.equal(find(panel.render(), node => node.type === 'iframe').props.src, url)
})

test('shows setup steps when only one required runtime setting is missing', async () => {
  const config = { projectRoot: 'configured-program', runtimeDir: 'configured-data', pythonCommand: 'python' }
  for (const field of ['runtimeDir', 'pythonCommand']) {
    const runtime = new SidecarRuntime({ ...config, [field]: '' })
    await assert.rejects(runtime.ensure('dsh-desktop://harness'), error => {
      const failure = startupFailure(error)
      assert.equal(failure.error_code, 'runtime_component_missing')
      assert.match(failure.suggestion, /projectRoot.*pythonCommand.*runtimeDir.*环境变量/)
      return true
    })
  }
})

test('reports the Windows runtime component for the installed package version', async () => {
  const manifest = JSON.parse(await readFile(new URL('../package.json', import.meta.url), 'utf8'))
  assert.ok(new MissingRuntimeComponentError().message.includes(`psy-memory-runtime-${manifest.version}-win-x64`))
})

test('explains how to retry when the runtime returns an invalid launch address', async () => {
  const panel = mountPanel(async () => Response.json({ status: 'ready', url: 'unparseable-address' }))
  await panel.start()
  const alert = find(panel.render(), node => node.props?.role === 'alert')
  assert.match(JSON.stringify(alert), /无效的本地入口.*获取新的启动地址/)
  assert.equal(find(panel.render(), node => node.type === 'iframe'), undefined)
})

test('shows a reconnection suggestion if the DSH runtime endpoint cannot be reached', async () => {
  const panel = mountPanel(async () => { throw new TypeError('Failed to fetch') })
  await panel.start()
  const alert = find(panel.render(), node => node.props?.role === 'alert')
  assert.match(JSON.stringify(alert), /无法启动.*确认 DSH Harness 正在运行/)
})
