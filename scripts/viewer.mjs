// Bundle only the GLB and the controls. No project paths or report are embedded.
import { readFileSync, writeFileSync, existsSync } from 'node:fs'
import { createRequire } from 'node:module'
import { dirname, resolve, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { gzipSync } from 'node:zlib'
import { createHash } from 'node:crypto'
const base = dirname(fileURLToPath(import.meta.url))
const args = process.argv.slice(2)
function option(flag) {
  const i = args.indexOf(flag)
  if (i < 0) return null
  if (!args[i + 1] || args[i + 1].startsWith('--')) throw Error('Missing value for ' + flag)
  return args.splice(i, 2)[1]
}
async function run() {
  const title = option('--title')
  const modules = resolve(option('--modules') || join(process.cwd(), 'node_modules'))
  if (args.length < 1 || args.length > 2 || args.some((a) => a.startsWith('--'))) {
    console.log(
      'node viewer.mjs MODEL.glb [NEW.html] [--title NAME] [--modules /path/to/node_modules]\nWithout an output this validates the GLB only.',
    )
    if (!args.includes('--help')) process.exitCode = 2
    return
  }
  const [filename, target] = args
  if (target && (!target.toLowerCase().endsWith('.html') || existsSync(target)))
    throw Error('Choose a new .html output.')
  const require = createRequire(import.meta.url)
  const bytes = readFileSync(filename)
  if (
    bytes.length < 20 ||
    bytes.toString('ascii', 0, 4) !== 'glTF' ||
    bytes.readUInt32LE(4) !== 2 ||
    bytes.readUInt32LE(8) !== bytes.length ||
    bytes.toString('ascii', 16, 20) !== 'JSON'
  )
    throw Error('Input must be a complete binary glTF 2 file.')
  const data = JSON.parse(bytes.toString('utf8', 20, 20 + bytes.readUInt32LE(12)))
  if (!data.scenes?.length || !data.meshes?.length) throw Error('No 3D scene with meshes.')
  for (const x of [...(data.buffers || []), ...(data.images || [])]) {
    if (
      x.uri !== undefined &&
      !/^data:(?:application\/(?:octet-stream|gltf-buffer)|image\/(?:png|jpeg|webp));base64,/i.test(
        x.uri,
      )
    )
      throw Error('Remove external resources or pack them into a GLB first.')
  }
  const validator = require(join(modules, 'gltf-validator'))
  const { issues } = await validator.validateBytes(new Uint8Array(bytes), { maxIssues: 100 })
  console.log('GLB sha256', createHash('sha256').update(bytes).digest('hex'))
  console.log(
    data.nodes.length,
    'nodes,',
    data.animations?.length || 0,
    'clips,',
    issues.numErrors,
    'errors,',
    issues.numWarnings,
    'warnings',
  )
  if (issues.numErrors || issues.numWarnings)
    console.warn(issues.messages.filter((m) => m.severity <= 1).slice(0, 8))
  if (issues.numErrors) throw Error('Fix validation errors before packing.')
  if (!target) return
  const extensions = data.extensionsRequired || []
  const needs = extensions.filter(
    (x) =>
      ![
        'KHR_mesh_quantization',
        'KHR_texture_transform',
        'KHR_lights_punctual',
        'EXT_texture_webp',
        'EXT_mesh_gpu_instancing',
      ].includes(x) &&
      !/^KHR_materials_(ior|transmission|volume|unlit|sheen|clearcoat|anisotropy|specular|iridescence|emissive_strength|dispersion)$/.test(
        x,
      ),
  )
  if (needs.length)
    throw Error('Decode or verify unsupported GLB extensions first: ' + needs.join(', '))
  const { build } = require(join(modules, 'esbuild'))
  const js = await build({
    entryPoints: [join(base, '../assets/viewer.js')],
    nodePaths: [modules],
    bundle: true,
    target: 'es2021',
    write: false,
    minify: true,
    legalComments: 'inline',
    format: 'iife',
  })
  const license = readFileSync(join(modules, 'three/LICENSE'), 'utf8')
  const template = readFileSync(join(base, '../assets/viewer.html'), 'utf8')
  const name =
    title ||
    data.nodes.find((x) => x.name === 'Device')?.extras?.title ||
    data.scenes[data.scene || 0].name ||
    'Instrument'
  const esc = (s) =>
    String(s)
      .replaceAll('&', '&amp;')
      .replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;')
      .replaceAll('"', '&quot;')
  const values = {
    TITLE: esc(name),
    LICENSE: esc(license),
    MODEL: gzipSync(bytes, { level: 6 }).toString('base64'),
    CODE: js.outputFiles[0].text.replace(/<\/script/gi, '<\\/script'),
  }
  const html = template.replace(/@@(TITLE|LICENSE|MODEL|CODE)@@/g, (_, key) => values[key])
  writeFileSync(target, html, { flag: 'wx' })
  console.log(target, Buffer.byteLength(html), 'bytes. No network required.')
}
run().catch((e) => {
  console.error(e.message)
  process.exitCode = 1
})
