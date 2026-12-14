import * as T from 'three'
import { OrbitControls } from 'three/addons/controls/OrbitControls.js'
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js'
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js'

const el = (id) => document.getElementById(id)
const vec = (...xyz) => new T.Vector3(...xyz)
const stage = el('stage')
async function open() {
  const tag = el('model')
  const encoded = tag.textContent.trim()
  const packed = Uint8Array.fromBase64
    ? Uint8Array.fromBase64(encoded)
    : Uint8Array.from(atob(encoded), (x) => x.charCodeAt(0))
  tag.remove()
  const binary = await new Response(
    new Blob([packed]).stream().pipeThrough(new DecompressionStream('gzip')),
  ).arrayBuffer()
  const manager = new T.LoadingManager()
  manager.setURLModifier((url) => {
    if (!/^(blob:|data:)/i.test(url)) throw Error('External resource blocked')
    return url
  })
  const loaded = await new GLTFLoader(manager).parseAsync(binary, '')
  const object = loaded.scene
  const scene = new T.Scene(),
    camera = new T.PerspectiveCamera(32, 1, 0.001, 100)
  const canvas = document.createElement('canvas')
  const context = canvas.getContext('webgl2', {
    antialias: true,
    alpha: true,
    powerPreference: 'low-power',
  })
  if (!context)
    throw Error(
      'This view needs WebGL 2. Open the GLB in a 3D viewer or enable hardware acceleration.',
    )
  const renderer = new T.WebGLRenderer({ canvas, context, antialias: true, alpha: true })
  renderer.toneMapping = T.ACESFilmicToneMapping
  renderer.toneMappingExposure = 0.93
  renderer.shadowMap.enabled = true
  renderer.shadowMap.type = T.VSMShadowMap
  renderer.shadowMap.autoUpdate = false
  canvas.setAttribute('aria-label', '3D instrument. Click a part to inspect it.')
  stage.prepend(canvas)
  const controls = new OrbitControls(camera, canvas)
  const env = new RoomEnvironment(),
    pmrem = new T.PMREMGenerator(renderer)
  scene.environment = pmrem.fromScene(env, 0.035).texture
  scene.environmentIntensity = 0.61
  env.dispose()
  pmrem.dispose()
  const rim = new T.DirectionalLight(0xc3dfff, 1.15)
  rim.position.set(2, 0.6, -2)
  scene.add(object, new T.HemisphereLight(0xffffff, 0x9caabe, 0.4), rim)
  const meshes = []
  object.traverse((x) => {
    if (!x.isMesh) return
    meshes.push(x)
    const materials = Array.isArray(x.material) ? x.material : [x.material]
    x.castShadow = !materials.some((m) => m.transparent && m.opacity < 0.5)
    x.receiveShadow = true
    el('part').add(
      new Option(x.userData.label || x.name || 'Part ' + meshes.length, String(meshes.length - 1)),
    )
  })
  if (!meshes.length) throw Error('No meshes in this scene.')
  const mixer = new T.AnimationMixer(object)
  const events = object.getObjectByName('Device')?.userData?.events
  const clips = loaded.animations.filter((c) => c.duration > 0)
  let current,
    seconds = 0,
    playing = false,
    last = 0,
    dirty = true,
    tick = 0
  let bounds = new T.Box3(),
    radius,
    center
  const base = () => new T.Box3().setFromObject(object)
  const key = new T.DirectionalLight(0xfff7ee, 2.28)
  key.castShadow = true
  key.shadow.mapSize.set(768, 768)
  key.shadow.radius = 7
  key.shadow.blurSamples = 8
  key.shadow.bias = -0.0003
  const surface = new T.Mesh(
    new T.PlaneGeometry(1, 1),
    new T.ShadowMaterial({ opacity: 0.15, color: 0x233845 }),
  )
  surface.rotation.x = -Math.PI / 2
  surface.receiveShadow = true
  scene.add(key, key.target, surface)
  let selected = null,
    isolate = false,
    heading = 'iso'
  const original = new Map()
  const angles = { iso: [1.15, 0.72, 1.6], front: [0, 0, 1], side: [1, 0, 0], top: [0, 1, 0.00001] }
  function draw() {
    if (!tick) tick = requestAnimationFrame(frame)
  }
  function frame(now) {
    tick = 0
    if (playing) {
      const dt = last ? Math.min((now - last) / 1000, 0.15) : 0
      last = now
      seek(seconds + dt * Number(el('speed').value))
      if (seconds >= current.getClip().duration) play(false)
    }
    if (dirty) renderer.shadowMap.needsUpdate = true
    dirty = false
    renderer.render(scene, camera)
    if (playing) draw()
  }
  controls.addEventListener('change', draw)
  controls.addEventListener('start', () => markView(''))
  function markView(view) {
    heading = view
    document
      .querySelectorAll('[data-view]')
      .forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.view === view)))
  }
  function fit(view, focus = false) {
    const target = (focus || isolate) && selected ? new T.Box3().setFromObject(selected) : bounds
    if (target.isEmpty()) return
    markView(view)
    const dir = vec(...angles[view]).normalize()
    const center = target.getCenter(vec())
    camera.up.set(0, 1, 0)
    camera.position.copy(center).addScaledVector(dir, radius)
    camera.lookAt(center)
    const side = vec(1, 0, 0).applyQuaternion(camera.quaternion)
    const up = vec(0, 1, 0).applyQuaternion(camera.quaternion)
    let distance = 0
    const tan = Math.tan(T.MathUtils.degToRad(camera.fov / 2))
    for (const x of [target.min.x, target.max.x])
      for (const y of [target.min.y, target.max.y])
        for (const z of [target.min.z, target.max.z]) {
          const v = vec(x, y, z).sub(center)
          distance = Math.max(
            distance,
            dir.dot(v) +
              (1.22 * Math.max(Math.abs(v.dot(side)) / camera.aspect, Math.abs(v.dot(up)))) / tan,
          )
        }
    distance = Math.max(distance, radius * 0.005)
    camera.near = Math.min(radius * 0.0005, distance * 0.002)
    camera.far = Math.max(150 * radius, distance * 5)
    controls.minDistance = radius * 0.001
    controls.maxDistance = Math.max(radius * 70, distance * 3)
    camera.position.copy(center).addScaledVector(dir, distance)
    controls.target.copy(center)
    camera.updateProjectionMatrix()
    controls.update()
    draw()
  }
  function frameScene() {
    object.updateMatrixWorld(true)
    const box = new T.Box3().setFromObject(object, true)
    const s = box.getSize(vec()).multiplyScalar(1000)
    const fmt = (x) => Number(x.toFixed(2)).toLocaleString('en-US')
    el('size').textContent = 'Initial size · ' + [s.x, s.z, s.y].map(fmt).join(' × ') + ' mm'
    bounds = box.clone()
    if (current) {
      const clip = current.getClip()
      const times = new Set(Array.from({ length: 24 }, (_, i) => (clip.duration * (i + 1)) / 24))
      for (const track of clip.tracks)
        if (times.size <= 128)
          for (const t of track.times) {
            if (times.size > 128) break
            times.add(t)
          }
      for (const t of times) {
        current.time = t
        mixer.update(0)
        object.updateMatrixWorld(true)
        bounds.union(base())
      }
      seek(0)
    }
    radius = bounds.getSize(vec()).length() * 0.5
    if (!Number.isFinite(radius) || radius <= 0) throw Error('The object has no finite extent.')
    center = bounds.getCenter(vec())
    key.position.copy(center).addScaledVector(vec(-0.8, 3.6, 1.35), radius * 1.8)
    key.target.position.copy(center)
    const r = radius * 1.15
    Object.assign(key.shadow.camera, {
      left: -r,
      right: r,
      bottom: -r,
      top: r,
      near: r * 0.1,
      far: r * 9,
    })
    key.shadow.camera.updateProjectionMatrix()
    key.shadow.normalBias = 0.0012 * radius
    surface.scale.setScalar(radius * 15)
    surface.position.set(center.x, bounds.min.y - radius * 0.002, center.z)
    const mode = meshes.length
    const evidence = new Set()
    object.traverse((x) => {
      if (x.userData.motionEvidence) evidence.add(x.userData.motionEvidence)
    })
    el('summary').textContent =
      mode +
      (mode === 1 ? ' mesh' : ' meshes') +
      (current
        ? ' · ' + (evidence.size ? Array.from(evidence).join(' + ') + ' motion' : 'Animation')
        : ' · Static model')
    dirty = true
    resize()
    fit('iso')
  }
  function play(yes) {
    if (!current) return
    if (yes && seconds >= current.getClip().duration) seek(0)
    playing = yes
    last = 0
    el('play').textContent = playing ? 'Pause' : 'Play'
    el('play').setAttribute('aria-pressed', String(playing))
    draw()
  }
  function seek(t) {
    if (!current) return
    const end = current.getClip().duration
    seconds = T.MathUtils.clamp(t, 0, end)
    current.time = seconds
    mixer.update(0)
    object.updateMatrixWorld(true)
    el('seek').value = seconds
    el('time').textContent = seconds.toFixed(2) + ' / ' + end.toFixed(2) + ' s'
    const event = Array.isArray(events) ? events.findLast((e) => e.t <= seconds + 0.00001) : null
    el('event').textContent = event ? event.label + (event.part ? ' · ' + event.part : '') : ''
    dirty = true
    draw()
  }
  function loadClip() {
    play(false)
    mixer.stopAllAction()
    const clip = clips[Number(el('clip').value)]
    current = mixer.clipAction(clip)
    current.reset().setLoop(T.LoopOnce, 1).play()
    current.clampWhenFinished = true
    current.paused = true
    el('seek').max = clip.duration
    seek(0)
    frameScene()
  }
  function choose(value, only = false) {
    for (const [mesh, m] of original) {
      if (mesh.material !== m) {
        for (const t of [].concat(mesh.material)) t.dispose()
        mesh.material = m
      }
    }
    original.clear()
    selected = meshes[Number.parseInt(value, 10)] || null
    isolate = !!(only && selected)
    for (const x of meshes) {
      x.layers.enable(0)
      if (isolate && x !== selected) x.layers.disable(0)
    }
    if (selected && !isolate) {
      original.set(selected, selected.material)
      const painted = [].concat(selected.material).map((m) => {
        const t = m.clone()
        t.color?.set(0x1c87e5)
        t.emissive?.set(0x073768)
        return t
      })
      selected.material = Array.isArray(selected.material) ? painted : painted[0]
    }
    el('part').value = value
    el('focus').disabled = el('isolate').disabled = !selected
    el('isolate').setAttribute('aria-pressed', String(isolate))
    el('isolate').textContent = isolate ? 'Show all' : 'Isolate'
    dirty = true
    draw()
  }
  function resize() {
    const w = stage.clientWidth,
      h = stage.clientHeight
    if (!w || !h) return
    renderer.setPixelRatio(Math.min(devicePixelRatio, 2, Math.sqrt(2400000 / (w * h))))
    renderer.setSize(w, h, false)
    camera.aspect = w / h
    camera.updateProjectionMatrix()
    if (heading && radius) fit(heading)
    draw()
  }
  let down
  canvas.addEventListener('pointerdown', (e) => {
    down = [e.clientX, e.clientY]
  })
  canvas.addEventListener('pointerup', (e) => {
    if (!down || e.button !== 0 || Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 4) return
    const rect = canvas.getBoundingClientRect(),
      ray = new T.Raycaster()
    ray.setFromCamera(
      new T.Vector2(
        ((e.clientX - rect.left) / rect.width) * 2 - 1,
        1 - ((e.clientY - rect.top) / rect.height) * 2,
      ),
      camera,
    )
    const visible = new Set()
    object.traverseVisible((x) => {
      if (x.isMesh) visible.add(x)
    })
    const hit = ray.intersectObjects(meshes, false).find((h) => visible.has(h.object))
    choose(hit ? String(meshes.indexOf(hit.object)) : '', isolate)
  })
  for (const b of document.querySelectorAll('[data-view]')) b.onclick = () => fit(b.dataset.view)
  el('part').onchange = (e) => {
    choose(e.target.value, isolate)
    if (isolate) fit(heading || 'iso')
  }
  el('focus').onclick = () => fit(heading || 'iso', true)
  el('isolate').onclick = () => {
    choose(el('part').value, !isolate)
    fit(heading || 'iso')
  }
  el('reset').onclick = () => {
    play(false)
    choose('')
    seek(0)
    fit('iso')
  }
  el('expand').hidden = !document.fullscreenEnabled
  el('expand').onclick = () =>
    document.fullscreenElement
      ? document.exitFullscreen()
      : document.querySelector('main').requestFullscreen()
  if (clips.length) {
    el('timeline').hidden = false
    clips.forEach((c, i) => el('clip').add(new Option(c.name || 'Clip ' + (i + 1), String(i))))
    el('clip').hidden = clips.length === 1
    el('clip').onchange = loadClip
    el('play').onclick = () => play(!playing)
    el('seek').oninput = (e) => {
      play(false)
      seek(Number(e.target.value))
    }
    loadClip()
  } else frameScene()
  new ResizeObserver(resize).observe(stage)
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) play(false)
  })
  el('status').hidden = true
  document.body.dataset.ready = 'true'
}
open().catch((e) => {
  el('status').textContent = e.message
  el('status').style.zIndex = 3
  document.body.dataset.ready = 'error'
  console.error(e)
})
