import { readFile } from 'node:fs/promises'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const pkg = JSON.parse(await readFile(resolve(root, 'package.json'), 'utf8'))
const patch = await readFile(resolve(root, 'cordis.patch.yml'), 'utf8')
const client = await readFile(resolve(root, 'lib/client.js'), 'utf8')

const failures = []
if (pkg.name !== 'psy-memory-dsh-workbench') failures.push('package name must match the module loader id')
if (pkg.dsh?.bundle?.patch !== './cordis.patch.yml') failures.push('dsh.bundle.patch is missing')
if (pkg.dsh?.client?.platform !== 'web') failures.push('dsh.client.platform must be web')
if (!pkg.dsh?.client?.inject?.includes('dsh-desktop-workbenches')) failures.push('client must inject dsh-desktop-workbenches')
if (pkg.exports?.['./client'] !== './lib/client.js') failures.push('client export is missing')
if (!patch.includes('name: psy-memory-dsh-workbench')) failures.push('bundle patch does not load the package')
if (!patch.includes('PSYMEMORY_DSH_RUNTIME_DIR') || !patch.includes('PSYMEMORY_DSH_PROJECT_ROOT')) failures.push('bundle patch is missing required local configuration')
if (/C:[\\/]Users[\\/]/i.test(patch)) failures.push('bundle patch must not contain a private user path')
if (!client.includes("id: 'psy-memory-dsh-workbench'")) failures.push('module loader id does not match the package')
if (!client.includes('desktopWorkbenches.register')) failures.push('workbench registration is missing')
if (!client.includes(`'PsyMemory ${pkg.version}'`)) failures.push('displayed workbench version does not match package.json')
if (failures.length) throw new Error(failures.join('\n'))
console.log('DSH package contract check passed.')
