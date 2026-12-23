// The two 3D views. Everything else on the page works without them.
import * as THREE from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';

const MAX_SHEETS = 66;

function makeView(box, position, target) {
  const canvas = box.querySelector('canvas');
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true, preserveDrawingBuffer: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  renderer.shadowMap.enabled = true;
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(38, 1, 0.1, 200);
  const controls = new OrbitControls(camera, canvas);
  controls.target.set(...target);
  controls.enableZoom = false; // the page must still scroll under the pointer
  controls.enablePan = false;
  controls.maxPolarAngle = 1.45;
  scene.add(new THREE.HemisphereLight('#ffffff', '#a9b8b8', 2.1));
  const sun = new THREE.DirectionalLight('#ffffff', 2.2);
  sun.position.set(-8, 16, 10);
  sun.castShadow = true;
  sun.shadow.mapSize.set(2048, 2048);
  Object.assign(sun.shadow.camera, { left: -16, right: 16, top: 14, bottom: -14 });
  scene.add(sun);
  const floor = new THREE.Mesh(new THREE.PlaneGeometry(60, 60), new THREE.ShadowMaterial({ opacity: 0.15 }));
  floor.rotation.x = -Math.PI / 2;
  floor.receiveShadow = true;
  scene.add(floor);

  let labels = [];
  const holder = box.querySelector('.labels');
  const point = new THREE.Vector3();
  const view = {
    scene, camera, busy: false, tick: null,
    label(text, x, y, z) {
      const el = document.createElement('span');
      el.textContent = text;
      holder.append(el);
      labels.push({ el, at: new THREE.Vector3(x, y, z) });
    },
    clearLabels() { labels = []; holder.replaceChildren(); },
  };

  // Draw only when something changed. A still scene then uses no battery.
  let queued = false;
  view.draw = () => {
    if (queued) return;
    queued = true;
    requestAnimationFrame((time) => {
      queued = false;
      const { clientWidth: w, clientHeight: h } = box;
      if (!w || !h) return;
      view.tick?.(time);
      renderer.render(scene, camera);
      for (const { el, at } of labels) {
        point.copy(at).project(camera);
        el.style.left = `${((point.x + 1) / 2) * w}px`;
        el.style.top = `${((1 - point.y) / 2) * h}px`;
      }
      if (view.busy) view.draw();
    });
  };
  controls.addEventListener('change', view.draw);
  new ResizeObserver(() => {
    const { clientWidth: w, clientHeight: h } = box;
    if (!w || !h) return;
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    const pull = Math.max(1, 1.75 / camera.aspect); // step back on narrow screens
    camera.position.set(...position).sub(controls.target).multiplyScalar(pull).add(controls.target);
    camera.updateProjectionMatrix();
    controls.update();
    view.draw();
  }).observe(box);

  const ray = new THREE.Raycaster();
  const mouse = new THREE.Vector2();
  view.pick = (event, objects) => {
    const r = canvas.getBoundingClientRect();
    mouse.set(((event.clientX - r.left) / r.width) * 2 - 1, 1 - ((event.clientY - r.top) / r.height) * 2);
    ray.setFromCamera(mouse, camera);
    return ray.intersectObjects(objects, true)[0];
  };
  return view;
}

const material = (color, extra) => new THREE.MeshStandardMaterial({ color, roughness: 0.55, ...extra });

export function buildFlow(box, steps, onSelect) {
  const view = makeView(box, [0, 10, 16.5], [-0.6, 0.3, 1.2]);
  const X = [-9, -5.4, -1.8, -1.8, 1.9, 6.6];
  const Z = [0, 0, 0, 4.6, 0, 0];
  const groups = steps.map((_, i) => {
    const g = new THREE.Group();
    g.position.set(X[i], 0, Z[i]);
    g.userData.step = i;
    view.scene.add(g);
    return g;
  });
  const mats = steps.map((s, i) => material(s.color, [1, 2, 4].includes(i) ? { metalness: 0.45, roughness: 0.38 } : {}));
  const block = (i, size, at, mat) => {
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(...size), mat);
    mesh.position.set(...at);
    mesh.castShadow = mesh.receiveShadow = true;
    groups[i].add(mesh);
    return mesh;
  };

  block(0, [1.5, 2.3, 1.5], [0, 1.15, 0], mats[0]);
  for (let k = 0; k < 3; k++) block(0, [1.1, 0.12, 0.05], [0, 0.6 + k * 0.55, 0.77], material('#d8eff1'));
  // Bronze: one sheet per page loaded, not quite straight, because it is raw.
  const jitter = (k, s) => Math.sin(k * s) * 0.09;
  const sheets = Array.from({ length: MAX_SHEETS }, (_, k) => {
    const sheet = block(1, [1.9, 0.026, 1.5], [jitter(k, 12.9), 0.02 + k * 0.036, jitter(k, 78.2)], mats[1]);
    sheet.rotation.y = jitter(k, 37.7);
    return sheet;
  });
  // Silver: the same data as even, aligned cells.
  for (let a = 0; a < 4; a++) for (let b = 0; b < 4; b++) for (let c = 0; c < 4; c++) {
    block(2, [0.42, 0.42, 0.42], [(a - 1.5) * 0.48, 0.21 + c * 0.48, (b - 1.5) * 0.48], mats[2]);
  }
  // Quarantine: an open tray for broken pieces.
  block(3, [2, 0.1, 1.3], [0, 0.05, 0], material('#d9dfde'));
  const pieces = Array.from({ length: 9 }, (_, k) => {
    const piece = block(3, [0.24, 0.24, 0.24], [((k % 3) - 1) * 0.6, 0.23, (Math.floor(k / 3) - 1) * 0.36], mats[3]);
    piece.rotation.set(k, k * 2, k);
    return piece;
  });
  // Gold: one fact table with its two lookup tables.
  block(4, [1.7, 1.3, 1.7], [0, 0.65, 0], mats[4]);
  for (const z of [-2.1, 2.1]) {
    block(4, [1, 0.6, 1], [0, 0.3, z], mats[4]);
    block(4, [0.12, 0.12, 0.8], [0, 0.3, z * 0.6], mats[4]);
  }
  const months = Array.from({ length: 12 }, (_, k) => block(5, [0.24, 1, 0.8], [(k - 5.5) * 0.32, 0.5, 0], mats[5]));
  [2.9, 3, 2.5, 0, 1.9, 3].forEach((y, i) => view.label(steps[i].name, X[i], y, i === 3 ? Z[i] + 1.15 : Z[i]));

  // Beads carry data between steps. One InstancedMesh draws all of them in a single call.
  const LIMIT = 200;
  const beads = new THREE.InstancedMesh(new THREE.SphereGeometry(0.12, 12, 8), new THREE.MeshStandardMaterial(), LIMIT);
  beads.frustumCulled = false;
  beads.count = 0;
  view.scene.add(beads);
  let moving = [];
  const matrix = new THREE.Matrix4();
  const color = new THREE.Color();
  view.tick = (time) => {
    moving = moving.filter((b) => time - b.start < b.duration);
    beads.count = moving.length;
    moving.forEach((b, k) => {
      const f = Math.max((time - b.start) / b.duration, 0);
      const back = b.returns && f > 0.5; // a failed request never arrives
      const g = b.returns ? (back ? 1 - f : f) : f;
      const y = 2.6 + Math.sin(g * Math.PI) * 0.9;
      matrix.makeTranslation(X[b.from] + (X[b.to] - X[b.from]) * g, f ? y : -999, Z[b.from] + (Z[b.to] - Z[b.from]) * g);
      beads.setMatrixAt(k, matrix);
      beads.setColorAt(k, color.set(b.color));
    });
    beads.instanceMatrix.needsUpdate = true;
    if (beads.instanceColor) beads.instanceColor.needsUpdate = true;
    view.busy = moving.length > 0;
  };
  view.send = (from, to, count = 1, options = {}) => {
    const now = performance.now();
    for (let k = 0; k < Math.min(count, 30) && moving.length < LIMIT; k++) {
      moving.push({ from, to, start: now + k * 45, duration: 900 + k * 45, color: '#17262b', ...options });
    }
    view.draw();
  };
  view.show = ({ pages, rejected, next }) => {
    sheets.forEach((s, k) => { s.visible = k < pages; });
    pieces.forEach((p, k) => { p.visible = k < rejected; });
    const top = Math.max(...next, 1);
    months.forEach((m, k) => {
      const h = Math.max(((next[k] ?? 0) / top) * 2.4, 0.03);
      m.scale.y = h;
      m.position.y = h / 2;
    });
    view.draw();
  };
  view.highlight = (i) => {
    mats.forEach((m, k) => { m.emissive.set(k === i ? steps[k].color : '#000000'); m.emissiveIntensity = 0.35; });
    groups.forEach((g, k) => g.scale.setScalar(k === i ? 1.07 : 1));
    view.draw();
  };
  const canvas = box.querySelector('canvas');
  let down;
  canvas.addEventListener('pointerdown', (e) => { down = [e.clientX, e.clientY]; });
  canvas.addEventListener('pointerup', (e) => {
    if (!down || Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 6) return; // it was a drag
    let hit = view.pick(e, groups)?.object;
    while (hit && hit.userData.step === undefined) hit = hit.parent;
    if (hit) onSelect(hit.userData.step);
  });
  return view;
}

// Months run across and years run back. `start` is the first month as year * 12 + month.
export function buildTerrain(box, monthNames, describe) {
  const view = makeView(box, [9, 8.5, 15.5], [0, 1.4, 0]);
  const shape = new THREE.BoxGeometry(0.72, 1, 0.6);
  const surface = new THREE.MeshStandardMaterial({ roughness: 0.6 });
  const [old, recent, future] = ['#a9c6cf', '#2c677c', '#d17a2c'].map((c) => new THREE.Color(c));
  const color = new THREE.Color();
  const matrix = new THREE.Matrix4();
  let bars = null;
  let months = [];

  view.show = (values, start, historyLength) => {
    const firstYear = Math.floor(start / 12);
    const years = Math.floor((start + values.length - 1) / 12) - firstYear + 1;
    const step = Math.min(0.85, 11 / years);
    const depth = (y) => (y - (years - 1) / 2) * step;
    if (bars) { view.scene.remove(bars); bars.dispose(); }
    bars = new THREE.InstancedMesh(shape, surface, values.length);
    bars.castShadow = bars.receiveShadow = true;
    const max = Math.max(...values, 1);
    months = values.map((v, i) => ({ value: v, at: start + i }));
    values.forEach((v, i) => {
      const year = Math.floor((start + i) / 12) - firstYear;
      const h = Math.max((v / max) * 4.6, 0.01);
      matrix.makeScale(1, h, step / 0.85).setPosition((((start + i) % 12) - 5.5) * 0.9, h / 2, depth(year));
      bars.setMatrixAt(i, matrix);
      bars.setColorAt(i, i >= historyLength ? future : color.lerpColors(old, recent, i / historyLength));
    });
    view.scene.add(bars);
    view.clearLabels();
    monthNames.forEach((m, i) => { if (i % 2 === 0) view.label(m, (i - 5.5) * 0.9, 0, depth(years - 1) + 1); });
    for (let y = 0; y < years; y += 3) view.label(String(firstYear + y), 6.2, 0, depth(y));
    view.draw();
  };

  const tip = box.querySelector('.tip');
  box.addEventListener('pointermove', (e) => {
    const hit = bars && view.pick(e, [bars]);
    tip.hidden = !hit;
    if (!hit) return;
    tip.textContent = describe(months[hit.instanceId]);
    const r = box.getBoundingClientRect();
    tip.style.left = `${Math.min(e.clientX - r.left + 14, r.width - tip.offsetWidth - 6)}px`;
    tip.style.top = `${Math.max(e.clientY - r.top - 36, 4)}px`;
  });
  box.addEventListener('pointerleave', () => { tip.hidden = true; });
  return view;
}
